#!/usr/bin/env python3
"""Create plots and a summary only from existing Locust evidence directories."""
import argparse
import csv
import json
import math
import datetime as dt
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

def analyze(root):
    results=[]
    for metadata in sorted(root.glob('*/metadata.json')):
        folder=metadata.parent; meta=json.loads(metadata.read_text())
        stats=folder/'locust_stats.csv'
        if not stats.exists(): continue
        row=next((r for r in csv.DictReader(stats.open()) if r['Name']=='Aggregated'),None)
        if row is None: continue
        requests=int(row['Request Count']); failures=int(row['Failure Count'])
        item={'run':folder.name,'environment':meta['environment'],'mode':meta['mode'],'users':meta['users'],
              'repeat':meta['repeat'],'requests':requests,'failures':failures,
              'failure_percent':100*failures/requests if requests else None,
              'rps':float(row['Requests/s']),'p95_ms':float(row['95%']),
              'average_ms':float(row['Average Response Time']),'duration_s':meta['seconds'],
              'warning':'Whole-run CSV includes ramp-up; teardown requests may be absent from the final CSV snapshot.'}
        samples=[json.loads(line) for line in (folder/'resources.jsonl').read_text().splitlines()]
        if samples:
            origin=dt.datetime.fromisoformat(samples[0]['at'])
            seconds=[(dt.datetime.fromisoformat(s['at'])-origin).total_seconds() for s in samples]
            cpus=[s['client_cpu_percent'] for s in samples]
            replicas=[]; api_cpu=[]; db_cpu=[]
            def cpu_milli(value):
                for suffix,multiplier in [('n',1e-6),('u',1e-3),('m',1)]:
                    if value.endswith(suffix): return float(value[:-1])*multiplier
                return float(value)*1000
            for sample in samples:
                pods=json.loads(sample['pods']['stdout']).get('items',[]) if sample['pods']['returncode']==0 else []
                replicas.append(sum(p.get('status',{}).get('phase')=='Running' for p in pods))
                usage={'task-api':0.,'local-db':0.}
                valid=sample['pod_metrics']['returncode']==0
                if valid:
                    for pod in json.loads(sample['pod_metrics']['stdout']).get('items',[]):
                        for prefix in usage:
                            if pod['metadata']['name'].startswith(prefix+'-'):
                                usage[prefix]+=sum(cpu_milli(c['usage']['cpu']) for c in pod['containers'])
                api_cpu.append(usage['task-api'] if valid else math.nan)
                db_cpu.append(usage['local-db'] if valid else math.nan)
            fig,axes=plt.subplots(3,1,figsize=(8,7),sharex=True,layout='constrained')
            axes[0].plot(seconds,cpus);axes[0].set_ylabel('Laptop CPU %')
            axes[1].plot(seconds,api_cpu,label='API pods')
            if meta['environment']=='local': axes[1].plot(seconds,db_cpu,label='Local database')
            axes[1].set_ylabel('CPU millicores');axes[1].legend()
            axes[2].step(seconds,replicas,where='post');axes[2].set_ylabel('Running API pods')
            axes[2].set_xlabel('Seconds since first resource sample')
            for ax in axes: ax.grid(alpha=.2)
            fig.suptitle(f"{meta['environment'].upper()} | {meta['users']} users | repeat {meta['repeat']} | sampled resources")
            fig.savefig(folder/'resources.png',dpi=160);plt.close(fig)
            item['laptop_cpu_mean_percent']=sum(cpus)/len(cpus)
            item['laptop_cpu_peak_percent']=max(cpus)
            item['resource_samples']=len(samples)
        history=folder/'locust_stats_history.csv'
        if history.exists():
            records=[r for r in csv.DictReader(history.open()) if r['Name']=='Aggregated']
            if records:
                start=float(records[0]['Timestamp'])
                x=[float(r['Timestamp'])-start for r in records]
                fig,axes=plt.subplots(3,1,figsize=(8,7),sharex=True,layout='constrained')
                for ax,key,label in zip(axes,['Requests/s','95%','User Count'],['RPS','p95 (ms)','Users']):
                    values=[float(r[key]) if r[key] not in ('N/A','') else math.nan for r in records]
                    ax.plot(x,values,color='#087d85'); ax.set_ylabel(label); ax.grid(alpha=.2)
                axes[-1].set_xlabel('Seconds since first statistics sample')
                fig.suptitle(f"{meta['environment'].upper()} | {meta['mode']} | {meta['users']} users | repeat {meta['repeat']}")
                fig.savefig(folder/'timeseries.png',dpi=160); plt.close(fig)
        results.append(item)
    if not results: raise SystemExit('No real Locust results found; nothing generated.')
    (root/'summary.json').write_text(json.dumps(results,indent=2))
    fig,axes=plt.subplots(1,2,figsize=(10,4),layout='constrained')
    labels=[f"{r['mode']}\nu={r['users']} / #{r['repeat']}" for r in results]
    for ax,key,title in zip(axes,['rps','p95_ms'],['Throughput (RPS)','p95 latency (ms)']):
        ax.bar(labels,[r[key] for r in results],color='#087d85'); ax.set_title(title); ax.grid(axis='y',alpha=.2)
    fig.suptitle(root.name.upper()+' - measured whole-run results (not capacity guarantees)')
    fig.savefig(root/'comparison.png',dpi=160); plt.close(fig)
    print(json.dumps(results,indent=2))
if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('directory',type=Path); analyze(p.parse_args().directory)
