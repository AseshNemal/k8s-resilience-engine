# AGENTS.md

## Purpose

This repository is a four-member research prototype for dependency-aware workflow-level failure-impact assessment and validated Kubernetes resilience recommendations.

## Required Reading

Read `docs/PROJECT_CONTEXT.md` before editing, and `docs/CHANGES.md` for what changed recently and in whose area.

## Final Component Folders

```text
app/engine/
├── workflow_dependency_modeling/
├── deployment_topology_modeling/
├── failure_impact_prediction/
└── recommendation_evaluation_validation/
```

Do not rename these folders without explicit approval.

## Architecture Rules

- FastAPI is the backend and application server.
- Jinja2, HTML, CSS, and vanilla JavaScript form the frontend.
- There is no separate React frontend.
- API routes validate input, call `service.py`, and return shared schemas.
- Research logic stays inside the owning component folder.
- Shared Pydantic schemas are integration contracts.
- Other components should use the owning component's public `service.py` interface.
- Member 4 must call Member 3 for failure-impact recalculation rather than duplicate that algorithm.
- Never auto-apply Kubernetes YAML. Apply and Reset are explicit, named-person steps (`application/`); a status request reads the cluster and advances the stored rollout and post-change analysis but never patches (`docs/MEMBER4_APPLY_ROLLOUT_ANALYSIS.md`). That analysis is a model recalculation over observed placement, not an experiment.
- An applied change belongs to the cluster it was applied to. `ApplicationService.status()` and `ApplyTestService.read()` return `clusterMatch` (`same` | `other` | `unknown`); a change on another cluster blocks nothing and offers no Reset here (each cluster is independent), and an unreadable cluster UID is `unknown` with a retryable `CLUSTER_IDENTITY_UNKNOWN`, never `CLUSTER_CHANGED`. While an Apply-and-test run is busy its panel reads the read-only `GET /api/recommendations/apply-tests/{run_id}/live` (replicas, each pod's node, state and version, node status and usage, recent steps); it never writes.
- Developer approval is required before cluster changes.
- "Watch a real failure" (`observation/`) is read-only: the developer causes the failure, this app stops nothing, and workflow outcomes are never reported as observed.

## Engineering Standards

These apply to every file in the repository, including `extension_v2/`. Write code as for a maintained
open-source project: a new contributor should understand any component from its own folder.

### Simplicity

- Write the least code that solves the problem correctly. No speculative options, layers, abstractions or
  configuration for needs that do not exist yet.
- One algorithm per module, as a pure function where possible: inputs in, result out, no I/O. Reading the
  cluster, traces or a database belongs in `integrations/` or a repository module, never inside an algorithm.
- Keep component boundaries strict: a component calls another only through its public `service.py`.
- Prefer the standard library and existing dependencies. A new dependency needs a clear reason.
- Delete dead code, unused parameters and commented-out code instead of keeping them "just in case".

### Comments and docstrings

- Explain *why*, not *what*: a constraint, a non-obvious decision, a known limitation or a reference.
  Code that needs a comment to say what it does should be renamed or simplified first.
- Every public module, class and function has a short docstring: one summary line, then inputs, output
  and errors only where they are not obvious from the signature and types.
- An algorithm module starts with a docstring that names the algorithm (as in the table below), states
  its input, output and main limitation, and cites the source if it follows one.
- Keep comments short and technically exact. No conversational or tutorial tone, no restating the code,
  no change history ("now", "previously", "fixed"), no emphasis or decoration. History belongs in git.
- Update or delete a comment in the same change that makes it wrong.

### Naming and terminology

- Use one name per concept everywhere: code identifiers, API fields, UI text, documentation and the
  research paper. Do not introduce synonyms (for example "critical" for *mandatory*, or "outage" for
  *node failure*).
- Algorithm names are fixed. Module and function names follow them:

  | Algorithm | Component | Module |
  | --- | --- | --- |
  | Root-Span Grouping | Workflow Dependency Modeling | `auto_discovery.py` |
  | Call-Graph Extraction | Workflow Dependency Modeling | `interaction_extractor.py` |
  | Frequency Classification | Workflow Dependency Modeling | `dependency_classifier.py` |
  | Experimental Assessment | Workflow Dependency Modeling | `dependency_assessor.py` |
  | Manual Construction | Workflow Dependency Modeling | `management.py` |
  | Selector-Based Service Resolution | Deployment Topology Modeling | `discovery.py` |
  | Replica Concentration Analysis | Deployment Topology Modeling | `placement_metrics.py` |
  | Placement Drift Analysis | Deployment Topology Modeling | `drift_analysis/` |
  | Node-Failure Simulation | Failure Impact Prediction | `node_failure_simulator.py` |
  | Service Survival | Failure Impact Prediction | `service_survival.py` |
  | Workflow Survival | Failure Impact Prediction | `workflow_survival.py` |
  | Blast Radius | Failure Impact Prediction | `blast_radius.py` |
  | Candidate Generation | Recommendation Evaluation & Validation | `candidate_generation/` |
  | Feasibility Analysis | Recommendation Evaluation & Validation | `feasibility_analyzer.py` |
  | What-If Simulation | Recommendation Evaluation & Validation | `simulator.py` |
  | Candidate Ranking | Recommendation Evaluation & Validation | `ranking.py` |

  Adding, renaming or redefining an algorithm or a metric needs team agreement and updates this table,
  `docs/PROJECT_CONTEXT.md` and the paper together.
- Labels keep their evidence level: a frequency result is a *candidate*, only Experimental Assessment
  *confirms* a dependency, and a model recalculation is never called *validation* or *observed*.
- Python follows PEP 8 names; files and folders are `snake_case`; constants are `UPPER_SNAKE_CASE`.

### Tests

- Test what carries risk: safety rules (writes, credentials, cluster identity), algorithm correctness and the
  contracts between components. One focused test per behaviour, with shared fakes.
- Do not add tests for trivial code (dataclasses, getters, pass-through calls) or repeat coverage that exists.

### Documentation

- `README.md` says what the project is and how to run it. `docs/PROJECT_CONTEXT.md` holds the research
  context and contracts. Each component may have one short `README.md` covering its algorithms, inputs,
  outputs and limitations.
- Documentation states what exists and what has been verified, and how. Never present planned,
  simulated or test-double results as real experimental evidence.
- Write in plain, precise technical English: short sentences, no marketing language.
- Keep `AGENTS.md` and `CLAUDE.md` consistent when either changes.

### Commits

- One logical change per commit, with an imperative subject line of at most 72 characters and a body that
  explains why when it is not obvious.

## Validation

Run:

```bash
python -m pytest -v
python -m pytest -n auto                          # the same suite on every CPU core (pytest-xdist): ~30 s instead of ~5 min
node --test extension/ui-src/*.test.mjs tests/frontend/*.test.mjs
(cd extension/helper && go test ./... -count=1)
```

Docker Desktop extension: `./scripts/extension-manage.sh install|update|uninstall|status|check|clean`
(add `--dry-run` to preview; it never touches the cluster or its access objects). The logic is
`scripts/extension_manage.py`; `extension-manage.sh` (macOS/Linux) and `extension-manage.cmd` (Windows)
only launch it. The Kubernetes access is plain HTTP on both sides: `app/integrations/kubernetes/rest.py`
(httpx; no `kubernetes` package) and `extension/helper/internal/kube` (net/http; no client-go). TLS is always
verified; `insecure-skip-tls-verify`, `proxy-url`, basic auth and credential plugins are refused, never run.

Run the application:

```bash
uvicorn app.main:app --reload
```

Expected routes:

```text
/
 /docs
 /api/health
 /api/deployments/live
 /api/deployments/discovery
 /api/failure-impacts/runtime
 /api/recommendations/live
```

## Current Status

The shared FastAPI/Jinja2 foundation, Pydantic schemas, sample JSON pipeline, service-backed
endpoints, tests, and Member 4's topology-spread candidate generation (with feasibility
checking and concentration metrics) have been created. Members 2 and 3 now have real algorithms (merged
from `main`): Member 2's manifest parsing, selector-based Service resolution, drift analysis and graph
builder, and Member 3's node-failure prediction and validation experiments. Member 1's service is still
mostly a fixture loader.

Latest test result (2026-10-21, `integration/team-sync`): 1303 passed, 2 skipped, 0 failed (`python -m pytest`);
151 Node tests and every Go package pass. Floating-point assertions use `pytest.approx`.

The extension's role is full access to the connected research cluster (developer-approved 2026-10-23, so Apply and Reset can write); writes go only through
`application.ApplicationService`. Member 2's reads use nodes, pods, services, deployments and
replicasets. Member 2's per-namespace pipeline reads them through `KubernetesApiSource.list_objects` (no Kubernetes client
package); `discovery.py` uses the same selector resolver, so Bookinfo-style naming resolves completely. Declared intent comes from a named manifest path, `RESILIENCE_MANIFEST_PATH`, the
repository's manifests, or else the cluster's own Deployments (`service.py`, `_declared_target`): the manifest
last applied with kubectl (`kubectl.kubernetes.io/last-applied-configuration`), else the live spec.

The fault-injection validation loop (`app/engine/recommendation_evaluation_validation/validation_loop/`, routes
`/api/recommendations/validation-loop/*`, the "Prove it on a test cluster" step of the Recommendations page) exists on
`feat/fault-injection-validation`: one nameless run approval (a digest of the reviewed plan), Smoke / Quick / Full modes, a durable kill budget,
a background run whose state is in the database, recovery after a restart that only restores and reverts (never resumes or repeats a kill),
and Docker reached only through the `docker-proxy` service (`app/integrations/docker/`). Docker Desktop is blocked unless a run carries an
explicit acknowledgement plus a `ResearchClusterAuthorization` for its exact UID; runs need `RESILIENCE_ALLOW_CLUSTER_WRITES=1`. It has only run
against in-memory doubles: no real node has been stopped by it, and the product does not create the disposable kind cluster.

The Recommendations page shows its five steps one at a time (`data-step` / `data-step-panel`, `data-go` buttons), with a Simple view that is the short answer and a
Research view that adds a tabbed workbench. The stepper (`computeSteps`) never shows the approval as done or as the step to do until the server says this very change is
proven on a test cluster, and keeps an earlier decision as an "earlier approval", never as validation; approval itself is not gated by the proof (UI only, logic and routes
unchanged). A declared workflow is "research approval only", never "not approvable". The cluster chip says "Connected": write permission is not verified until a change is applied.

## Real data only

- **Real data only at runtime.** No route, page, dashboard, prediction, recommendation, approval or
  validation may load sample, demo or fixture data in place of live evidence. If the cluster (or any
  other required evidence) cannot be read, fail with an explicit `EvidenceError` code
  (`app/shared/evidence_errors.py`), never a substituted answer. `sample_data/`, the `get_sample_*`
  loaders and `experiments/` are for automated tests and research runs only; research-only HTTP routes
  live in `tests/support/research_routes.py` and are never mounted by `app.main`. The one exception is
  Member 2's scripted chaos/benchmark dry-run routes (`/api/deployments/chaos/*`, `/benchmarks/*`): they stay
  mounted, labelled as dry-run, and are named in `tests/support/labelled_research_routes.py`, so a new
  sample, demo or benchmark route still fails the guards. `tests/test_no_sample_runtime.py` enforces this. Unknown facts stay `None`; never default them
  (no `accuracy=1.0`, `restart_count=0`, `zone="default-zone"`, invented nodes or capacities).
- Unit tests must not read the developer's kubeconfig: use `tests/support/fake_cluster.py` and the
  `use_cluster` fixture; real-cluster tests are opt-in (`@pytest.mark.live_cluster`,
  `RESILIENCE_TEST_KUBECONFIG`).
