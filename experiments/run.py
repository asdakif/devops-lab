#!/usr/bin/env python3
"""Run one identified experiment and record real measurements, not estimates."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import psutil

ROOT=Path(__file__).resolve().parents[1]
def cmd(args):
    try:
        p=subprocess.run(args,cwd=ROOT,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=25)
    except subprocess.TimeoutExpired:
        return {'returncode':124,'stdout':'','stderr':'Sampling command timed out'}
    return {'returncode':p.returncode,'stdout':p.stdout.strip(),'stderr':p.stderr.strip()}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host',required=True); p.add_argument('--context',required=True)
    p.add_argument('--environment',choices=['local','gcp'],required=True)
    p.add_argument('--users',type=int,required=True); p.add_argument('--spawn-rate',type=float,default=10)
    p.add_argument('--seconds',type=int,default=180); p.add_argument('--mode',choices=['fixed','hpa'],required=True)
    p.add_argument('--replicas',type=int,default=1); p.add_argument('--wait-min',type=float,default=1)
    p.add_argument('--wait-max',type=float,default=2); p.add_argument('--repeat',type=int,default=1)
    p.add_argument('--gcp-project'); p.add_argument('--db-vm'); p.add_argument('--zone',default='us-central1-a')
    a=p.parse_args()
    if not os.environ.get('API_TOKEN'): p.error('API_TOKEN must be supplied through the environment')
    if a.users<1 or a.seconds<30 or a.spawn_rate<=0 or not 0<=a.wait_min<=a.wait_max: p.error('Invalid experiment parameters')
    if a.users/a.spawn_rate>=a.seconds: p.error('Ramp-up must finish before the run ends')
    if a.environment=='gcp' and not a.context.startswith('gke_'): p.error('GCP run requires a GKE context')
    if a.environment=='gcp' and not (a.gcp_project and a.db_vm): p.error('GCP runs require --gcp-project and --db-vm for VM resource sampling')
    if not 1<=a.replicas<=3 or a.repeat<1: p.error('Use 1-3 replicas and a positive repeat number')
    if a.environment=='local' and not a.context.startswith('kind-'): p.error('Local run requires a kind context')
    if a.environment=='gcp':
        import urllib.parse
        dest=urllib.parse.urlsplit(a.host)
        if dest.scheme!='https' or not dest.hostname or dest.username or dest.password:
            p.error('Use the HTTPS lab endpoint without embedded credentials')
        sys.path.insert(0,str(ROOT/'scripts'))
        from gcp import ensure_kube_plugin, outputs
        ensure_kube_plugin()
        config=outputs()
        if (a.host!='https://'+config['hostname'] or a.gcp_project!=config['project'] or
            a.context!=f"gke_{config['project']}_{config['zone']}_{config['cluster']}" or
            a.zone!=config['zone'] or a.db_vm!=config['database_vm']):
            p.error('Test endpoint and resources must match this Terraform deployment')
    kubectl=['kubectl','--context',a.context,'-n','cmpe48a']
    subprocess.run(kubectl+['delete','hpa','task-api','--ignore-not-found'],check=True)
    subprocess.run(kubectl+['scale','deployment/task-api',f'--replicas={a.replicas}'],check=True)
    subprocess.run(kubectl+['rollout','status','deployment/task-api','--timeout=180s'],check=True)
    if a.mode=='hpa': subprocess.run(kubectl+['apply','-f',str(ROOT/'infra/k8s/hpa.yaml')],check=True)
    stamp=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    out=ROOT/'evidence'/a.environment/f'{stamp}-{a.mode}-u{a.users}-r{a.repeat}'
    out.mkdir(parents=True,exist_ok=False)
    meta={**vars(a),'started_at':dt.datetime.now(dt.timezone.utc).isoformat(),'client_os':platform.platform(),
          'client_architecture':platform.machine(),'client_logical_cpus':psutil.cpu_count(),
          'git_commit':cmd(['git','rev-parse','HEAD'])['stdout'],'git_dirty':bool(cmd(['git','status','--porcelain'])['stdout']),
          'locust':cmd([sys.executable,'-m','locust','--version'])['stdout'],
          'measurement_note':'Local results are not GCP capacity evidence. Aggregate Locust CSV includes ramp-up; final teardown requests may be absent. History enables steady-window analysis.'}
    env={**os.environ,'WAIT_MIN':str(a.wait_min),'WAIT_MAX':str(a.wait_max)}
    args=[sys.executable,'-m','locust','-f',str(ROOT/'experiments/locustfile.py'),'--host',a.host,'--headless',
          '-u',str(a.users),'-r',str(a.spawn_rate),'--run-time',str(a.seconds)+'s','--stop-timeout','15',
          '--csv',str(out/'locust'),'--csv-full-history','--only-summary']
    with (out/'locust.log').open('w') as log, (out/'resources.jsonl').open('w') as samples:
        process=subprocess.Popen(args,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        psutil.cpu_percent(interval=None)
        last_vm_sample=0
        while process.poll() is None:
            sample={'at':dt.datetime.now(dt.timezone.utc).isoformat(),'client_cpu_percent':psutil.cpu_percent(interval=None),
                    'client_memory_percent':psutil.virtual_memory().percent,
                    'pod_metrics':cmd(['kubectl','--context',a.context,'get','--raw','/apis/metrics.k8s.io/v1beta1/namespaces/cmpe48a/pods']),
                    'pods':cmd(kubectl+['get','pods','-l','app=task-api','-o','json']),
                    'hpa':cmd(kubectl+['get','hpa','-o','json'])}
            if a.environment=='gcp' and time.monotonic()-last_vm_sample>=30:
                sample['database_vm']=cmd(['gcloud','compute','ssh',a.db_vm,'--project',a.gcp_project,
                    '--zone',a.zone,'--tunnel-through-iap','--quiet','--command',
                    'LC_ALL=C vmstat 1 2; free -b; sudo docker stats --no-stream --format "{{json .}}" task-postgres'])
                last_vm_sample=time.monotonic()
            samples.write(json.dumps(sample)+'\n'); samples.flush()
            time.sleep(5)
        meta['locust_exit_code']=process.returncode
    meta['finished_at']=dt.datetime.now(dt.timezone.utc).isoformat()
    (out/'metadata.json').write_text(json.dumps(meta,indent=2))
    print(out)
    if meta['locust_exit_code'] not in [0,1]: raise SystemExit(meta['locust_exit_code'])
if __name__=='__main__': main()
