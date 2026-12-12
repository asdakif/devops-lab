#!/usr/bin/env python3
"""Preview or explicitly execute teardown of this project's named lab resources."""
import argparse
import json
import time
import urllib.request
from gcp import STATE, TF, cloud, kube, outputs, run, write_private

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--confirm-project',required=True)
    p.add_argument('--data-exported',action='store_true')
    p.add_argument('--execute',action='store_true')
    a=p.parse_args(); c=outputs()
    if a.confirm_project!=c['project']: p.error('Project confirmation does not match Terraform outputs')
    print(json.dumps({'project':c['project'],'cluster':c['cluster'],'database':c['database_vm'],
                      'bucket_to_empty':c['bucket'],'function_and_scheduler':c['prefix']+'-summary'},indent=2))
    if not a.execute:
        print('Preview only. Export reports/backups/evidence, then add --data-exported --execute to delete these resources.')
        return
    if not a.data_exported: p.error('Export required data before using --data-exported --execute')
    # IAM and state remain available until cloud-managed dependents are removed.
    name=c['prefix']+'-summary'
    jobs=json.loads(cloud(c,'scheduler','jobs','list','--location',c['region'],'--format=json',capture=True))
    if any(x['name'].endswith('/'+name) for x in jobs):
        cloud(c,'scheduler','jobs','delete',name,'--location',c['region'])
    functions=json.loads(cloud(c,'functions','list','--regions',c['region'],'--format=json',capture=True))
    if any(x['name'].endswith('/'+name) for x in functions):
        cloud(c,'functions','delete',name,'--gen2','--region',c['region'])
    cloud(c,'container','clusters','get-credentials',c['cluster'],'--zone',c['zone'])
    kube(c,'-n','cmpe48a','delete','ingress','task-api','--ignore-not-found','--timeout=600s')
    # Wait for the ingress controller to release the reserved frontend address.
    for _ in range(120):
        rules=json.loads(cloud(c,'compute','forwarding-rules','list','--global','--format=json',capture=True))
        if not any(x.get('IPAddress')==c['ip'] for x in rules): break
        time.sleep(5)
    else: raise RuntimeError('Load balancer still owns the address; inspect before retrying cleanup')
    token=cloud(c,'auth','print-access-token',capture=True)
    request=urllib.request.Request('https://storage.googleapis.com/storage/v1/b/'+c['bucket']+'/o?maxResults=1',
                                   headers={'Authorization':'Bearer '+token})
    with urllib.request.urlopen(request,timeout=30) as response: objects=json.load(response)
    if objects.get('items'): cloud(c,'storage','rm','--recursive','gs://'+c['bucket']+'/**')
    # Disable protection in state before destroy (a provider requirement).
    variables=json.loads((STATE/'terraform.tfvars.json').read_text())
    variables['deletion_protection']=False
    write_private(STATE/'cleanup.tfvars.json',json.dumps(variables))
    base=['terraform',f'-chdir={TF}']
    run(base+['plan','-var-file='+str(STATE/'cleanup.tfvars.json'),'-out='+str(STATE/'unprotect.tfplan')])
    run(base+['apply',str(STATE/'unprotect.tfplan')])
    run(base+['plan','-destroy','-var-file='+str(STATE/'cleanup.tfvars.json'),'-out='+str(STATE/'destroy.tfplan')])
    run(base+['apply',str(STATE/'destroy.tfplan')])
    print('Terraform lab resources removed. Review Cloud Build source buckets, gcf-artifacts, logs and Billing for residuals; shared service-managed resources were not blindly deleted.')

if __name__=='__main__': main()
