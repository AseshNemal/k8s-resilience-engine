# Architecture

How the engine at the repository root (v2) works. `README.md` covers installation, `AGENTS.md` the rules and commands,
and `PLANNING.md` what is built and verified.

## Parts

| Part | Runs | Purpose |
|---|---|---|
| `ui/` | In the Docker Desktop window | The pages. Plain JavaScript, no build step |
| `app/` (service `resilience-v2`) | Docker Desktop's VM | The API and the algorithms. Listens on a Unix socket only |
| `worker-agent` service | Docker Desktop's VM | The only holder of the Docker socket. Lists, measures, stops and starts kind worker containers. No network |
| `jaeger` service | Docker Desktop's VM | Stores traces in memory. Receives spans on `127.0.0.1:4327` (gRPC) and `4328` (HTTP) |
| `helper/` | The user's computer | Go program that lists the kubeconfig's clusters and creates the engine's account |

`extension/compose.yaml` defines the three services. `v1/` is separate: the engine does not import it and the image
does not contain it.

## Pipeline

The algorithms are pure functions in `app/engine/`. The route packages read the cluster and the traces through
`app/integrations/`, then call them.

| Stage | Algorithms | Folder (`app/engine/`) | API | Tab |
|---|---|---|---|---|
| Workflow discovery | Root-Span Grouping, Frequency Classification, Call-Graph Extraction | `workflow_discovery/` | `/api/workflows` | Discover, Workflows |
| Topology | Selector-Based Service Resolution, Replica Concentration Analysis | `topology/` | `/api/topology`, `/api/mapping` | Workflows |
| Prediction | Node-Failure Simulation, Service Survival, Workflow Survival, Blast Radius | `prediction/` | `/api/prediction` | Failure impact |
| Recommendation | Candidate Generation, Feasibility Analysis, What-If Simulation, Candidate Ranking | `recommendation/` | `/api/recommendation` | Recommendations |
| Validation | Predicted versus Observed, Role Evidence, Change Check | `validation/` | `/api/validation` | Validate |

`/api/connect`, `/api/tracing` and `/api/settings` serve connection, the trace switch and the Settings tab. Each
module's docstring states its input, output and limitation.

What the results mean:

- A Service survives while one ready replica remains. A workflow survives while every required Service survives.
- Placement is judged at the moment of failure. Rescheduling afterwards is not counted.
- Frequency roles are candidates, not confirmed dependencies.
- During a trial, Service readiness is observed. A workflow has two outcomes: *derived* follows from the observed
  Services by the Workflow Survival rule; *measured* is what real requests got.

## Measuring workflows

With "Measure" on, a trial sends each workflow its request every 2 seconds, through the API server's Service proxy.

- **Which request:** the workflow's saved entry, or the `GET` operation an observed workflow was found by. It can have
  steps (`/cart/add?sku=mug /checkout`): each must succeed. Only `GET` is sent, but a `GET` that changes data changes it.
- **What counts:** HTTP 2xx or 3xx within 10 seconds is answered; anything else failed. A request that could not be sent
  is unknown.
- **When it is judged:** after every pod of the stopped workers was marked not ready, for at most 2 minutes, before
  Kubernetes starts replacements. Requests lost earlier, until Kubernetes notices the failure, are reported apart. For a worker
  stopped by hand the moment is unknown, so failures in the minute before Kubernetes reports it count as lost earlier.
- **Outcome:** all answered, *survives*; none, *fails*; some, *intermittent*, which never counts as predicted. A workflow
  whose requests already failed before the stop is not measured. Before and after a change are compared only for
  workflows that were sent the same request both times.

"All runs" adds up every saved trial: agreement, and the two kinds of wrong prediction (failed unexpectedly, survived
unexpectedly). Copy CSV gives one line per Service and workflow of every trial. The newest 20 experiments of an
application are kept.

Limits: an answer with less in it still counts as answered; one request stands for the whole workflow; repeated runs of
one case are not independent. Switch tracing off first: its mesh runs on the workers and would fail with them.

## Learning from measured trials

- **Roles (Role Evidence).** A Service that was down while a workflow's requests were answered is not required. When
  they failed, one of the Services that were down is. "Roles to correct" lists what this contradicts, with the number
  of runs. Services that share a worker always fail together, so when several could explain a failure the user picks
  one. Only trials before a change, with the workflow's present request, count. Nothing changes until the user accepts
  it; the observed role is kept beside the accepted one.
- **Second copies (Change Check).** The cluster does not say whether a Service works as several replicas; one that
  keeps its data in memory does not. Apply can send each workflow 3 requests before the change and 8 after the rollout.
  A workflow that answered before and then fails at least 2 is reported as broken, and Reset is offered. Services the
  user keeps as one copy, saved per cluster and namespace, get no second replica from Candidate Generation.

## API conventions

- Handled errors return HTTP 200 with `"ok": false` and an error code, because the Docker Desktop SDK drops the body
  of other statuses. Always check `ok`. Exceptions include an unknown connection run and a missing required parameter.
- Long analyses run as a scan: `POST …/scan` returns an id, and `GET …/scan/{id}` returns progress, then the result.
- Routes that change state, or send requests to the application, answer only when `ALLOW_SETTINGS_WRITES=1`. Only the
  extension sets it, so the development port cannot use them.

## Cluster access and writes

Connect creates the ServiceAccount `resilience-v2-reader` in the namespace `resilience-v2`. Despite its name it has
**full access** to the cluster, so connect test clusters only. Its token is requested for 7 days and is not renewed
automatically: connect again before it expires. A cloud may allow less; EKS allows 24 hours.

A cluster that signs in with a login program (the kubeconfig's `exec`, as EKS, GKE and AKS use) runs it on the user's
computer, in the helper, only when connecting and only after the page has shown the exact command and the user agreed.
If the kubeconfig entry changes after that, the helper refuses. The backend gets the account's token, never the cloud
credential. `auth-provider`, programs that need a terminal, proxies, passwords and disabled TLS checks are refused.

The collector sends traces to `host.docker.internal`, so tracing works only when the cluster runs on this computer. The
engine refuses to switch it on for any other cluster (the API server's address decides); build workflows by hand there. Validate can stop workers only when they are kind containers.

After Connect, the engine changes the cluster only through:

| Action | Change |
|---|---|
| Tracing on | Adds Linkerd and a collector, then restarts the application's Deployments |
| Tracing off | Restarts them again and scales Linkerd and the collector to zero. Also happens by itself after 30 idle minutes |
| Apply | Sets a Deployment's replicas and topology spread, and an autoscaler's minimum. Earlier values are saved first |
| Reset | Restores the values saved by Apply |
| Start a trial | Can stop the chosen worker containers, and starts them again. With "Measure", sends `GET` requests to the application |

## Saved data

| What | Where | Survives a Docker restart |
|---|---|---|
| Cluster credential | `/data/kube/config` | Yes |
| Workflows and rejected suggestions | `/data/workflows.json` | Yes |
| Experiments and the values Reset needs | `/data/experiments.json` | Yes |
| Tracing consent and state | `/data/tracing.json` | Yes |
| Traces | Jaeger's memory | No |
| Scans, live discovery sessions | The backend's memory | No |

`/data` is the volume `resilience-v2-data`. Saved workflows belong to one cluster, identified by its UID.

`app/config.py` documents every setting, with its environment variable and default.

## Troubleshooting

| Symptom | Cause and action |
|---|---|
| "No traces in the last 60 minutes" | No recent traffic, or Docker restarted. Turn tracing on in Discover, then send traffic or use Explore |
| `METRICS_UNAVAILABLE` | The Metrics API did not answer; it needs metrics-server. Usage stays unknown and the other results still work |
| Pods show `Unknown` just after Docker starts | The cluster is still recovering. This took about 90 seconds on 2026-12-26 |
| Access refused after about a week | The token expired. Connect again |
| No option to stop workers | It needs the installed extension and a cluster whose nodes are kind containers, such as Docker Desktop's own |
| New code does not appear | Run `python3 scripts/manage.py update` |
