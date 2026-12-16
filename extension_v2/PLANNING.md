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
- [x] Connect, Reconnect, Forget and Reset clicked by the user inside Docker Desktop (2026-12-16)
- [ ] Renew the token before the 7 days end
- [ ] Mark kubeconfig entries whose cluster no longer exists

## 2. Workflow discovery — `engine/workflow_discovery` (slices A and B done)
- [~] Observed: Root-Span Grouping (`auto_discovery.py`) groups traces by entry service and operation, skipping a gateway; "Found in traces" on the Workflows page; Save rebuilds the workflow from traces on the server. Checked in a browser against the real cluster with synthetic traces only: Bookinfo sends no traces yet
- [x] Frequency Classification (`dependency_classifier.py`): required candidate when in ≥ `WORKFLOW_REQUIRED_SHARE` (1.0) of requests; errors and errors that reached the user are counted but do not change the role; fewer than `WORKFLOW_MIN_REQUESTS` (5) requests cannot be saved
- [x] Call-Graph Extraction (`interaction_extractor.py`): caller → callee per workflow, saved in the evidence
- [x] Declared: Workflows page; name, application, services marked required / optional; checked against the live cluster; labelled "declared, not observed"
- [x] Stored in the data volume (`/data/workflows.json`), bound to the cluster's UID; a service gone from the cluster is flagged
- [ ] Compare declared with observed when both exist
- [x] Trace data step links to "Declare a workflow" and "How to switch on tracing" (SDK, zero-code, mesh)
- [ ] Setting to use the user's own Jaeger address

## 3. Topology — `engine/topology`
- [x] Selector-Based Service Resolution (`engine/topology/discovery.py`, `GET /api/topology`); resolved the real Bookinfo cluster completely
- [~] Ready replicas per node done; zone read from the node label (none on docker-desktop)
- [x] Replica Concentration Analysis (`placement_metrics.py`): spread, single, concentrated, none
- [ ] Report what cannot be resolved instead of guessing
- [~] One-screen map (workflow → service → node and pod): prototypes in `ui/prototype/`. The user preferred Layers over Cascade and Matrix; `combined.html` put every workflow and the deployment map on one screen with a scan panel. Current lead: `placement.html` + `placement.js`, served read-only by `placement_preview.py` on port 8101, with real pod CPU/RAM from the kubelet.
  - 2026-12-16 fixes: frequency roles shown as "(candidate)"; single-node services labelled "single point" with the reason on hover; node CPU/RAM tagged "Node total" (includes system pods); map fits at 900px.
  - 2026-12-16 scale: the busiest workflow opens selected when there are several; replicas of one workload on one node share a row ("auth ×3 · 2 ready", owner from the topology, never from pod names); above 8 services, services no workflow uses hide behind "Show all" / "Workflows only". Checked on an in-browser mock (6 workflows, 16 services, 6 workers, 29 pods) and on live Bookinfo with a replayed trace answer (no change there, as expected).
  - 2026-12-16 algorithm-driven: `GET /api/mapping` (`mapping/routes.py`, pure `mapping/steps.py`, format 1) returns one step per algorithm in run order: Saved workflows (record), Root-Span Grouping, Frequency Classification, Call-Graph Extraction, Selector-Based Service Resolution, Replica Concentration Analysis. Each step holds only its algorithm's output as items, links and labels; the page (`placement.js`) applies them in order by id and calculates nothing about the cluster. Activity lists the algorithms with real input → output and their decisions; CPU/RAM is a separate measurement row. Traces and deployment are read apart, so the deployment map shows without traces (blocked/failed steps say why). `tests/test_mapping.py` pins step order and shape. Verified on live Bookinfo (port 8102 preview) and the sample page.
  - 2026-12-16: built into the real Workflows screen (`ui/map.js`, styles in `app.css` on the theme tokens, light and dark). The "Found in traces" list is gone; an observed workflow is saved from the map's details panel (`POST /api/workflows/observed`), then the map rescans. Saved and declared workflows and the declare form stay below the map. CPU/RAM comes from `GET /api/mapping/usage` (kubelet summary per node, a measurement after the algorithms; a refused node answers its own error, never zero). Rebuilt and updated in Docker Desktop and checked in the real window.
  - 2026-12-16: CPU/RAM come from the Metrics API (metrics-server), read-only `get`/`list` on `metrics.k8s.io` nodes and pods. `get nodes/proxy` was added briefly and removed the same day (it reaches the whole kubelet API); a helper test now refuses any `/proxy` resource. metrics-server v0.9.1 was installed on docker-desktop with the user's approval; it cannot verify Docker Desktop's self-signed kubelet certificates (no IP SANs), so it measures nothing until that is decided.
  - Open: A successful Save from the map is untested on real traces (Bookinfo had none). Failure prediction comes next as another step.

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
