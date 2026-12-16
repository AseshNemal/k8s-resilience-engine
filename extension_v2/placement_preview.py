"""Local read-only prototype server alongside the v2 development server on port 8100."""

from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, Query
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from extension_v2.config import Settings
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
settings = Settings.from_env()


@app.get("/api/{source}")
def evidence(source: Literal["workflows", "observed", "topology", "mapping"], namespace: str = "") -> dict:
    """Reuse the running server's trace and topology configuration."""
    path = "workflows/observed" if source == "observed" else source
    try:
        response = httpx.get(f"http://127.0.0.1:8100/api/{path}", trust_env=False,
                             params={"namespace": namespace} if source in ("topology", "mapping") else {}, timeout=30)
        return response.raise_for_status().json()
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "error": {"message": "Cannot read the v2 server on port 8100"}}


def _service_ports(item: dict) -> dict:
    spec = item.get("spec") or {}
    return {"name": item["metadata"]["name"], "ports": [
        {key: port.get(key) for key in ("port", "targetPort", "protocol", "nodePort")}
        for port in spec.get("ports") or []
    ]}


@app.get("/inventory/{resource}")
def inventory(resource: Literal["nodes", "pods", "services"], cluster: str,
              namespace: str = Query(pattern=r"^[a-z0-9][a-z0-9-]*$")) -> dict:
    """Read each inventory stage independently before resolving service placement."""
    try:
        with open_client(settings) as kube:
            if kube.cluster_uid() != cluster:
                return {"ok": False, "error": {"message": "Cluster identity mismatch"}}
            if resource == "nodes":
                items = [{"name": n.name, "ready": n.ready, "controlPlane": n.control_plane,
                          "zone": n.zone} for n in kube.list_nodes()]
            elif resource == "pods":
                items = [{"name": p.name, "node": p.node, "phase": p.phase, "ready": p.ready}
                         for p in kube.list_pods(namespace)]
            else:
                items = kube._list(f"/api/v1/namespaces/{namespace}/services", _service_ports)
            return {"ok": True, "items": items}
    except IntegrationError as error:
        return {"ok": False, "error": {"code": error.code.value, "message": error.message}}


def _usage(record: dict) -> dict:
    cpu = record.get("cpu") or {}
    memory = record.get("memory") or {}
    return {"nano": cpu.get("usageNanoCores"), "bytes": memory.get("workingSetBytes"),
            "cpuTime": cpu.get("time"), "memoryTime": memory.get("time")}


@app.get("/usage")
def usage(namespace: str, cluster: str, node: str = Query(pattern=r"^[a-z0-9][a-z0-9.-]*$")) -> dict:
    """Return only the chosen node and namespace's kubelet samples on the matching cluster."""
    try:
        with open_client(settings) as kube:
            if kube.cluster_uid() != cluster:
                return {"ok": False, "error": {"message": "Cluster identity mismatch"}}
            if node not in {item.name for item in kube.list_nodes()}:
                return {"ok": False, "error": {"message": "Node no longer present"}}
            data = kube._get(f"/api/v1/nodes/{node}/proxy/stats/summary")
            if data.get("node", {}).get("nodeName") != node:
                return {"ok": False, "error": {"message": "Node identity unavailable"}}
            return {"ok": True, "node": _usage(data["node"]),
                    "pods": {p["podRef"]["name"]: _usage(p) for p in data.get("pods", [])
                             if p.get("podRef", {}).get("namespace") == namespace}}
    except IntegrationError as error:
        return {"ok": False, "error": {"code": error.code.value, "message": error.message}}


app.mount("/", StaticFiles(directory=Path(__file__).parent / "ui"), name="preview")
