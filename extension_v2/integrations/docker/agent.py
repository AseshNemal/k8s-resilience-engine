"""The worker agent: the only process with the Docker socket, and all it can do with it.

It lists, measures, stops and starts containers that carry kind's worker label, by exact name. Control planes and every
other container do not exist for it. It listens on a Unix socket shared with the backend alone, and the backend
decides whether a container really is a worker of the connected cluster (``workers.py``).

    uvicorn extension_v2.integrations.docker.agent:app --uds /run/worker-agent/agent.sock
"""

import io
import json
import tarfile

import httpx
from fastapi import FastAPI, HTTPException

DOCKER_SOCKET = "/var/run/docker.sock"
WORKER_LABEL = "io.x-k8s.kind.role=worker"

app = FastAPI(title="Resilience Engine v2 worker agent", docs_url=None, redoc_url=None, openapi_url=None)


def _docker() -> httpx.Client:
    transport = getattr(app.state, "transport", None) or httpx.HTTPTransport(uds=DOCKER_SOCKET)
    return httpx.Client(transport=transport, base_url="http://docker", timeout=30)


def _containers(docker: httpx.Client) -> dict[str, dict]:
    answer = docker.get("/containers/json", params={"all": "true", "filters": json.dumps({"label": [WORKER_LABEL]})})
    answer.raise_for_status()
    return {c["Names"][0].lstrip("/"): c for c in answer.json() if c.get("Names")}


def _machine_id(docker: httpx.Client, container: str) -> str | None:
    """Read from the container's file system, so it works on a stopped one too."""
    answer = docker.get(f"/containers/{container}/archive", params={"path": "/etc/machine-id"})
    if answer.status_code != 200:
        return None
    with tarfile.open(fileobj=io.BytesIO(answer.content)) as archive:
        member = archive.next()
        file = archive.extractfile(member) if member and member.isfile() else None
        return file.read(64).decode("ascii", "replace").strip() if file else None


@app.get("/workers")
def workers() -> list[dict]:
    with _docker() as docker:
        return [{"name": name, "running": c.get("State") == "running", "machineId": _machine_id(docker, c["Id"])}
                for name, c in sorted(_containers(docker).items())]


@app.get("/usage")
def usage() -> list[dict]:
    """Each running worker's CPU counter and memory in use (page cache left out), as Docker measures them."""
    with _docker() as docker:
        out = []
        for name, c in sorted(_containers(docker).items()):
            if c.get("State") != "running":
                continue
            answer = docker.get(f"/containers/{c['Id']}/stats", params={"stream": "false", "one-shot": "true"})
            memory = answer.json().get("memory_stats") or {} if answer.status_code == 200 else {}
            if "usage" in memory:
                out.append({"name": name, "cpuNanos": answer.json()["cpu_stats"]["cpu_usage"]["total_usage"],
                            "memoryBytes": memory["usage"] - (memory.get("stats") or {}).get("inactive_file", 0)})
        return out


def _act(name: str, path: str, params: dict | None = None) -> dict:
    with _docker() as docker:
        found = _containers(docker).get(name)
        if found is None:
            raise HTTPException(404, "not a Kubernetes worker container")
        answer = docker.post(f"/containers/{found['Id']}/{path}", params=params)
        # 304: already running. 409 on a kill: already stopped.
        if answer.status_code not in (204, 304) and not (path == "kill" and answer.status_code == 409):
            raise HTTPException(502, f"Docker answered {answer.status_code}")
    return {"ok": True}


@app.post("/workers/{name}/stop")
def stop(name: str) -> dict:
    """SIGKILL: the worker is gone at once, as in a crash. Docker does not restart a killed container by itself."""
    return _act(name, "kill", {"signal": "SIGKILL"})


@app.post("/workers/{name}/start")
def start(name: str) -> dict:
    return _act(name, "start")
