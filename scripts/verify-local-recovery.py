#!/usr/bin/env python3
"""Verify local PVC recovery and backup restore; never targets a cloud context."""
import datetime as dt
import json
from pathlib import Path
import subprocess
import uuid

ROOT=Path(__file__).resolve().parents[1]
K=['kubectl','--context','kind-cmpe48a-local','-n','cmpe48a']
def run(args,data=None):
    return subprocess.check_output(args,input=data,cwd=ROOT)
def api(method,path,body=None):
    script="const r=await fetch('http://127.0.0.1:3000'+"+json.dumps(path)+",{method:"+json.dumps(method)+",headers:{Authorization:'Bearer '+process.env.API_TOKEN,'Content-Type':'application/json'},body:"+(json.dumps(json.dumps(body)) if body is not None else 'undefined')+"});if(!r.ok)throw Error('HTTP '+r.status);console.log(await r.text());"
    raw=run(K+['exec','deployment/task-api','--','node','--input-type=module','-e',script]).decode().strip()
    return json.loads(raw) if raw else None
def main():
    report={'environment':'local-kind-only','at':dt.datetime.now(dt.timezone.utc).isoformat(),'checks':[]}
    task=api('POST','/tasks',{'title':'recovery-'+str(uuid.uuid4())})
    identifier=task['id']; container='cmpe48a-restore-'+uuid.uuid4().hex[:8]
    try:
        for deployment in ['task-api','local-db']:
            run(K+['rollout','restart','deployment/'+deployment])
            run(K+['rollout','status','deployment/'+deployment,'--timeout=180s'])
            # Pod readiness and Service endpoint propagation are not simultaneous.
            wait="let ready=false;for(let i=0;i<60;i++){try{const r=await fetch('http://127.0.0.1:3000/health/ready',{signal:AbortSignal.timeout(4000)});if(r.ok){ready=true;break}}catch{}await new Promise(r=>setTimeout(r,1000));}if(!ready)throw Error('API readiness did not recover');"
            run(K+['exec','deployment/task-api','--','node','--input-type=module','-e',wait])
            current=api('GET','/tasks/'+identifier)
            assert current['title']==task['title']
            report['checks'].append({'check':deployment+' restart preserves task','passed':True})
        dump=run(K+['exec','deployment/local-db','--','pg_dump','-U','devops','-d','devops','-Fc'])
        source_count=run(K+['exec','deployment/local-db','--','psql','-U','devops','-d','devops','-Atc','SELECT count(*) FROM tasks']).decode().strip()
        # No network and no published port. Authentication is local to this disposable container.
        run(['docker','run','-d','--name',container,'--network','none','-e','POSTGRES_HOST_AUTH_METHOD=trust','postgres:17-alpine'])
        import time
        for _ in range(60):
            check=subprocess.run(['docker','exec',container,'pg_isready','-U','postgres'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if check.returncode==0: break
            time.sleep(1)
        else: raise RuntimeError('Isolated restore database did not start')
        run(['docker','exec',container,'createdb','-U','postgres','restorecheck'])
        run(['docker','exec','-i',container,'pg_restore','-U','postgres','--no-owner','--no-privileges','--exit-on-error','-d','restorecheck'],dump)
        count=run(['docker','exec',container,'psql','-U','postgres','-d','restorecheck','-Atc','SELECT count(*) FROM tasks']).decode().strip()
        assert count==source_count
        found=run(['docker','exec',container,'psql','-U','postgres','-d','restorecheck','-Atc',"SELECT id FROM tasks WHERE id='"+identifier+"'"]).decode().strip()
        assert found==identifier
        report['checks'].append({'check':'isolated pg_dump / pg_restore','passed':True,'rows':int(count),'dump_bytes':len(dump)})
    finally:
        subprocess.run(['docker','rm','-f',container],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try: api('DELETE','/tasks/'+identifier)
        except subprocess.CalledProcessError:
            print('Cleanup could not delete the known test task:',identifier)
    target=ROOT/'evidence/local/recovery.json';target.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))
if __name__=='__main__': main()
