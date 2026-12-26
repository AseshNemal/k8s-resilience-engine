# Resilience Engine v2 — plan

The pipeline: Workflow → Service → Pod → Node → Failure Domain. It must work for any application in any
language, never only Bookinfo. Unknown values stay unknown ("—"), never 0.

Legend: [x] built and verified · [~] built, not fully verified · [ ] not started

## Status on 2026-12-26
All work is on v2, at the repository root. `v1/` is frozen and its extension stays installed for now.

- 99 engine tests and the Go helper tests pass. The installed extension's app and UI code match `main`.
- After a Docker restart, the 5-node Docker Desktop cluster recovered in about 90 seconds. The saved credential and the 7 `shopflow` workflows were kept.
- Mapping, prediction, recommendation and validation answered for `shopflow` through the installed extension's API, using read-only requests. Nothing was clicked in its window, and no trial, Apply or Reset was run.
- Metrics-server is not answering on this cluster, so CPU and memory usage are unknown.
- Next: repeat the real trial, then run before → change → after (section 6), and renew the token (section 1).

## 1. Connect (foundation)
- [x] Installs beside v1 (`scripts/manage.py install` / `update`)
- [x] Cluster picker from the kubeconfig; account with a 7-day token (Go host helper). Since 2026-12-18 the account has FULL ACCESS (`*/*/*` and every non-resource URL, developer-approved; name `resilience-v2-reader` kept so connected clusters upgrade in place). The backend writes only through the trace switch (`tracing/`) and Apply / Reset (`validation/`), on the user's request.
- [x] Checks: cluster, read access, applications, tracing service, trace data
- [x] Jaeger inside the extension; a pod reached OTLP on `host.docker.internal:4328`
- [x] Settings: status, reconnect, restart, forget, reset, reinstall steps
- [x] Write routes answer only inside Docker Desktop; dev server accepts only localhost hosts
- [x] Jaeger's query port is not published (DNS rebinding); OTLP 4327/4328 stay open, so traces are unchecked input
- [x] Connect, Reconnect, Forget and Reset clicked by the user inside Docker Desktop (2026-12-16)
- [ ] Renew the token before the 7 days end
- [ ] Mark kubeconfig entries whose cluster no longer exists

## 2. Workflow discovery — `engine/workflow_discovery` (slices A and B done)
- [~] Observed: Root-Span Grouping (`auto_discovery.py`) groups traces by entry service and operation, skipping a gateway; "Found in traces" on the Workflows page; Save rebuilds the workflow from traces on the server. First checked with synthetic traces; since 2026-12-19 also with real mesh traces from Bookinfo (see Plug-and-play test)
- [x] Frequency Classification (`dependency_classifier.py`): required candidate when in ≥ `WORKFLOW_REQUIRED_SHARE` (1.0) of requests; errors and errors that reached the user are counted but do not change the role; fewer than `WORKFLOW_MIN_REQUESTS` (5) requests cannot be saved
- [x] Call-Graph Extraction (`interaction_extractor.py`): caller → callee per workflow, saved in the evidence
- [x] Declared: Workflows page; name, application, services marked required / optional; checked against the live cluster; labelled "declared, not observed"
- [x] Stored in the data volume (`/data/workflows.json`), bound to the cluster's UID; a service gone from the cluster is flagged
- [x] Sub-workflows (2026-12-19, `engine/workflow_discovery/compose.py`): a declared workflow holds services and other workflows of the same application, each required or optional; a workflow fails when a required part fails, is reduced when any other part fails. Before Failure impact, Recommendations and the map, a nested workflow is expanded to services (required only when required at every level), which gives the same answers as judging level by level: a brute-force test over random nestings and every set of down services pins it, and route tests show nested and hand-flattened workflows give identical prediction scenarios and recommendation scores. Loops and nesting deeper than 4 are refused; a workflow inside another cannot be removed; a nesting that cannot be expanded (only by editing the file) is left out of the scans, never judged on part of it. A workflow marked part only (`part_only`; the default for one made with Make sub-workflow, a toggle in the builder) is a step of the workflows that contain it: the scans and the map judge it only through them, so one failure counts once in the blast radius (route test: same scenarios and blast radius as the parent alone). A part-only workflow that nothing contains is not counted, and its card says so. Decided by the developer, who holds every member's agreement (2026-12-19)
- [x] Builder (`ui/builder.js`, `builder.css`): replaces the declare form. Palette of the cluster's real Services and saved workflows (click or drag), canvas with wires, role pill switches required/optional, expandable sub-workflows, tick services and "Make sub-workflow" in place, "What if" judges the draft with the pointed service down, "Where it starts" sets the entry used by Test; Edit revises a declared workflow (`POST /api/workflows/{id}/update`)
- [x] Test a workflow (`workflows/testing.py`): up to 20 GETs to the entry through the API server's Service proxy, each with its own sampled `traceparent`; services are ticked only from those traces, read back by ID. Checked 2026-12-19 in a browser on the dev server against real Bookinfo (light and dark): 5 of 5 answered 200, no trace arrived, reported as not observed. Whether the API server proxy forwards `traceparent` to the pod is not verified, because Bookinfo sends no traces
- [ ] Compare declared with observed when both exist
- [x] Trace data step links to "Declare a workflow" and "How to switch on tracing" (SDK, zero-code, mesh)
- [~] Discover page (2026-12-19, tab between Connect and Workflows; the Workflows map page is unchanged): live discovery. "Start watching" opens an in-memory session (`workflows/live.py`); each 2 s poll reads traces since the last poll (30 s overlap for late spans), shows a request only once it has settled (4 s) and re-runs the three algorithms over the whole session. Three columns: requests arriving → Root-Span Grouping (dots fly into their group, share bars per service) → review as a flow diagram (share rings, click a service to switch required/optional, editable name). Save rebuilds from the session's traces and keeps the observed role and share beside a changed one (`evidence.reviewed`, `changedRoles`); a service the traces did not show cannot be added. Reject is stored per cluster and stays rejected on later scans (also hidden on the map) until restored from the tray. "Send test traffic" (`workflows/traffic.py`): up to 500 GETs, 0.2 s apart, stoppable, only to a Service and declared TCP port of a connected application, through the API server's Service proxy. Verified on a fake cluster and fake Jaeger in a browser (light and dark); since then the plug-and-play test (below) has run discovery on real Bookinfo traces
- [x] On-Demand Mesh Tracing (2026-12-19, `tracing/`, routes `/api/tracing`, `/on`, `/off`, `/remove`): the engine turns tracing on for one application with one consent per cluster (stored in `/data/tracing.json`). On adds the four Gateway API route kinds and Linkerd's kinds that are missing (never touching kinds the cluster had), applies Linkerd edge-26.12.4 (images from ghcr.io, heartbeat off) with certificates made fresh per turn (`tracing/certs.py`, ECDSA P-256: Linkerd accepts only that) and a meshed OpenTelemetry Collector that forwards to the extension's Jaeger (`TRACING_OTLP_ENDPOINT`, default `host.docker.internal:4327`), waits for them, then marks the namespace and restarts its Deployments. Off unmeshes, deletes the webhooks and scales everything to zero; Remove also deletes what it added. Off also happens after `TRACING_IDLE_SECONDS` (1800) with no watching, sending or exploring (the one background loop). A cluster running Istio or someone else's Linkerd is refused unchanged. Manifests are rendered by `scripts/render_tracing_manifests.py` with every key removed. Verified on the real Docker Desktop cluster with stock Bookinfo: on in 85–90 s, off in 50 s, ~200 MB while on. eBPF (Beyla) was tried first and failed on this kernel (no context propagation, one span)
- [x] Mesh Span Attribution (`integrations/traces/attribution.py`): Linkerd reports every span as `linkerd-proxy`; a span is renamed `<Service>.<namespace>` when its pod (UID, else a unique name) is selected by exactly one Service, otherwise left unlinked. Applied to every trace read (Connect, map, workflows, live, test)
- [x] Explore (`workflows/explore.py`, `/api/workflows/explore`): probes `/` on every Service port, takes as entries the Services that answer HTML and that no probe trace shows being called, follows same-Service links (proxy prefix removed, sign-out/delete/static skipped, ≤ 20 pages), then visits each page `rounds` times. Probe and crawl trace IDs are left out of discovery. Test traffic now carries a `traceparent` per request. Live discovery settles traces 8 s (proxies export in batches)
- [x] Plug-and-play test (`k8s-bookinfo/plug-and-play/run_test.py`): drives only the installed engine's API on stock Bookinfo; 10/10 stages passed on 2026-12-19 in 134 s (discovered GET /productpage with productpage→details, productpage→reviews, reviews→ratings). Discover UI (consent panel, steps, "Tracing on", Explore) checked in a browser against recorded answers; not yet clicked inside the Docker Desktop window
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
  - 2026-12-16: CPU/RAM come from the Metrics API (metrics-server), read-only `get`/`list` on `metrics.k8s.io` nodes and pods. `get nodes/proxy` was added briefly and removed the same day (it reaches the whole kubelet API); a helper test now refuses any `/proxy` resource. metrics-server v0.9.1 was installed on docker-desktop with the user's approval; it could not verify Docker Desktop's self-signed kubelet certificates (no IP SANs), so on 2026-12-16 the user approved `--kubelet-insecure-tls` on that Deployment (docker-desktop only; it skips the certificate check between metrics-server and the kubelets, and adds no permission for the extension). `kubectl top nodes` and `/api/mapping/usage` returned figures that day (on 2026-12-26 the Metrics API was unavailable); the reader account can list `pods.metrics.k8s.io` and still cannot reach `nodes/proxy`. Not yet checked in the Docker Desktop window after this rebuild.
  - Open: A successful Save from the map is untested on real traces (Bookinfo had none). Failure prediction comes next as another step.

## 4. Failure prediction — `engine/prediction`
- [x] Node-Failure Simulation, Service Survival, Workflow Survival, Blast Radius (`engine/prediction/`): Member 3's rules and names (a Service survives while one ready replica remains; a workflow survives while every required service survives; blast radius = failed ÷ assessed workflows), applied to SETS of failed workers. Multi-worker failure is a v2 extension of Member 3's single-node rule: tell Member 3
- [x] Scenarios: every set of 1, 2, … workers while the total stays within `PREDICTION_MAX_SCENARIOS` (5000); a size is checked fully or not at all; single failures always
- [x] Not blamed on a node: a Service with no ready replica today is `down-before`; a workflow whose required service is not ready today is not assessed and stays out of the blast radius. No workflow: blast radius unknown (`None`), never 0%
- [x] `GET /api/prediction` (`prediction/routes.py`, format 1): reads the cluster once, runs every scenario, returns the real run time; scenarios refer to workers, Services, pods and workflows by index. `tests/test_prediction.py` pins the rules, the unknown blast radius and the plan
- [x] Failure impact screen (`ui/impact.js`, `impact.css`, tab "Failure impact"): from `ui/prototype/failure-analysis.html`; replays the server's results step by step (scenario tabs, cards → rows → shapes by size, steps sidebar with reasons, findings table). 2026-12-16 checked in a browser on the dev server against live Bookinfo (3 workers, 7 scenarios, about 0.1 ms) with no workflow and with two declared test workflows in the dev store. Checked by the user inside Docker Desktop (2026-12-16). Not yet checked in dark mode or with more than 3 workers on a real cluster
- [~] Predicted versus observed: built in stage 6, one real run so far (see there)

## 5. Recommendation — `engine/recommendation`
- [x] Decision 2026-12-17. Rescheduling removed. Score criticality-weighted survival at the moment of failure, first for one worker and then across all tested sets leaving a worker up. Enforce distinct workers or zones with DoNotSchedule. Feasibility is the only scheduling check. A cluster change must improve the leading Deployment change when paired with it.
- [x] Cluster reads (developer-approved 2026-12-17, read-only): HorizontalPodAutoscalers, PodDisruptionBudgets, ResourceQuotas, PersistentVolumeClaims (`helper/access.go`; users reconnect to get the new role). A read that is forbidden or not served stays unknown (`notRead`), never "none". LimitRange is not read: admission already writes its defaults into pod requests. Pods carry requests, QoS, tolerations, node selector and required affinity; nodes carry allocatable, taints and pressure conditions
- [x] `GET /api/recommendation?namespace=&off=` returns the placement and at-failure results (format 2).
- [x] Recommendations tab (`ui/recommend.js`, `recommend.css`, ids `rv-*`; shared view rules in `impact.css` now cover `#view-recommend`): replays the server run, then the compare view; patches are generated in the page as text. Checked in a browser on the dev server against live Bookinfo (2026-12-17): 7 Deployment changes, best details + productpage + ratings (75% → 100% at once), cluster changes none better than today, BestEffort warning for all four services. Not yet checked inside Docker Desktop or in dark mode
- [x] Both tabs show live scan progress. Recommendations also offers a seven-step replay of the completed scan.
- [x] Suggested change (2026-12-17, user asked to see "what we need to change" as a graph): `#rc-plan` on Recommendations shows the selected candidate's placement, Today vs After, one card per worker; ⚠ marks a single-point Service, "+ new" marks added pods, moved pods and added workers are marked. No failure in it. Checked on the dev server against live Bookinfo (no console errors); an added worker and dark mode not yet seen live
- [ ] Payload size: about 160 KB on Bookinfo, about 1 MB on Shop; a cluster with many workers needs paging or replay on demand
- [ ] Workflow criticality: saved workflows have no criticality field, so every workflow weighs 1

## 6. Apply and validate — `engine/validation`, `validation/`, Validate tab
Built 2026-12-23 and checked on a simulated cluster (`tests/sim_cluster.py`). **One real trial has stopped workers (2026-12-24, see Real runs below). Apply and Reset have not been run on a real cluster.**
- [x] Decided: v2 applies the change itself, on the user's confirmation every time
- [~] Predicted versus Observed (`observation.py`): the user chooses any number of workers; the prediction for exactly that set is stored first; the backend samples once a second on its own thread and compares per Service. Counts only once every pod of every chosen worker was seen not ready; unreadable samples are unknown; a failed worker nobody chose makes it not comparable. Workflow outcomes are derived from the observed Services by the Workflow Survival rule, never measured
- [~] Stopping workers (`integrations/docker/`, user decision 2026-12-23): on the user's click the engine kills the chosen kind worker containers and starts them again: as soon as the effect is recorded, after 5, 10, 20 or a custom number of minutes, or when the user says so. The Docker socket is held only by the `worker-agent` service (no network; list, measure, stop and start of kind worker containers). A container counts as a worker only if its machine id equals the one the cluster reports. A stop is saved before it is sent and never repeated; a restart of the backend, a failure or a closed page still ends with the workers started
- [~] Charts (`ui/validate-charts.js`): Services down / reduced / up over time against the prediction, before and after the change together, and CPU and memory per worker, measured by Docker because this cluster has no metrics-server. Long trials thin their samples; many workers and Services show the ones that matter first
- [~] Apply and Reset (`changes.py`, `experiments.py`): writes only a Deployment's replicas and topology spread, and an autoscaler's minimum. The server builds the writes; the page sends an id and the digest of what was reviewed. Prior values are on disk before the first write, every write is dry-run first and carries the resourceVersion read, and Reset refuses to overwrite someone else's edit. The rollout is watched, then the prediction is recalculated from the placement the pods got
- [~] Full experiment: before → change → after on the same worker, with the before/after result and Copy evidence (JSON). One run each is not proof: repeat it
- [~] After a backend restart a watch or rollout resumes (the gap is unknown); an interrupted write waits for Reset. Tracing cannot be switched while an experiment runs
- [x] Screen (`ui/validate.js`, `validate.css`): axe found no violations in the idle and result states, light, dark and 390 px, with 3 workers and with 20 workers and 64 Services. `nexa review` could not run (its `@axe-core/playwright` package is missing)
- [~] Real runs: ONE so far (2026-12-24, Docker Desktop cluster, shopflow, no change applied). The engine stopped `desktop-worker` and `desktop-worker2` and started them again itself. Predicted and observed agreed for 28 of 28 Services: 11 down (71 to 75 s), 5 reduced, 12 available. The 7 workflows predicted to fail also failed when derived from the observed Services; no workflow request was sent. Every worker and pod came back. Started through the installed extension's API, not by a click in its window. Still to do: repeat runs, and before → change → after
- [ ] Observe the workflow itself with real requests during a failure, not only Service readiness
- [ ] The PodDisruptionBudget shown in the Recommendations patch is not applied

Look at it without a cluster: `python -m tests.preview_validate` → http://localhost:8110

## 7. Finish and release
- [ ] `nexa review` and `nexa break` on every screen
- [ ] Dockerfile hardening: pin base digest, remove pip, cache mount
- [ ] Test the helper on Windows and Linux
- [ ] End-to-end on a second cluster (not docker-desktop)
- [x] README, AGENTS.md, CLAUDE.md and `docs/ARCHITECTURE.md` for the engine
- [x] Merged to `main` (PR #63)
- [x] Decided 2026-12-24: v2 is the main project at the repository root; v1 lives on in `v1/`

## 8. What v1 has that the engine does not
Compared 2026-12-24 from the routes, pages and engine modules of both. v1 stays usable in `v1/`, so nothing is lost.

Worth bringing over (each needs its own decision):
- [ ] Experimental Assessment (Member 1): stop one service at a time and send real requests, to *confirm* a dependency instead of leaving it a candidate
- [ ] Placement Drift Analysis (Member 2): declared manifests compared with the live placement
- [ ] Validation metrics over many runs (Member 3): agreement between predicted and observed failures, exported for the paper
- [ ] Probe a workflow with real requests during a failure (Member 4); same item as in stage 6
- [ ] A readable report of one experiment; today only Copy evidence (JSON)
- [ ] Token renewal in the background (v1's host helper does this); same item as in stage 1

Left out on purpose: approval tiers and named approvals (the user confirms every change), the synthetic portfolio,
scripted chaos dry runs, the standalone Jinja2 dashboard, PostgreSQL.
