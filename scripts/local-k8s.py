#!/usr/bin/env python3
"""Exercise the same API manifests in a disposable named kind cluster."""
import json
import os
from pathlib import Path
import secrets
import subprocess

ROOT=Path(__file__).resolve().parents[1]
CTX='kind-cmpe48a-local'
def run(args,data=None,capture=False):
    p=subprocess.run(args,cwd=ROOT,input=data,text=True,check=True,stdout=subprocess.PIPE if capture else None)
    return p.stdout if capture else None
def apply(obj):
    flags=['--server-side','--field-manager=cmpe48a'] if obj['kind']=='Secret' else []
    run(['kubectl','--context',CTX,'apply',*flags,'-f','-'],json.dumps(obj))
def main():
    state=ROOT/'.gcp-local'; state.mkdir(exist_ok=True)
    creds=state/'local-secrets.json'
    if creds.exists(): values=json.loads(creds.read_text())
    else:
        values={'password':secrets.token_hex(32),'token':secrets.token_hex(32)}
        fd=os.open(creds,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f: json.dump(values,f)
    run(['docker','build','--build-arg','APP_VERSION=cmpe48a-local','-t','task-api:local','.'])
    run(['kind','load','docker-image','task-api:local','--name','cmpe48a-local'])
    apply({'apiVersion':'v1','kind':'Namespace','metadata':{'name':'cmpe48a'}})
    # Database container is only a local substitute; GCP uses the dedicated VM.
    apply({'apiVersion':'v1','kind':'Secret','metadata':{'name':'local-db','namespace':'cmpe48a'},'stringData':{'POSTGRES_PASSWORD':values['password']}})
    apply({'apiVersion':'v1','kind':'PersistentVolumeClaim','metadata':{'name':'local-db','namespace':'cmpe48a'},'spec':{'accessModes':['ReadWriteOnce'],'resources':{'requests':{'storage':'1Gi'}}}})
    apply({'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'local-db','namespace':'cmpe48a'},'spec':{
      'replicas':1,'strategy':{'type':'Recreate'},'selector':{'matchLabels':{'app':'local-db'}},'template':{
       'metadata':{'labels':{'app':'local-db'}},'spec':{'containers':[{'name':'postgres','image':'postgres:17-alpine',
        'envFrom':[{'secretRef':{'name':'local-db'}}],'env':[{'name':'POSTGRES_USER','value':'devops'},{'name':'POSTGRES_DB','value':'devops'}],
        'ports':[{'containerPort':5432}],'resources':{'requests':{'cpu':'100m','memory':'128Mi'},'limits':{'memory':'512Mi'}},
        'readinessProbe':{'exec':{'command':['pg_isready','-U','devops']},'periodSeconds':2},
        'volumeMounts':[{'name':'data','mountPath':'/var/lib/postgresql/data'}]}],
       'volumes':[{'name':'data','persistentVolumeClaim':{'claimName':'local-db'}}]}}}})
    apply({'apiVersion':'v1','kind':'Service','metadata':{'name':'local-db','namespace':'cmpe48a'},'spec':{'selector':{'app':'local-db'},'ports':[{'port':5432}]}})
    sec={'apiVersion':'v1','kind':'Secret','metadata':{'name':'task-api','namespace':'cmpe48a'},'stringData':{
      'DATABASE_URL':'postgresql://devops:'+values['password']+'@local-db:5432/devops','API_TOKEN':values['token']}}
    run(['kubectl','--context',CTX,'apply','--server-side','--field-manager=cmpe48a','-f','-'],json.dumps(sec))
    run(['kubectl','--context',CTX,'-n','cmpe48a','rollout','status','deployment/local-db','--timeout=180s'])
    run(['kubectl','--context',CTX,'apply','-f','infra/k8s/api.yaml'])
    run(['kubectl','--context',CTX,'-n','cmpe48a','rollout','status','deployment/task-api','--timeout=180s'])
    print('Local deployment ready; port-forward service/task-api 18080:80 in namespace cmpe48a.')
if __name__=='__main__': main()
