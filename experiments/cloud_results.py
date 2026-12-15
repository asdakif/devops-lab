"""Summarize cloud measurements without publishing raw kubectl / SSH responses."""
import csv
import datetime as dt
import json
from pathlib import Path
from statistics import mean
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

def quantity(s):
    for suffix,scale in [('Ki',1024),('Mi',1024**2),('Gi',1024**3),('n',1e-9),('u',1e-6),('m',1e-3)]:
        if s.endswith(suffix): return float(s[:-len(suffix)])*scale
    return float(s)

def sample(s):
    r={'time':s['at'],'client_cpu_pct':s['client_cpu_percent'],'client_mem_pct':s['client_memory_percent']}
    def items(key):
        return json.loads(s[key]['stdout'])['items'] if not s[key]['returncode'] else None
    pods=items('pods')
    if pods is not None:
        # A missing override means the baseline Node server used 5 seconds.
        values={int(next((v['value'] for v in c.get('env',[]) if v['name']=='HTTP_KEEP_ALIVE_MS'),5000))
                for pod in pods for c in pod['spec']['containers'] if c['name']=='api'}
        if len(values)==1: r['keep_alive_ms']=values.pop()
        r['ready']=sum(any(c['type']=='Ready' and c['status']=='True' for c in p['status'].get('conditions',[])) for p in pods)
    hpa=items('hpa')
    if hpa: r['desired']=hpa[0].get('status',{}).get('desiredReplicas')
    metrics=items('pod_metrics') or []
    usage=[c['usage'] for m in metrics if m['metadata']['name'].startswith('task-api-') for c in m['containers']]
    if usage:
        r['api_mcpu']=round(sum(quantity(c['cpu'])*1000 for c in usage),2)
        r['api_mib']=round(sum(quantity(c['memory'])/2**20 for c in usage),2)
    vm=s.get('database_vm')
    if vm and vm['returncode']==0:
        lines=vm['stdout'].splitlines()
        row=[line.split() for line in lines if len(line.split())>=17 and line.split()[0].isdigit()][-1]
        r['vm_busy_pct']=100-int(row[14])
        mem=next(line.split() for line in lines if line.startswith('Mem:'))
        r['vm_used_mib']=round(int(mem[2])/2**20,1)
    return r

def main():
    root=Path(__file__).resolve().parents[1]/'evidence/gcp'
    rows=[]
    for folder in sorted(root.glob('*/locust_stats.csv')):
        meta=folder.parent/'metadata.json'
        public=folder.parent/'parameters.json'
        if not meta.exists() and public.exists(): meta=public
        if not meta.exists(): continue
        m=json.loads(meta.read_text())
        d=meta.parent
        if m['environment']!='gcp': continue
        public.write_text(json.dumps({k:m[k] for k in ['environment','started_at','finished_at','mode','users','spawn_rate','repeat','seconds','wait_min','wait_max','replicas','client_architecture','locust_exit_code']},indent=2)+'\n')
        stats=next(x for x in csv.DictReader((d/'locust_stats.csv').open()) if x['Name']=='Aggregated')
        n=int(stats['Request Count'])
        if not n: raise ValueError('No requests recorded in '+str(d))
        out={'run':d.name,**{k:m[k] for k in ['users','mode','repeat','seconds','spawn_rate','wait_min','wait_max']},
             'requests':n,'failures':int(stats['Failure Count']),'rps':round(float(stats['Requests/s']),2),
             'p50_ms':float(stats['50%']),'p95_ms':float(stats['95%'])}
        raw=d/'resources.jsonl'
        clean=d/'samples.json'
        if raw.exists():
            samples=[sample(json.loads(line)) for line in raw.read_text().splitlines()]
            clean.write_text(json.dumps(samples,indent=2)+'\n')
        else: samples=json.loads(clean.read_text())
        for key in ['api_mcpu','api_mib','client_cpu_pct','ready','vm_busy_pct','vm_used_mib']:
            values=[s[key] for s in samples if s.get(key) is not None]
            out[key+'_max']=max(values,default=None)
            out[key+'_mean']=round(mean(values),2) if values else None
        keep_alive={s['keep_alive_ms'] for s in samples if 'keep_alive_ms' in s}
        out['keep_alive_ms']=keep_alive.pop() if len(keep_alive)==1 else None
        out['vm_samples']=sum('vm_busy_pct' in s for s in samples)
        rows.append(out)
    if not rows: raise SystemExit('No completed cloud trials')
    (root/'results.json').write_text(json.dumps(rows,indent=2)+'\n')
    fig,axes=plt.subplots(2,2,figsize=(11,6.5),layout='constrained')
    colors=['#117E78' if r['mode']=='hpa' else '#284562' for r in rows]
    names=[f"{r['users']} / {r['mode']}\n{r['keep_alive_ms']//1000 if r['keep_alive_ms'] else '?'} s idle" for r in rows]
    for ax,(field,title) in zip(axes.flat,[('rps','Throughput (requests/s)'),('p95_ms','p95 response time (ms)'),('api_mcpu_max','Peak sampled API CPU (millicores)'),('ready_max','Maximum ready API pods')]):
        vals=[r[field] if r[field] is not None else float('nan') for r in rows]
        bars=ax.bar(range(len(rows)),vals,color=colors,width=.62)
        ax.bar_label(bars,fmt='%g',fontsize=8,padding=2)
        ax.set_xticks(range(len(rows)),names,fontsize=7)
        ax.set_title(title,fontsize=11)
        ax.spines[['right','top']].set_visible(False)
        ax.margins(y=.20)
    fig.suptitle('Google Cloud   /   Whole-run Locust results and resource samples',fontsize=14)
    fig.savefig(root/'cloud-results.png',dpi=170)
    print(json.dumps(rows,indent=2))
if __name__=='__main__': main()
