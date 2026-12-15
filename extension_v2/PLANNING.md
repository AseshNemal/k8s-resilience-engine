# Resilience Engine v2 — plan

The pipeline: Workflow → Service → Pod → Node → Failure Domain. It must work for any application in any
language, never only Bookinfo. Unknown values stay unknown ("—"), never 0.

Legend: [x] built and verified · [~] built, not fully verified · [ ] not started

## 1. Connect (foundation)
- [x] Installs beside v1 (`scripts/manage.py install` / `update`)
- [x] Cluster picker from the kubeconfig; read-only account with a 7-day token (Go host helper)
- [x] Checks: cluster, read access, applications, tracing service, trace data
- [x] Jaeger inside the extension; a pod reached OTLP on `host.docker.internal:4328`
- [x] Settings: status, reconnect, restart, forget, reset, reinstall steps
- [x] Write routes answer only inside Docker Desktop; dev server accepts only localhost hosts
- [x] Jaeger's query port is not published (DNS rebinding); OTLP 4327/4328 stay open, so traces are unchecked input
- [~] Connect, Reconnect, Forget and Reset not yet clicked by the user inside Docker Desktop
- [ ] Renew the token before the 7 days end
- [ ] Mark kubeconfig entries whose cluster no longer exists

## 2. Workflow discovery — `engine/workflow_discovery` (slice A done; slice B next)
- [ ] Observed: workflows from traces (entry service → the calls it makes), labelled with their source
- [ ] Required / optional from call frequency and error propagation
- [x] Declared: Workflows page; name, application, services marked required / optional; checked against the live cluster; labelled "declared, not observed"
- [x] Stored in the data volume (`/data/workflows.json`), bound to the cluster's UID; a service gone from the cluster is flagged
- [ ] Compare declared with observed when both exist
- [x] Trace data step links to "Declare a workflow" and "How to switch on tracing" (SDK, zero-code, mesh)
- [ ] Setting to use the user's own Jaeger address

## 3. Topology — `engine/topology`
- [ ] Service → Pod (selectors) → ReplicaSet → Deployment (owner references) → Node
- [ ] Ready replicas per node; failure domain from node labels, unknown when absent
- [ ] Flag replica concentration and single-replica services
- [ ] Report what cannot be resolved instead of guessing
- [ ] Placement map: services as rows, nodes as columns

## 4. Failure prediction — `engine/prediction`
- [ ] Per worker node: services down / degraded / surviving
- [ ] Per workflow: survives each node's failure or not
- [ ] Blast radius per node
- [ ] Risk screen, worst node first

## 5. Recommendation — `engine/recommendation`
- [ ] Candidates: spread replicas, add a replica, topology spread, anti-affinity
- [ ] Feasibility: node count, taints, capacity
- [ ] What-if on a copy of the topology, scored by stage 4
- [ ] Ranking: biggest improvement for the smallest change
- [ ] Reviewable YAML patch

## 6. Apply and validate (writes; user approval every time)
- [ ] Decide: apply from v2 (needs a write account) or hand over YAML only
- [ ] If applying: approve → apply → watch rollout → recalculate → Reset
- [ ] Optional: watch a node failure the user triggers, predicted vs observed

## 7. Finish and release
- [ ] `nexa review` and `nexa break` on every screen
- [ ] Dockerfile hardening: pin base digest, remove pip, cache mount
- [ ] Test the helper on Windows and Linux
- [ ] End-to-end on a second cluster (not docker-desktop)
- [ ] README for v2; AGENTS.md and CLAUDE.md entries
- [ ] Push and open a PR (user approval)
- [ ] Decide whether v2 replaces v1
