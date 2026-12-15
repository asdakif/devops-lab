# CMPE48A: GCP Task API

The course deployment was tested on 12 December 2026 in us-central1-a. The [evidence index](../evidence/README.md) separates its results from the earlier local baseline. The existing Railway deployment runs independently.

## Architecture

```mermaid
flowchart TD
  C[API client / Locust on laptop] -->|HTTPS + Bearer token| L[External Application Load Balancer]
  L --> K[GKE Standard / Task API Deployment / HPA 1-3 pods]
  K -->|Private IP / TCP 5432| D[Compute Engine Ubuntu VM / PostgreSQL 17 / persistent data disk]
  S[Cloud Scheduler / IAM identity] --> F[Google Cloud Function 2nd gen / daily summary]
  F -->|Authenticated HTTPS / paginated reads| L
  F --> B[Private Cloud Storage / reports]
  D -.->|pg_dump / daily backups| B
  N[Cloud NAT] --- K
  N --- D
```

GKE and the database VM use one VPC/zone in `us-central1`. Private nodes have outbound NAT; database traffic is not exposed to the Internet. The default lab hostname uses the ingress IP and public `sslip.io` DNS. A Google-managed certificate must become Active before token-bearing traffic is sent. A custom hostname can replace this temporary lab dependency. The deployment has one worker and one database VM: it is deliberately not highly available. HPA changes pod count, not machine capacity.

The reporting function reads pages of tasks, deduplicates IDs, counts completed/pending tasks, and writes a timestamp/UUID-named JSON report. Reports are best-effort views during concurrent writes. An upstream error or exceeded page limit returns failure instead of saving a misleading partial report. Storage uses create-only writes; IAM restricts invocation to permitted identities, including the scheduler.

## Prerequisites and credentials

- Node.js 24, Docker with buildx, Python 3, Terraform >=1.6, `gcloud`, `kubectl`, GKE auth plugin.
- For local Kubernetes: `kind`. The cluster name is `cmpe48a-local`.
- Existing GCP project with linked billing and permission to provision the listed resources/IAM bindings.
- `gcloud auth login --update-adc` prepares CLI and Terraform credentials. Do not put keys/tokens in Git.
- Check the current trial credit in Billing > Credits and confirm the selected project's billing account before applying infrastructure. A past screenshot is not a current balance.

Terraform state, saved plans, configuration and local credentials are ignored by Git. Secret values are generated separately into Secret Manager, never placed in Terraform variables/state. The VM retrieves only its database credential; the function retrieves only the API token. The script loads API credentials into a Kubernetes Secret without printing them. Local test secrets are disposable and live in `.gcp-local/` with mode 0600.

## Local verification first

```bash
npm ci
npm run check
npm test
npm ci --prefix functions/task-summary
npm test --prefix functions/task-summary
kind create cluster --name cmpe48a-local --wait 120s
python3 scripts/local-k8s.py
kubectl --context kind-cmpe48a-local -n cmpe48a port-forward service/task-api 18080:80
```

The local database is a PostgreSQL container with a PVC. It substitutes for the cloud VM only during validation. Local performance through `kubectl port-forward` reaches one API pod and does **not** demonstrate multi-replica load distribution or GCP capacity.

For local CPU measurements/HPA validation, install metrics-server v0.9.1. Its `--kubelet-insecure-tls` setting is only for the disposable kind cluster; do not apply that exception to GKE. GKE provides resource metrics separately.

## GCP deployment

Each step is explicit and resumable. Replace placeholders; do not paste angle brackets into the shell.

```bash
python3 scripts/gcp.py configure --project YOUR_PROJECT_ID --admin-cidr YOUR_PUBLIC_IPV4/32
python3 scripts/gcp.py infra-plan
# Inspect the plan and billing/credit before the next command creates billable resources.
python3 scripts/gcp.py infra-apply
python3 scripts/gcp.py app
python3 scripts/gcp.py outputs
```

`infra-apply` creates the VPC/subnet, NAT, zonal GKE cluster/node, private database VM and data disk, Artifact Registry, bucket, secrets metadata and IAM identities. It then seeds missing secret versions and restarts the VM startup service through IAP. The database startup waits for the secret, initializes only an unformatted data disk, and starts PostgreSQL 17. Existing enabled credentials are reused. The operator needs IAP tunnel access and OS Login administrator permissions for VM verification. Do not recreate/reset a populated database volume to change its password.

`app` builds/pushes an amd64 image, resolves its immutable digest, applies Kubernetes Secrets/Deployment/Service/HPA and configures NEG, readiness health check, ingress and managed certificate. The source tree, not only Git HEAD, determines its build tag. The script uses an explicit GKE context, keeping the local cluster separate.

Inspect the certificate:

```bash
kubectl --context YOUR_GKE_CONTEXT -n cmpe48a get managedcertificate task-api
```

Once Active and HTTPS readiness succeeds:

```bash
python3 scripts/gcp.py smoke
python3 scripts/gcp.py function
```

The function step also disables the HTTP ingress frontend. It deploys the HTTP function with Node.js 24, 512 MiB, one CPU, min instances 0/max 1, grants the Scheduler identity invocation permission, and schedules daily execution at 09:00 Europe/Istanbul. Its deploy command and IAM setup are versioned in `scripts/gcp.py` (the bonus Terraform portion covers the core infrastructure).

## Verification and evidence

Run the following outside a benchmark window. The recovery test replaces the API pod and reboots the lab VM. It briefly interrupts database service. It checks that the boot ID changed and that the same completed test task survived. The script downloads its own pg_dump object into memory and restores it to a disposable local container without published ports.

```bash
python3 scripts/cloud-check.py demo
python3 scripts/cloud-check.py summary
python3 scripts/cloud-check.py recovery --restart-lab --via-kube
```

The recovery run uses kubectl exec on GKE while the public certificate is being issued. For a separate HTTPS recovery test omit --via-kube. The demo and summary always use HTTPS. The latter triggers the existing Scheduler job and checks a newly created private object against SQL counts. Use a quiet dataset for this check.

Acceptance criteria

1. All pods ready, certificate Active, external HTTPS smoke succeeds, invalid/no token gives 401.
2. Create a task, restart the API Deployment, and read the same task. Separately reboot the database VM and verify recovery/data persistence.
3. Invoke Scheduler, inspect successful function execution and read the generated private bucket object; compare counts at a quiet moment.
4. Run `pg_dump` backup, download it outside Git, restore to an isolated PostgreSQL container and compare row counts. A backup file without a restore test is not sufficient evidence.
5. Run fixed-replica and HPA Locust experiments; collect pod CPU/memory, replica counts, laptop CPU and VM metrics. Record failures as failures.

## Performance experiment design

Each user creates a synthetic task, then lists up to 50 tasks, reads their own task or marks it complete with weights 3, 1 and 1. Users wait 1–2 seconds between actions and try to delete their own task on shutdown. If the client is interrupted, check for residual test records before repeating the experiment.

The study varied users and replica policy. A 10-second ramp gave 1, 10 and 30 new users/s. Two 60-second runs at 10 and 100 users preceded two 120-second runs at 300 users. Only the matched 300-user pair compares a single replica with HPA. For stronger inference, repeat the pair and alternate the order. A fifth run repeated the HPA test after increasing the server keep-alive timeout from 5 s to 620 s. Each distinct setting has one trial. The scripts use the final setting by default. The original server used its default five-second timeout. The revised server allows an explicit override. See [Google Cloud troubleshooting guidance](https://cloud.google.com/load-balancing/docs/https/troubleshooting-ext-https-lbs).

Run from the repository root with an authorized lab deployment and Terraform state. The runner validates the endpoint and context, reads the API token from Secret Manager and changes the replica policy. Avoid concurrent experiments. It reapplies the HPA on normal exit and handled failures. After a forced stop check the Deployment and HPA manually.

```bash
python3 -m venv .venv-gcp
.venv-gcp/bin/python -m pip install -r experiments/requirements.txt
# Reproduce the baseline only on a dedicated lab. Substitute the configured GKE context.
kubectl --context YOUR_GKE_CONTEXT -n cmpe48a set env deployment/task-api HTTP_KEEP_ALIVE_MS=5000
kubectl --context YOUR_GKE_CONTEXT -n cmpe48a rollout status deployment/task-api
.venv-gcp/bin/python experiments/cloud.py --users 10 100 --seconds 60 --modes fixed
.venv-gcp/bin/python experiments/cloud.py --users 300 --seconds 120 --modes fixed hpa
# Restore the deployed timeout for the follow-up.
kubectl --context YOUR_GKE_CONTEXT -n cmpe48a set env deployment/task-api HTTP_KEEP_ALIVE_MS=620000
kubectl --context YOUR_GKE_CONTEXT -n cmpe48a rollout status deployment/task-api
.venv-gcp/bin/python experiments/cloud.py --users 300 --seconds 120 --modes hpa
.venv-gcp/bin/python experiments/cloud_results.py
```

The final command also works offline on the published CSVs and sanitized samples. It rebuilds results.json and cloud-results.png from all complete run directories. Use a clean checkout to reproduce the submitted figures. New trials receive UTC directories. The runner accepts `--ramp`, `--wait-min`, `--wait-max` and `--repeats`. Task weights are in experiments/locustfile.py.

## Cost and lifecycle

The cluster and database VM were created around 14:00 UTC on 12 December 2026. Through 22 December at the same time the planning estimate is **$83.53** for 240 hours. The 720-hour comparison is **$214.58**. Both include $15 variable usage and 20% contingency before trial credits. See the [report](cmpe48a-final-report.pdf) for unit prices and assumptions. Monitor the actual billing account against the $300 trial ceiling. The planning date does not trigger automatic deletion.

Use project budget alerts and daily billing review; alerts do not stop resources. Set finite log and object retention. Keep the deployment only as long as needed for evaluation/demo and the confirmed submission requirements. Cleanup must cover the function, Scheduler, ingress/load balancer, cluster/node, NAT, VM/disks, images and buckets. Preserve the report, video and sanitized evidence locally first. Deletion protection is on; `force_destroy=false` protects bucket objects. See `scripts/gcp-cleanup.py` for a scoped teardown flow; it requires an explicit project confirmation and an exported-data acknowledgment.

```bash
# Preview only:
python3 scripts/gcp-cleanup.py --confirm-project YOUR_PROJECT_ID
# Destructive: only after exporting needed data and confirming evaluation is over:
python3 scripts/gcp-cleanup.py --confirm-project YOUR_PROJECT_ID --data-exported --execute
```

Cloud Functions can leave service-managed source buckets, build images and logs. Inspect these and Billing after teardown; do not delete a shared repository/bucket wholesale. The preview was checked against the deployment. Destructive teardown has not been run.

## Demonstration

The [narrated replay](cmpe48a-demo.mp4) uses recorded HTTPS responses, infrastructure and recovery checks, the scheduled report and Locust measurements. Use the demo command above for a fresh HTTPS check. Save earlier evidence before rerunning verification because each named check replaces its JSON file.
