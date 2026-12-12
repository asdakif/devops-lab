# Evidence · 12 December 2026

## Deployed system

- [GCP inventory](gcp/infrastructure.json) records the cluster, database VM, deployed image digest, function and scheduler.
- [HTTPS check](gcp/demo.json) covers readiness, missing authorization, creation, completion and deletion.
- [Recovery check](gcp/recovery.json) covers the GKE rollout, VM reboot and isolated restore from Cloud Storage. This run used an authenticated Kubernetes connection.
- [Summary check](gcp/summary.json) compares the private report from a manual Scheduler invocation with PostgreSQL.
- [Locust results](gcp/results.json) and [charts](gcp/cloud-results.png) include fixed and HPA modes. Each UTC directory contains request aggregates, history, parameters and filtered samples. Raw infrastructure and SSH output stay local.
- [Reproduction guide](../docs/gcp-project.md) and [final report](../docs/cmpe48a-final-report.pdf).

The [load balancer error extract](gcp/load-balancer-errors.json) records the method, HTTP status, time and backend reason for the three observed 502 responses in the baseline trials. The errors are included in the Locust aggregates.

The first four trials, recovery and summary checks used the original image. The updated deployment sets the backend idle timeout to 620 seconds. Both digests are in the inventory. Compare [initial](gcp/demo-initial.json) and [updated](gcp/demo.json) HTTPS traces. The follow-up used the same 300-user HPA workload. The samples identify the timeout. The image tag includes the Dockerfile bytes, so even a trailing newline can affect the version shown by readiness.

## Local baseline · 11 December 2026

- Node.js 24 API: five tests passed; reporting function: five tests passed.
- Dependency audit: zero reported vulnerabilities for both production dependency trees at the time of the audit. The function scopes a `uuid@11.1.1` override under `cloudevents` to address GHSA-w5hq-g745-h8pq; event construction and framework import were also checked.
- Terraform Google provider 7.46.2: formatting and validation passed. This is not a cloud apply or IAM validation.
- Docker/kind cluster: API readiness, bearer authentication, CRUD and metrics smoke passed.
- API and PostgreSQL pod restarts preserved a test task. A real `pg_dump` was restored to an isolated, network-disabled PostgreSQL container; row count and test task matched. See `local/recovery.json`.
- Summary logic queried the real local API and matched the database count. See `local/function-integration.json`. The cloud check above covers Storage and Scheduler.
- Four real 60-second fixed-replica Locust runs (10 and 100 users, two repeats), CSVs, platform/parameter metadata and sampled laptop/pod resources. See `local/summary.json`, `comparison.png`, and per-run charts.

### Interpreting the local runs

The laptop runs both load generation and Kubernetes. `kubectl port-forward` targets one pod, so these measurements cannot prove GKE throughput, load balancing or HPA scaling. Laptop CPU peaks reached 100% in one run; repeated p95 values varied substantially. These runs cannot identify a cloud bottleneck. Whole-run CSV aggregates include ramp-up and may omit the final teardown requests. No failure rows were removed.

The first recovery check queried immediately after database pod readiness and hit transient HTTP 500/ECONNREFUSED while the Service endpoint recovered. The verifier now waits for application readiness before checking retained data. The corrected recovery/restore check passed. A single database remains an availability limitation, and requests during an outage can fail.

All four local performance runs record an earlier Git HEAD plus `git_dirty=true` because they were executed before committing the extension. The application's runtime source was unchanged across these four runs. Raw metadata is preserved rather than rewritten to claim a later commit was tested.
