#!/usr/bin/env python3
"""Explicit, resumable GCP deployment steps. Credentials stay outside Git."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import shutil

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / '.gcp-local'
TF = ROOT / 'infra/gcp'

def run(args, *, capture=False, data=None, env=None, cwd=ROOT):
    result = subprocess.run([str(a) for a in args], cwd=cwd, input=data, text=True,
                            stdout=subprocess.PIPE if capture else None, check=True, env=env)
    return result.stdout.strip() if capture else None

def write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream: stream.write(text)

def settings(): return json.loads((STATE / 'settings.json').read_text())
def outputs(): return json.loads(run(['terraform', f'-chdir={TF}', 'output', '-json', 'config'], capture=True))
def cloud(config, *args, capture=False, data=None):
    return run(['gcloud', *args, '--project', config['project'], '--quiet'], capture=capture, data=data)
def secret(config, name):
    return cloud(config, 'secrets', 'versions', 'access', 'latest', '--secret', config['prefix']+'-'+name, capture=True)
def ensure_kube_plugin():
    # Homebrew's gcloud shim may omit the SDK's component directory.
    if not shutil.which('gke-gcloud-auth-plugin'):
        sdk=run(['gcloud','info','--format=value(installation.sdk_root)'],capture=True)
        os.environ['PATH']=str(Path(sdk)/'bin')+os.pathsep+os.environ['PATH']
    if not shutil.which('gke-gcloud-auth-plugin'):
        raise SystemExit('Install gke-gcloud-auth-plugin in the active Google Cloud SDK')

def kube(config, *args, data=None, capture=False):
    ensure_kube_plugin()
    ctx = f"gke_{config['project']}_{config['zone']}_{config['cluster']}"
    return run(['kubectl', '--context', ctx, *args], data=data, capture=capture)

def configure(args):
    import ipaddress
    ip = ipaddress.ip_network(args.admin_cidr)
    if ip.version != 4 or ip.prefixlen != 32: raise SystemExit('admin-cidr must be IPv4 /32')
    config = {'project':args.project, 'region':'us-central1', 'zone':'us-central1-a', 'prefix':'cmpe48a'}
    account = run(['gcloud','auth','list','--filter=status:ACTIVE','--format=value(account)'], capture=True)
    if not account: raise SystemExit('Run gcloud auth login --update-adc first')
    billing = json.loads(cloud(config, 'billing','projects','describe',args.project,'--format=json', capture=True))
    if not billing.get('billingEnabled'): raise SystemExit('Project billing is not enabled')
    # The operator must inspect Credits in Console; billingEnabled is not a credit balance.
    write_private(STATE/'settings.json',json.dumps(config,indent=2))
    write_private(STATE/'terraform.tfvars.json',json.dumps({'project_id':args.project,'admin_cidr':args.admin_cidr},indent=2))
    print('Configured project:',args.project, '| Verify remaining trial balance in Console before infra-apply.')

def seed(config):
    for name in ['db-password','api-token']:
        sid=config['prefix']+'-'+name
        versions=json.loads(cloud(config,'secrets','versions','list',sid,'--filter=state:ENABLED','--format=json',capture=True))
        if not versions:
            cloud(config,'secrets','versions','add',sid,'--data-file=-',data=secrets.token_hex(32))
    print('Secret versions available; credential values were not printed.')

def publish_image(config):
    cloud(config,'auth','configure-docker',config['region']+'-docker.pkg.dev')
    import hashlib
    # Include uncommitted source changes in the image identity, not just HEAD.
    digest=hashlib.sha256()
    for p in [ROOT/'Dockerfile',ROOT/'package.json',ROOT/'package-lock.json',*sorted((ROOT/'src').glob('*.js'))]: digest.update(p.read_bytes())
    version=digest.hexdigest()[:16]
    image=config['image_repository']+'/task-api:'+version
    run(['docker','buildx','build','--platform','linux/amd64','--build-arg','APP_VERSION='+version,'--tag',image,'--push','.'])
    pinned=cloud(config,'artifacts','docker','images','describe',image,'--format=value(image_summary.fully_qualified_digest)',capture=True)
    if '@sha256:' not in pinned: raise RuntimeError('Image digest could not be verified')
    return pinned

def deploy_app(config):
    ensure_kube_plugin()
    cloud(config,'container','clusters','get-credentials',config['cluster'],'--zone',config['zone'])
    pinned=publish_image(config)
    namespace={'apiVersion':'v1','kind':'Namespace','metadata':{'name':'cmpe48a'}}
    kube(config,'apply','-f','-',data=json.dumps(namespace))
    sec={'apiVersion':'v1','kind':'Secret','metadata':{'name':'task-api','namespace':'cmpe48a'},'type':'Opaque',
         'stringData':{'API_TOKEN':secret(config,'api-token'),'DATABASE_URL':'postgresql://devops:'+secret(config,'db-password')+'@'+config['database_ip']+':5432/devops'}}
    # Server-side apply does not store plaintext stringData in last-applied annotations.
    kube(config,'apply','--server-side','--field-manager=cmpe48a','-f','-',data=json.dumps(sec))
    manifest=(ROOT/'infra/k8s/api.yaml').read_text().replace('task-api:local',pinned)
    kube(config,'apply','-f','-',data=manifest)
    kube(config,'apply','-f',ROOT/'infra/k8s/hpa.yaml')
    service_patch={'metadata':{'annotations':{'cloud.google.com/neg':'{"ingress": true}', 'cloud.google.com/backend-config':'{"default":"task-api"}'}}}
    kube(config,'-n','cmpe48a','patch','service','task-api','--type=merge','-p',json.dumps(service_patch))
    resources=[
      {'apiVersion':'cloud.google.com/v1','kind':'BackendConfig','metadata':{'name':'task-api','namespace':'cmpe48a'},
       'spec':{'healthCheck':{'checkIntervalSec':10,'timeoutSec':5,'type':'HTTP','requestPath':'/health/ready','port':3000}}},
      {'apiVersion':'networking.gke.io/v1','kind':'ManagedCertificate','metadata':{'name':'task-api','namespace':'cmpe48a'},'spec':{'domains':[config['hostname']]}},
      {'apiVersion':'networking.k8s.io/v1','kind':'Ingress','metadata':{'name':'task-api','namespace':'cmpe48a','annotations':{
        'kubernetes.io/ingress.class':'gce','kubernetes.io/ingress.global-static-ip-name':config['ip_name'],
        'networking.gke.io/managed-certificates':'task-api'}},
       'spec':{'defaultBackend':{'service':{'name':'task-api','port':{'number':80}}}}},
    ]
    for resource in resources: kube(config,'apply','-f','-',data=json.dumps(resource))
    kube(config,'-n','cmpe48a','rollout','status','deployment/task-api','--timeout=300s')
    write_private(STATE/'deployment.json',json.dumps({'image':pinned,'url':'https://'+config['hostname']},indent=2))
    print('API pods ready. Wait for ManagedCertificate Active before sending the API token over HTTPS.')
    print('HTTPS endpoint: https://'+config['hostname'])

def deploy_function(config):
    import urllib.request
    base='https://'+config['hostname']
    with urllib.request.urlopen(base+'/health/ready',timeout=15) as r:
        if r.status!=200: raise RuntimeError('API HTTPS is not ready')
    kube(config,'-n','cmpe48a','annotate','ingress','task-api','kubernetes.io/ingress.allow-http=false','--overwrite')
    publish_function(config,base)

def publish_function(config,base):
    write_private(STATE/'function-env.json',json.dumps({'API_BASE_URL':base,'REPORT_BUCKET':config['bucket']}))
    name=config['prefix']+'-summary'
    cloud(config,'functions','deploy',name,'--gen2','--region',config['region'],'--runtime=nodejs24',
          '--source',ROOT/'functions/task-summary','--entry-point=taskSummary','--trigger-http','--no-allow-unauthenticated',
          '--service-account',config['reporter_sa'],'--memory=512Mi','--cpu=1','--min-instances=0','--max-instances=1',
          '--build-service-account','projects/'+config['project']+'/serviceAccounts/'+config['prefix']+'-build@'+config['project']+'.iam.gserviceaccount.com',
          '--concurrency=1','--timeout=120s','--env-vars-file',STATE/'function-env.json',
          '--set-secrets','API_TOKEN='+config['prefix']+'-api-token:latest')
    details=json.loads(cloud(config,'functions','describe',name,'--gen2','--region',config['region'],'--format=json',capture=True))
    service=details['serviceConfig']['service'].split('/')[-1]
    uri=details['serviceConfig']['uri']
    cloud(config,'run','services','add-iam-policy-binding',service,'--region',config['region'],
          '--member=serviceAccount:'+config['scheduler_sa'],'--role=roles/run.invoker')
    jobs=json.loads(cloud(config,'scheduler','jobs','list','--location',config['region'],'--format=json',capture=True))
    action='update' if any(j['name'].endswith('/'+name) for j in jobs) else 'create'
    cloud(config,'scheduler','jobs',action,'http',name,'--location',config['region'],'--schedule=0 9 * * *',
          '--time-zone=Europe/Istanbul','--uri',uri,'--http-method=POST',
          '--oidc-service-account-email',config['scheduler_sa'],'--oidc-token-audience',uri,'--attempt-deadline=180s')
    write_private(STATE/'function.json',json.dumps({'name':name,'uri':uri,'service':service},indent=2))
    print('Authenticated function and daily Scheduler job deployed.')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step',choices=['configure','infra-plan','infra-apply','seed-secrets','app','function','smoke','outputs'])
    parser.add_argument('--project'); parser.add_argument('--admin-cidr')
    args=parser.parse_args()
    if args.step=='configure':
        if not args.project or not args.admin_cidr: parser.error('configure requires --project and --admin-cidr')
        return configure(args)
    config=settings()
    if args.step=='infra-plan':
        run(['terraform',f'-chdir={TF}','init'])
        run(['terraform',f'-chdir={TF}','plan','-var-file='+str(STATE/'terraform.tfvars.json'),'-out='+str(STATE/'infra.tfplan')])
    elif args.step=='infra-apply':
        run(['terraform',f'-chdir={TF}','apply',str(STATE/'infra.tfplan')]); config=outputs(); seed(config)
        cloud(config,'compute','ssh',config['database_vm'],'--zone',config['zone'],'--tunnel-through-iap',
              '--command','sudo systemctl restart google-startup-scripts.service && for i in $(seq 1 60); do sudo docker exec task-postgres pg_isready -U devops && exit 0; sleep 2; done; exit 1')
    elif args.step=='seed-secrets': seed(outputs())
    elif args.step=='app': deploy_app(outputs())
    elif args.step=='function': deploy_function(outputs())
    elif args.step=='smoke':
        config=outputs(); env={**os.environ,'BASE_URL':'https://'+config['hostname'],'API_TOKEN':secret(config,'api-token')}
        run(['node','scripts/smoke.mjs'],env=env)
    elif args.step=='outputs': print(json.dumps(outputs(),indent=2))

if __name__=='__main__': main()
