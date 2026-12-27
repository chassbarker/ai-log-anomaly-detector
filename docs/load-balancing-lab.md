# Local load-balancing and failure-recovery lab

## Goal and scope

This lab extends the existing Dockerized AI Log Anomaly Detector without changing the application code or its Streamlit Community Cloud deployment. The experiment uses two replicas of the same runtime image behind an NGINX reverse proxy. All traffic is local: no AWS account, credentials, Terraform apply, public endpoint, or paid infrastructure is involved.

## Architecture

```mermaid
flowchart TD
  Browser["Browser / test client"] -->|"127.0.0.1:8080"| NGINX["NGINX:8080"]
  NGINX -->|"HTTP + WebSocket; routing cookie"| A["Streamlit app-a:8501"]
  NGINX -->|"HTTP + WebSocket; routing cookie"| B["Streamlit app-b:8501"]
  A --> SampleA["Synthetic sample logs"]
  B --> SampleB["Synthetic sample logs"]
```

The two Streamlit containers share a Docker bridge network. Only NGINX publishes a port, and it binds to loopback. The existing app image runs as a non-root user. NGINX runs as an unprivileged user with a read-only root filesystem and temporary writable storage. Capability drops and no-new-privileges reduce the local container attack surface.

The NGINX minor-version tag is intentional (not the mutable `latest` tag); a production release should pin reviewed image digests and manage patch updates. There is no public TLS endpoint in this loopback-only lab.

## Run it locally when you have access to your computer

Requires Docker Desktop (Linux containers), Compose v2, and Python 3.11+ installed. Choose port 8080 or set `LAB_PORT` to a free host port.

First create a random shared Streamlit cookie secret for the lab session. Never commit it or put a real credential in the repository.

PowerShell:

```powershell
$env:STREAMLIT_SERVER_COOKIE_SECRET = python -c "import secrets; print(secrets.token_hex(32))"
docker compose -f compose.load-balancing.yml build app-a
docker compose -f compose.load-balancing.yml up -d --no-build --wait --wait-timeout 180
```

Bash:

```bash
export STREAMLIT_SERVER_COOKIE_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
docker compose -f compose.load-balancing.yml build app-a
docker compose -f compose.load-balancing.yml up -d --no-build --wait --wait-timeout 180
```

If you are on your phone, use the **Local load-balancing lab** workflow results in GitHub Actions; GitHub's standard Linux runner performs the same build and verification. The runner's localhost is not a public preview or a persistent hosting service.

Open http://127.0.0.1:8080 on the computer running Docker. Select the synthetic sample and analyze logs. Inspect service health and NGINX routing:

```bash
docker compose -f compose.load-balancing.yml ps
docker compose -f compose.load-balancing.yml logs nginx
python scripts/verify_load_balancing.py
docker compose -f compose.load-balancing.yml down --remove-orphans
```

Use `python3` instead of `python` where appropriate. The verification script deliberately stops and restarts `app-a`; do not run it against production or a working app instance you rely on. The CI job always removes the lab after the test.

## Engineering decisions

| Decision | Reason |
| --- | --- |
| Two replicas of one Docker image | Reproducible runtime and separate backends; avoid modifying working app code. |
| Loopback-only NGINX port | Allows local testing without exposing app containers directly. |
| Cookie-based consistent hashing | Streamlit is stateful and uses WebSockets; keep each browser session on a backend while it is available. This is only routing, not authentication. |
| Shared random Streamlit cookie secret | Keep replica cookie-signing configuration consistent without committing a secret. |
| HTTP/1.1 upgrade forwarding | Streamlit requires WebSocket connectivity. |
| Docker health checks and passive NGINX retry | Wait for ready app containers initially, detect connection failures during requests, and retry eligible requests on another backend. |
| Docker DNS discovery | Re-resolve upstreams so a restored service can rejoin. |
| Evidence header and minimal routing logs | Identify the final upstream and troubleshoot failures without logging user input, cookies or request bodies. |

There is no active NGINX health-check subscription in this open-source configuration. Docker health status controls Compose startup; the proxy uses passive upstream failure handling. Do not confuse these mechanisms.

## Automated verification and acceptance criteria

The GitHub Actions workflow uses a standard Linux runner and a disposable secret. It runs the same test script shown above.

| Check | Pass criteria |
| --- | --- |
| Configuration | Compose validates; NGINX configuration passes its syntax test. |
| Readiness | Both Streamlit endpoints become healthy through the local lab. |
| Distribution | 48 independent sessions reach both real replicas (not necessarily a 50/50 split). |
| Affinity | Repeated requests from the same session remain on its chosen healthy replica. |
| WebSocket | HTTP upgrade succeeds through NGINX and uses the expected session backend. |
| Failure simulation | Stop app-a, verify its session can reach the survivor and new sessions use app-b. Record transient failures if any. |
| Recovery | Restart app-a and verify new sessions reach both replicas again. |
| Cleanup | Compose services and lab network are removed at the end of the job. |

### Verified results

The [feature-branch CI run](https://github.com/chassbarker/ai-log-anomaly-detector/actions/runs/52035667745) and [pull-request lab checks](https://github.com/chassbarker/ai-log-anomaly-detector/actions/runs/52035876372) completed successfully. The feature-branch logs recorded these results:

| Measurement | Observed result |
| --- | --- |
| Initial 48 independent sessions | 27 and 21 requests across the two replicas |
| Session affinity and dashboard HTML | Passed on both replicas |
| WebSocket handshake | Passed through NGINX to both replicas |
| Stopped replica | Survivor served the session with zero observed transient request failures in this test; new sessions reached the survivor |
| Restarted replica | 48 new sessions split 23 and 25 across both replicas |
| Cleanup | Passed |

These are measured local/CI integration-test results, not a throughput benchmark or a production availability guarantee. The test checks HTTP behavior and the WebSocket handshake; it does not prove that a complete interactive browser session, a running ML analysis, or an uploaded file survives a backend failure.

## Reliability limitations and next phase

A live WebSocket can disconnect when its backend stops, and in-memory session state can be lost. Cookie affinity is not a state-replication mechanism. NGINX itself is a single point of failure and both replicas are on one host. This is a local lab that demonstrates routing and backend failure recovery, not a production high-availability service or zero-downtime guarantee.

Before a public AWS deployment, evaluate workload and justify load balancing; use HTTPS, restricted security groups, a multi-AZ design, appropriately managed application state, secure image and deployment credentials, observability, rollback and explicit cost controls. Remove the lab-only upstream diagnostic header. The AWS implementation is a separate planned phase and is not provisioned by this lab.

## Troubleshooting evidence

Use the Actions output for the two routing counts, affinity checks, failure and recovery results, and NGINX upstream status. If a check fails, record the observed symptom, what was inspected, the actual change, and the retest result. Do not substitute anticipated outcomes for measured results.
