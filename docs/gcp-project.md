# CMPE48A: GCP Task API

This extends the existing task application for the CMPE48A term project. The Railway deployment is independent. The GCP deployment and performance evidence must be verified separately; files and local tests alone are not proof of a running cloud system.

Read the [implementation and local-validation report](cmpe48a-implementation-report.pdf) and [evidence status](../evidence/README.md). Cloud acceptance is pending operator authentication.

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

Required cloud acceptance checks, to be recorded after authentication/deployment:

1. All pods ready, certificate Active, external HTTPS smoke succeeds, invalid/no token gives 401.
2. Create a task, restart the API Deployment, and read the same task. Separately reboot the database VM and verify recovery/data persistence.
3. Invoke Scheduler, inspect successful function execution and read the generated private bucket object; compare counts at a quiet moment.
4. Run `pg_dump` backup, download it outside Git, restore to an isolated PostgreSQL container and compare row counts. A backup file without a restore test is not sufficient evidence.
5. Run fixed-replica and HPA Locust experiments; collect pod CPU/memory, replica counts, laptop CPU and VM metrics. Record failures as failures.

## Performance experiment design

Independent variables: users (start 10, then 50, 100, increase as needed), spawn rate, wait time, task mix, fixed replicas versus HPA. Keep all but the chosen variable constant in each comparison. Default task selection weights are list 3, read 1, complete 1; each user creates one synthetic task at start and deletes it at stop. Failed/stopped processes may leave synthetic tasks; clean only known test IDs.

Dependent variables: RPS, p50/p95 latency, failure percentage, API and database CPU/memory, HPA desired/current replicas, and laptop CPU. Compare at least three repeated cloud runs per key configuration. A 180-second run with a short ramp-up allows an initial warm-up and a stable observation interval; use CSV history rather than treating the aggregate p95 as a warm-up-excluded percentile.

```bash
python3 -m venv .venv-gcp
.venv-gcp/bin/pip install -r experiments/requirements.txt
# Supply API_TOKEN securely via environment; never write it into scripts or reports.
.venv-gcp/bin/python experiments/run.py --environment gcp --context YOUR_GKE_CONTEXT \
  --gcp-project YOUR_PROJECT_ID --db-vm cmpe48a-postgres \
  --host https://YOUR_HOST --users 100 --spawn-rate 20 --seconds 180 --mode fixed --repeat 1
.venv-gcp/bin/python experiments/run.py --environment gcp --context YOUR_GKE_CONTEXT \
  --gcp-project YOUR_PROJECT_ID --db-vm cmpe48a-postgres \
  --host https://YOUR_HOST --users 100 --spawn-rate 20 --seconds 180 --mode hpa --repeat 1
.venv-gcp/bin/python experiments/analyze.py evidence/gcp
```

The runner rejects missing tokens and impossible ramp-up settings, records CLI parameters/platform/commit and resource samples, and preserves Locust nonzero exit status. The analyzer only reads real CSVs. `evidence/local` and `evidence/gcp` are intentionally separate. HPA may not improve a database-limited workload; interpret that outcome rather than assuming linear scaling. The local kind client/server share the laptop and are not an independent capacity experiment.

For cloud runs, the runner samples the database VM through IAP roughly every 30 seconds (`vmstat`, `free`, container CPU/memory). Read the second `vmstat` row for the one-second interval; the first row is a since-boot average. Sampling failures are retained in the resource log and must be resolved before claiming a complete resource comparison. IAP sampling can delay the nominal five-second client/pod sampling interval; use recorded timestamps.

## Cost and lifecycle

The Phase 1 proposal used 22 November-22 December (720 hours), $177.56 before contingency, $213.07 including 20%, before credits. That was a plan, not proof that resources ran for that period. If deployment starts in December, the final report must use actual creation/deletion times and Billing exports. The project ceiling is $300; no provisioned resource should be treated as free. Check other projects sharing the trial account.

Use project budget alerts and daily billing review; alerts do not stop resources. Set finite log and object retention. Keep the deployment only as long as needed for evaluation/demo and the confirmed submission requirements. Cleanup must cover the function, Scheduler, ingress/load balancer, cluster/node, NAT, VM/disks, images and buckets. Preserve the report, video and sanitized evidence locally first. Deletion protection is on; `force_destroy=false` protects bucket objects. See `scripts/gcp-cleanup.py` for a scoped teardown flow; it requires an explicit project confirmation and an exported-data acknowledgment.

```bash
# Preview only:
python3 scripts/gcp-cleanup.py --confirm-project YOUR_PROJECT_ID
# Destructive: only after exporting needed data and confirming evaluation is over:
python3 scripts/gcp-cleanup.py --confirm-project YOUR_PROJECT_ID --data-exported --execute
```

Cloud Functions can leave service-managed source buckets, build images and logs. Inspect these and Billing after teardown; do not delete a shared repository/bucket wholesale. The cleanup script has been syntax-checked but cannot be cloud-validated before deployment.

## Two-minute demo outline

- 0:00-0:15: name, repository, architecture and actual environment.
- 0:15-0:45: HTTPS readiness, create/list/complete one task.
- 0:45-1:10: show GKE pods/HPA and PostgreSQL VM/private address.
- 1:10-1:35: invoke the summary function and display the report object.
- 1:35-1:55: measured Locust graph and one concrete finding/limitation.
- 1:55-2:00: cost, cleanup date, repository.

Record the working GCP environment, not a simulated UI. Do not expose bearer tokens, browser credentials or raw sensitive logs. A local-only rehearsal must be labeled local and is not the final demo.
