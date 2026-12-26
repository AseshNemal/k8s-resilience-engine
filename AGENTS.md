# AGENTS.md

K8s Resilience Engine (project J26-SE-311): a four-member research project that predicts whether business workflows
survive worker-node failures in Kubernetes, recommends deployment changes and tests them.
`Workflow → Service → Pod → Node → Failure Domain`

**Work on v2, the project at the repository root.** `v1/` is the frozen first version: do not change it, and do not
remove its Docker Desktop extension (`k8s-resilience-engine`), unless the user asks. Work the user does ask for there
follows `v1/AGENTS.md`.

Read `PLANNING.md` for what is built and verified, `docs/ARCHITECTURE.md` for how the engine works, and
`v1/docs/PROJECT_CONTEXT.md` for the research context, which both versions share.

## Layout

```text
app/          FastAPI backend: routes per tab, engine/ (algorithms), integrations/ (cluster, traces, Docker)
ui/           The extension's pages: HTML, CSS, plain JavaScript, no build step
helper/       Go program Docker Desktop runs on the host: lists clusters, creates the account
extension/    Docker Desktop metadata, compose file, entrypoint
scripts/      Build and install the extension; render the tracing manifests
tests/        The engine's tests and simulated cluster
docs/         How the engine works
v1/           The first version, frozen and separate. Nothing in the engine imports it
```

## Rules

- Real data only at runtime. If the cluster or the traces cannot be read, answer with an error code, never with
  sample data. Unknown facts stay unknown (`None`, "—"), never 0. Simulated clusters live in `tests/` only.
- The engine writes to a cluster only when the user asks for it: Connect (`helper/`), tracing on and off
  (`app/tracing/`), Apply and Reset, and stopping and starting workers (`app/validation/`). Never apply a recommendation automatically.
- Only the `worker-agent` container holds the Docker socket, and it can only list, measure, stop and start this
  cluster's worker containers.
- Routes that change state answer only inside Docker Desktop (`ALLOW_SETTINGS_WRITES`), never on the development port.
- A workflow outcome in a trial is *measured* only when real requests were sent to it; otherwise it is *derived* from
  the observed Services. Name which one it is wherever it appears.
- Do not claim experimental validation without a controlled experiment, and say how many runs it had.
- Keep the extension's internal names (image `k8s-resilience-v2:dev`, volume `resilience-v2-data`, socket and helper
  names). Docker Desktop treats a new name as a new extension, and the user's saved data would stay behind.
- `*.md` is gitignored: add a new one with `git add -f`.

## Engineering Standards

These apply to every file in the repository, including `v1/`. Write code as for a maintained
open-source project: a new contributor should understand any component from its own folder.

### Simplicity

- Write the least code that solves the problem correctly. No speculative options, layers, abstractions or
  configuration for needs that do not exist yet.
- One algorithm per module, as a pure function where possible: inputs in, result out, no I/O. Reading the
  cluster, traces or a database belongs in `integrations/` or a repository module, never inside an algorithm.
- Keep component boundaries strict: an engine package calls another only through its public functions.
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

  | Algorithm | Module (`app/engine/`) |
  | --- | --- |
  | Root-Span Grouping | `workflow_discovery/auto_discovery.py` |
  | Call-Graph Extraction | `workflow_discovery/interaction_extractor.py` |
  | Frequency Classification | `workflow_discovery/dependency_classifier.py` |
  | Selector-Based Service Resolution | `topology/discovery.py` |
  | Replica Concentration Analysis | `topology/placement_metrics.py` |
  | Node-Failure Simulation | `prediction/node_failure_simulator.py` |
  | Service Survival | `prediction/service_survival.py` |
  | Workflow Survival | `prediction/workflow_survival.py` |
  | Blast Radius | `prediction/blast_radius.py` |
  | Candidate Generation | `recommendation/candidates.py` |
  | Feasibility Analysis | `recommendation/feasibility.py` |
  | What-If Simulation | `recommendation/what_if.py` |
  | Candidate Ranking | `recommendation/ranking.py` |
  | Predicted versus Observed | `validation/observation.py` |
  | Role Evidence | `validation/role_evidence.py` |
  | Change Check | `validation/change_check.py` |

  Experimental Assessment, Manual Construction and Placement Drift Analysis exist only in `v1/`.
  Adding, renaming or redefining an algorithm or a metric needs team agreement and updates this table,
  `v1/docs/PROJECT_CONTEXT.md` and the paper together.
- Labels keep their evidence level: a frequency result is a *candidate*, only Experimental Assessment
  *confirms* a dependency, and a model recalculation is never called *validation* or *observed*.
- Python follows PEP 8 names; files and folders are `snake_case`; constants are `UPPER_SNAKE_CASE`.

### Tests

- Test what carries risk: safety rules (writes, credentials, cluster identity), algorithm correctness and the
  contracts between components. One focused test per behaviour, with shared fakes.
- Do not add tests for trivial code (dataclasses, getters, pass-through calls) or repeat coverage that exists.

### Documentation

- `README.md` says what the project is and how to run it. `docs/ARCHITECTURE.md` says how it works. `v1/docs/PROJECT_CONTEXT.md` holds the research
  context and contracts. Each component may have one short `README.md` covering its algorithms, inputs,
  outputs and limitations.
- Documentation states what exists and what has been verified, and how. Never present planned,
  simulated or test-double results as real experimental evidence.
- Write in plain, precise technical English: short sentences, no marketing language.
- Keep `AGENTS.md` and `CLAUDE.md` consistent when either changes.

### Commits

- One logical change per commit, with an imperative subject line of at most 72 characters and a body that
  explains why when it is not obvious.

## Commands

```bash
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r v1/requirements.txt  # v1's file brings pytest
python -m pytest                                        # the engine's tests (tests/)
(cd helper && go test ./...)                            # Go host helper
python scripts/manage.py install                        # or update, uninstall, status; --dry-run previews
docker compose -f compose.dev.yaml up --build           # development server, http://localhost:8100
python -m tests.preview_validate                        # Validate tab on a simulated cluster, http://localhost:8110
(cd v1 && python -m pytest -n auto)                     # v1's tests, only when v1/ changes; run from inside v1/
```
