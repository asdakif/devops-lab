#!/usr/bin/env python3
"""Collect real HTTPS, scheduler or recovery evidence from the provisioned lab."""
import argparse
import datetime as dt
import json
import subprocess
import time
import urllib.request
import urllib.error
import uuid
from gcp import ROOT, cloud, kube, outputs, secret

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def wait_for(check, seconds=240):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            value=check()
            if value: return value
        except (urllib.error.URLError,TimeoutError,subprocess.CalledProcessError):
            pass
        time.sleep(5)
    raise TimeoutError("Check did not recover within its observation window")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args): return None

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('check',choices=['demo','recovery','summary'])
    parser.add_argument('--restart-lab',action='store_true',help='Restart API and database VM during recovery test')
    parser.add_argument('--via-kube',action='store_true',help='Use kubectl exec over the authenticated cluster API for the restart test')
    args=parser.parse_args()
    if args.via_kube and args.check!='recovery': parser.error('Use HTTPS for demo and summary')
    if args.check=='recovery' and not args.restart_lab:
        parser.error('Recovery temporarily interrupts the lab. Specify --restart-lab outside load tests.')
    c=outputs()
    base='https://'+c['hostname']
    token=secret(c,'api-token') if not args.via_kube else None
    log={'started':now(),'environment':'gcp','endpoint':('GKE exec / pod loopback' if args.via_kube else base),'events':[]}
    target=ROOT/'evidence/gcp'
    target.mkdir(parents=True,exist_ok=True)
    dest=target/(args.check+'.json')
    def record(event,**details):
        entry={'utc':now(),'event':event,**details}
        print(json.dumps(entry),flush=True)
        log['events'].append(entry)
        dest.write_text(json.dumps(log,indent=2)+'\n')
    def api(path,method='GET',body=None,auth=True,expected=200,trace=True):
        if args.via_kube:
            spec=json.dumps(dict(path=path,method=method,body=body,auth=auth))
            js='const t='+spec+''';
              const h={'Content-Type':'application/json'};
              if(t.auth)h.Authorization='Bearer '+process.env.API_TOKEN;
              const r=await fetch('http://127.0.0.1:3000'+t.path,{method:t.method,headers:h,
                 body:t.body?JSON.stringify(t.body):undefined,signal:AbortSignal.timeout(7000)});
              console.log(JSON.stringify([r.status,await r.text()]));'''
            status,payload=json.loads(kube(c,'-n','cmpe48a','exec','deployment/task-api','--',
                               'node','--input-type=module','-e',js,capture=True))
            if status!=expected: raise urllib.error.HTTPError(path,status,'Unexpected status',None,None)
            obj=json.loads(payload) if payload else {}
            if trace: record(method+' '+path,status_code=status,**{k:obj[k] for k in ('id','completed','version') if k in obj})
            return obj
        headers={'Content-Type':'application/json'}
        if auth: headers['Authorization']='Bearer '+token
        request=urllib.request.Request(base+path,method=method,headers=headers,
              data=json.dumps(body).encode() if body is not None else None)
        try: response=urllib.request.build_opener(NoRedirect).open(request,timeout=12)
        except urllib.error.HTTPError as e:
            if e.code!=expected: raise
            response=e
        with response:
            if response.status!=expected: raise RuntimeError(f'Unexpected HTTP {response.status}')
            raw=response.read()
            obj=json.loads(raw) if raw else {}
            if trace:
                safe={k:obj[k] for k in ('status','version','completed','id') if k in obj}
                record(method+' '+path,status_code=response.status,**safe)
            return obj
    def ssh(command):
        return cloud(c,'compute','ssh',c['database_vm'],'--zone',c['zone'],'--tunnel-through-iap','--command',command,capture=True)
    def sql(query):
        return ssh("sudo docker exec task-postgres psql -U devops -d devops -Atc '"+query+"'")
    def ready():
        api('/health/ready',trace=False)
        return True
    api('/health/ready')
    api('/tasks',auth=False,expected=401)
    task=api('/tasks','POST',{'title':'CMPE48A demo '+str(uuid.uuid4())},expected=201)
    uid=str(uuid.UUID(task['id']))
    path='/tasks/'+uid
    try:
        if api(path,'PATCH',{'completed':True})['completed'] is not True: raise RuntimeError('Update failed')
        if args.check=='demo':
            pods=json.loads(kube(c,'-n','cmpe48a','get','pods','-l','app=task-api','-o','json',capture=True))
            record('GKE deployment',pods=[p['metadata']['name'] for p in pods['items']],
                   ready=sum(all(s['ready'] for s in p['status'].get('containerStatuses',[{'ready':False}])) for p in pods['items']))
            vm=json.loads(cloud(c,'compute','instances','describe',c['database_vm'],'--zone',c['zone'],'--format=json',capture=True))
            record('PostgreSQL VM',name=vm['name'],machine=vm['machineType'].split('/')[-1],
                   external_ip=any(n.get('accessConfigs') for n in vm['networkInterfaces']),state=vm['status'])
        if args.check=='recovery':
            kube(c,'-n','cmpe48a','rollout','restart','deployment/task-api')
            kube(c,'-n','cmpe48a','rollout','status','deployment/task-api','--timeout=300s')
            wait_for(ready)
            if not api(path)['completed']: raise RuntimeError('Missing update')
            record('API replacement retained task')
            boot=ssh('cat /proc/sys/kernel/random/boot_id')
            ssh('sudo systemd-run --on-active=4s /usr/bin/systemctl reboot')
            time.sleep(15)
            def restarted():
                current=ssh('cat /proc/sys/kernel/random/boot_id')
                return bool(current) and current!=boot
            wait_for(restarted)
            wait_for(ready)
            if not api(path)['completed']: raise RuntimeError('Missing update after reboot')
            record('VM reboot retained task',boot_id_changed=True)
            backup=json.loads(ssh('sudo /usr/local/sbin/task-api-backup.py'))
            rows=int(sql('SELECT count(*) FROM tasks'))
            obj='gs://'+c['bucket']+'/'+backup['backup']
            dump=subprocess.check_output(['gcloud','storage','cat',obj,'--project',c['project']])
            if len(dump)!=backup['bytes']: raise RuntimeError('Backup size mismatch')
            name='cmpe48a-restore-'+uuid.uuid4().hex[:8]
            def docker(*args,data=None):
                return subprocess.check_output(['docker','exec','-i',name,*args],input=data).decode().strip()
            subprocess.run(['docker','run','-d','--name',name,'--network','none','-e',
                            'POSTGRES_HOST_AUTH_METHOD=trust','postgres:17-alpine'],check=True)
            try:
                wait_for(lambda: docker('pg_isready','-U','postgres','-h','127.0.0.1'),60)
                docker('pg_restore','-U','postgres','--no-owner','--no-privileges','--exit-on-error','-d','postgres',data=dump)
                restored=docker('psql','-U','postgres','-Atc','SELECT count(*) FROM tasks')
                found=docker('psql','-U','postgres','-Atc',f"SELECT id FROM tasks WHERE completed AND id='{uid}'")
                if found!=uid or int(restored)!=rows: raise RuntimeError('Restore did not match')
                record('Cloud Storage backup restored in isolated PostgreSQL',rows=rows,bytes=len(dump),object=backup['backup'])
            finally:
                subprocess.run(['docker','rm','-f',name],check=True)
        if args.check=='summary':
            def objects():
                return set(cloud(c,'storage','ls','gs://'+c['bucket']+'/',capture=True).splitlines())
            def reports():
                if not any(o.endswith('/reports/') for o in objects()): return set()
                return set(cloud(c,'storage','ls','gs://'+c['bucket']+'/reports/',capture=True).splitlines())
            before=reports()
            counts=list(map(int,sql('SELECT count(*),count(*) FILTER (WHERE completed) FROM tasks').split('|')))
            cloud(c,'scheduler','jobs','run',c['prefix']+'-summary','--location',c['region'])
            record('Cloud Scheduler invocation requested')
            fresh=wait_for(lambda: reports()-before)
            obj=sorted(fresh)[-1]
            report=json.loads(cloud(c,'storage','cat',obj,capture=True))
            if [report['total'],report['completed']]!=counts: raise RuntimeError('Summary differs from PostgreSQL')
            record('Private report matches PostgreSQL',object=obj.split('/reports/')[-1],
                   total=report['total'],completed=report['completed'],pending=report['pending'])
    finally:
        if wait_for(ready): api(path,'DELETE',expected=204)
    record('Check passed',check=args.check)

if __name__=='__main__': main()
