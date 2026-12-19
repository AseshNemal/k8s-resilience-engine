# Resilience Engine v2 — plan

The pipeline: Workflow → Service → Pod → Node → Failure Domain. It must work for any application in any
language, never only Bookinfo. Unknown values stay unknown ("—"), never 0.

Legend: [x] built and verified · [~] built, not fully verified · [ ] not started

## 1. Connect (foundation)
- [x] Installs beside v1 (`scripts/manage.py install` / `update`)
- [x] Cluster picker from the kubeconfig; account with a 7-day token (Go host helper). Since 2026-12-18 the account has FULL ACCESS (`*/*/*` and every non-resource URL, developer-approved; name `resilience-v2-reader` kept so connected clusters upgrade in place). The backend still only reads; nothing in v2 writes yet.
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
- [x] Sub-workflows (2026-12-19, `engine/workflow_discovery/compose.py`): a declared workflow holds services and other workflows of the same application, each required or optional; a workflow fails when a required part fails, is reduced when any other part fails. Before Failure impact, Recommendations and the map, a nested workflow is expanded to services (required only when required at every level), which gives the same answers as judging level by level: a brute-force test over random nestings and every set of down services pins it, and route tests show nested and hand-flattened workflows give identical prediction scenarios and recommendation scores. Loops and nesting deeper than 4 are refused; a workflow inside another cannot be removed; a nesting that cannot be expanded (only by editing the file) is left out of the scans, never judged on part of it. A workflow marked part only (`part_only`; the default for one made with Make sub-workflow, a toggle in the builder) is a step of the workflows that contain it: the scans and the map judge it only through them, so one failure counts once in the blast radius (route test: same scenarios and blast radius as the parent alone). A part-only workflow that nothing contains is not counted, and its card says so. Decided by the developer, who holds every member's agreement (2026-12-19)
- [x] Builder (`ui/builder.js`, `builder.css`): replaces the declare form. Palette of the cluster's real Services and saved workflows (click or drag), canvas with wires, role pill switches required/optional, expandable sub-workflows, tick services and "Make sub-workflow" in place, "What if" judges the draft with the pointed service down, "Where it starts" sets the entry used by Test; Edit revises a declared workflow (`POST /api/workflows/{id}/update`)
- [x] Test a workflow (`workflows/testing.py`): up to 20 GETs to the entry through the API server's Service proxy, each with its own sampled `traceparent`; services are ticked only from those traces, read back by ID. Checked 2026-12-19 in a browser on the dev server against real Bookinfo (light and dark): 5 of 5 answered 200, no trace arrived, reported as not observed. Whether the API server proxy forwards `traceparent` to the pod is not verified, because Bookinfo sends no traces
- [ ] Compare declared with observed when both exist
- [x] Trace data step links to "Declare a workflow" and "How to switch on tracing" (SDK, zero-code, mesh)
- [~] Discover page (2026-12-19, tab between Connect and Workflows; the Workflows map page is unchanged): live discovery. "Start watching" opens an in-memory session (`workflows/live.py`); each 2 s poll reads traces since the last poll (30 s overlap for late spans), shows a request only once it has settled (4 s) and re-runs the three algorithms over the whole session. Three columns: requests arriving → Root-Span Grouping (dots fly into their group, share bars per service) → review as a flow diagram (share rings, click a service to switch required/optional, editable name). Save rebuilds from the session's traces and keeps the observed role and share beside a changed one (`evidence.reviewed`, `changedRoles`); a service the traces did not show cannot be added. Reject is stored per cluster and stays rejected on later scans (also hidden on the map) until restored from the tray. "Send test traffic" (`workflows/traffic.py`): up to 500 GETs, 0.2 s apart, stoppable, only to a Service and declared TCP port of a connected application, through the API server's Service proxy. Verified on a fake cluster and fake Jaeger in a browser (light and dark); never run against real traces or real Bookinfo, which still sends no traces
- [ ] Run the user's own test suite (Playwright, etc.) from the Discover page; today only plain GET traffic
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
  - 2026-12-16: CPU/RAM come from the Metrics API (metrics-server), read-only `get`/`list` on `metrics.k8s.io` nodes and pods. `get nodes/proxy` was added briefly and removed the same day (it reaches the whole kubelet API); a helper test now refuses any `/proxy` resource. metrics-server v0.9.1 was installed on docker-desktop with the user's approval; it could not verify Docker Desktop's self-signed kubelet certificates (no IP SANs), so on 2026-12-16 the user approved `--kubelet-insecure-tls` on that Deployment (docker-desktop only; it skips the certificate check between metrics-server and the kubelets, and adds no permission for the extension). `kubectl top nodes` and `/api/mapping/usage` now return figures; the reader account can list `pods.metrics.k8s.io` and still cannot reach `nodes/proxy`. Not yet checked in the Docker Desktop window after this rebuild.
  - Open: A successful Save from the map is untested on real traces (Bookinfo had none). Failure prediction comes next as another step.

## 4. Failure prediction — `engine/prediction`
- [x] Node-Failure Simulation, Service Survival, Workflow Survival, Blast Radius (`engine/prediction/`): Member 3's rules and names (a Service survives while one ready replica remains; a workflow survives while every required service survives; blast radius = failed ÷ assessed workflows), applied to SETS of failed workers. Multi-worker failure is a v2 extension of Member 3's single-node rule: tell Member 3
- [x] Scenarios: every set of 1, 2, … workers while the total stays within `PREDICTION_MAX_SCENARIOS` (5000); a size is checked fully or not at all; single failures always
- [x] Not blamed on a node: a Service with no ready replica today is `down-before`; a workflow whose required service is not ready today is not assessed and stays out of the blast radius. No workflow: blast radius unknown (`None`), never 0%
- [x] `GET /api/prediction` (`prediction/routes.py`, format 1): reads the cluster once, runs every scenario, returns the real run time; scenarios refer to workers, Services, pods and workflows by index. `tests/test_prediction.py` pins the rules, the unknown blast radius and the plan
- [x] Failure impact screen (`ui/impact.js`, `impact.css`, tab "Failure impact"): from `ui/prototype/failure-analysis.html`; replays the server's results step by step (scenario tabs, cards → rows → shapes by size, steps sidebar with reasons, findings table). 2026-12-16 checked in a browser on the dev server against live Bookinfo (3 workers, 7 scenarios, about 0.1 ms) with no workflow and with two declared test workflows in the dev store. Checked by the user inside Docker Desktop (2026-12-16). Not yet checked in dark mode or with more than 3 workers on a real cluster
- [ ] Predicted versus observed: stop a worker on a test cluster and compare (stage 6)

## 5. Recommendation — `engine/recommendation`
- [x] Decision 2026-12-17. Rescheduling removed. Score criticality-weighted survival at the moment of failure, first for one worker and then across all tested sets leaving a worker up. Enforce distinct workers or zones with DoNotSchedule. Feasibility is the only scheduling check. A cluster change must improve the leading Deployment change when paired with it.
- [x] Cluster reads (developer-approved 2026-12-17, read-only): HorizontalPodAutoscalers, PodDisruptionBudgets, ResourceQuotas, PersistentVolumeClaims (`helper/access.go`; users reconnect to get the new role). A read that is forbidden or not served stays unknown (`notRead`), never "none". LimitRange is not read: admission already writes its defaults into pod requests. Pods carry requests, QoS, tolerations, node selector and required affinity; nodes carry allocatable, taints and pressure conditions
- [x] `GET /api/recommendation?namespace=&off=` returns the placement and at-failure results (format 2).
- [x] Recommendations tab (`ui/recommend.js`, `recommend.css`, ids `rv-*`; shared view rules in `impact.css` now cover `#view-recommend`): replays the server run, then the compare view; patches are generated in the page as text. Checked in a browser on the dev server against live Bookinfo (2026-12-17): 7 Deployment changes, best details + productpage + ratings (75% → 100% at once), cluster changes none better than today, BestEffort warning for all four services. Not yet checked inside Docker Desktop or in dark mode
- [x] Both tabs show live scan progress. Recommendations also offers a seven-step replay of the completed scan.
- [x] Suggested change (2026-12-17, user asked to see "what we need to change" as a graph): `#rc-plan` on Recommendations shows the selected candidate's placement, Today vs After, one card per worker; ⚠ marks a single-point Service, "+ new" marks added pods, moved pods and added workers are marked. No failure in it. Checked on the dev server against live Bookinfo (no console errors); an added worker and dark mode not yet seen live
- [ ] Payload size: about 160 KB on Bookinfo, about 1 MB on Shop; a cluster with many workers needs paging or replay on demand
- [ ] Workflow criticality: saved workflows have no criticality field, so every workflow weighs 1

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
