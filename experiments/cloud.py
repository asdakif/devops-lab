#!/usr/bin/env python3
"""Run fixed and autoscaled Locust trials only against this lab's HTTPS endpoint."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from gcp import ensure_kube_plugin, outputs, secret, kube

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--users',type=int,nargs='+',required=True)
    p.add_argument('--modes',choices=['fixed','hpa'],nargs='+',default=['fixed','hpa'])
    p.add_argument('--seconds',type=int,default=120)
    p.add_argument('--repeats',type=int,default=1)
    p.add_argument('--ramp',type=int,default=10,help='Seconds to reach each target population')
    p.add_argument('--wait-min',type=float,default=1)
    p.add_argument('--wait-max',type=float,default=2)
    args=p.parse_args()
    if not (0<args.ramp<args.seconds and args.repeats>0): p.error('Invalid ramp or repeat count')
    c=outputs()
    ensure_kube_plugin()
    ctx=f"gke_{c['project']}_{c['zone']}_{c['cluster']}"
    env={**os.environ,'API_TOKEN':secret(c,'api-token')}
    try:
        for count in args.users:
            for repeat in range(1,args.repeats+1):
                for mode in args.modes:
                    subprocess.run([sys.executable,str(ROOT/'experiments/run.py'),
                          '--environment','gcp','--context',ctx,'--gcp-project',c['project'],
                          '--db-vm',c['database_vm'],'--zone',c['zone'],'--host','https://'+c['hostname'],
                          '--users',str(count),'--spawn-rate',str(count/args.ramp),'--seconds',str(args.seconds),
                          '--mode',mode,'--repeat',str(repeat),'--wait-min',str(args.wait_min),
                          '--wait-max',str(args.wait_max)],env=env,check=True)
    finally:
        kube(c,'apply','-f',ROOT/'infra/k8s/hpa.yaml')
if __name__=='__main__': main()
