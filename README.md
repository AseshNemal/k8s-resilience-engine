# K8s Resilience Engine

A Docker Desktop extension that finds the business workflows running on a Kubernetes cluster, predicts which of them
stop when worker nodes fail, recommends deployment changes, and tests the prediction by really stopping workers.

```text
Workflow → Service → Pod → Node → Failure Domain
```

**Stack:** FastAPI, plain HTML/CSS/JavaScript, a small Go host helper

## Install

1. Install and start Docker Desktop. In **Settings → Extensions**, turn on Docker Extensions and turn off **Allow only
   extensions distributed through the Docker Marketplace**.
2. Run this with Python 3.9 or newer:

   ```sh
   git clone https://github.com/AseshNemal/k8s-resilience-engine.git
   cd k8s-resilience-engine
   python3 scripts/manage.py install
   ```

3. Open **Resilience Engine v2** in Docker Desktop and connect a **test** cluster. This creates an account with full
   access to that cluster.

After pulling new code, run `python3 scripts/manage.py update`. Installed and used on an Apple silicon Mac only;
Windows and Linux installs are not verified yet.

## What each tab does

| Tab | Purpose |
|---|---|
| Connect | Select the one cluster and the one namespace every other tab works on, and see its services on the workers |
| Discover | Turn tracing on and find workflows from real requests |
| Workflows | See, build and test workflows, and map them to pods and workers |
| Failure impact | Predict what every combination of failed workers takes down |
| Recommendations | Compare deployment changes that reduce the damage |
| Validate | Stop workers, send real requests to workflows, compare prediction with reality, apply or reset a change |
| Settings | Check status, reconnect, restart, or forget the cluster |

The cluster is changed only when you ask for it. Stopping workers needs a cluster whose nodes are Docker containers,
such as Docker Desktop's own.

## Team

| Member | Registration | Component | Folder (`app/engine/`) |
|---|---|---|---|
| A.D. Perera | IT23236400 | 1. Workflow Discovery | `workflow_discovery/` |
| P.A.M. Minara | IT23154476 | 2. Deployment Graph and Placement Drift | `topology/` |
| K.V.D.Y.R. Karawita | IT23236882 | 3. Cross-Layer Failure Prediction | `prediction/` |
| L.A. Nemal | IT23236264 | 4. Recommendation and Validation | `recommendation/`, `validation/` |

## Development

Development happens on v2, the project at the root of this repository.

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): how it works, cluster access, saved data and troubleshooting
- [`AGENTS.md`](AGENTS.md): layout, rules and commands
- [`PLANNING.md`](PLANNING.md): what is built and what has been verified

The first version is kept in [`v1/`](v1/README.md) and is no longer developed. It installs separately and can run
beside this one.

## License

Copyright 2026 K8s Resilience Engine Contributors. Licensed under the Apache License, Version 2.0: see
[LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party components are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
