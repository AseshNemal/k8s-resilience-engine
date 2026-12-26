"""A small cluster that reacts: Deployments roll out, workers stop and come back, the spread rule is
enforced. For tests and for looking at the Validate page (``preview_validate.py``); never part of the product.

Time is whatever ``clock`` says, so tests control it. It answers the API paths the engine uses and nothing else.
"""

import copy
import json
import math
import re
import time
from urllib.parse import parse_qs

import httpx

HOST = "kubernetes.io/hostname"
WORKERS = ("desktop-worker", "desktop-worker2", "desktop-worker3")
# Deployment → (Service, the workers its pods start on)
BOOKINFO = {"details-v1": ("details", [0]), "productpage-v1": ("productpage", [0]), "ratings-v1": ("ratings", [0]),
            "reviews-v1": ("reviews", [0]), "reviews-v2": ("reviews", [1]), "reviews-v3": ("reviews", [2])}


def merge(target: dict, patch: dict) -> dict:
    out = dict(target)
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = merge(out.get(k) if isinstance(out.get(k), dict) else {}, v) if isinstance(v, dict) else v
    return out


class SimCluster:
    def __init__(self, layout=BOOKINFO, *, namespace="bookinfo", workers=WORKERS, clock=time.time, grace=2.0, start=1.0) -> None:
        self.clock, self.grace, self.start_seconds, self.ns = clock, grace, start, namespace
        self.version, self.serial, self.writes = 1, 0, []
        self.nodes = {w: {"stopped": None, "started": None} for w in workers}
        self.deployments, self.pods = {}, []
        self.services = {}
        self.calls = {"productpage": ("details",)}
        """Service → the Services it cannot answer without."""
        self.unshared: set[str] = set()
        """Services that keep their data in memory: with two copies, every second request misses it."""
        self.turn = 0
        self.blocked = False
        """New pods never start: a rollout that cannot finish."""
        for name, (service, places) in layout.items():
            self.services[service] = {"app": service}
            self.deployments[name] = {
                "apiVersion": "apps/v1", "kind": "Deployment",
                "metadata": {"name": name, "namespace": namespace, "uid": f"d-{name}", "generation": 1, "resourceVersion": "1"},
                "spec": {"replicas": len(places), "selector": {"matchLabels": {"app": service, "version": name}},
                         "template": {"metadata": {"labels": {"app": service, "version": name}}, "spec": {"containers": [{"name": service}]}}}}
            for i in places:
                self._pod(name, workers[i], ready_at=0)

    # ---- what a person does ----

    def stop(self, node: str) -> None:
        self.nodes[node].update(stopped=self.clock(), started=None)

    def start(self, node: str) -> None:
        self.nodes[node].update(stopped=None, started=self.clock())

    def of_cluster(self, machine_ids: dict[str, str]) -> dict[str, bool]:
        """Stands in for ``Workers``, with ``stop`` and ``start``."""
        return {n: s["stopped"] is None for n, s in self.nodes.items() if machine_ids.get(n) == f"machine-{n}"}

    def usage(self) -> list[dict]:
        """Invented figures: a worker is busier with more ready pods."""
        out = []
        for i, (n, s) in enumerate(self.nodes.items()):
            if s["stopped"] is None:
                load = 60 + 45 * sum(1 for p in self.pods if p["node"] == n and self.pod_ready(p)) + 25 * math.sin(self.clock() / 7 + i)
                s["cpu"] = s.get("cpu", 0) + int(load * 1e6 * (self.clock() - s.get("measured", self.clock())))
                s["measured"] = self.clock()
                out.append({"name": n, "cpuNanos": s["cpu"], "memoryBytes": int((300 + 2 * load) * 2**20)})
        return out

    # ---- controllers ----

    def node_ready(self, node: str) -> bool:
        n, now = self.nodes[node], self.clock()
        if n["stopped"] is not None:
            return now < n["stopped"] + self.grace
        return n["started"] is None or now >= n["started"] + self.start_seconds

    def pod_ready(self, pod: dict) -> bool:
        n, now = self.nodes[pod["node"]], self.clock()
        if n["stopped"] is not None:
            return now < n["stopped"] + self.grace + 1  # marked a moment after the worker
        if n["started"] is not None and now < n["started"] + 2 * self.start_seconds:
            return False
        return pod["ready_at"] is not None and now >= pod["ready_at"]

    def _hash(self, name: str) -> str:
        return format(abs(hash(json.dumps(self.deployments[name]["spec"]["template"], sort_keys=True))) % 16**8, "x")

    def _pod(self, name: str, node: str, ready_at=None) -> None:
        self.serial += 1
        h = self._hash(name)
        self.pods.append({"name": f"{name}-{h}-{self.serial}", "deployment": name, "node": node, "hash": h,
                          "ready_at": None if self.blocked else self.clock() + self.start_seconds if ready_at is None else ready_at})

    def _place(self, name: str) -> str | None:
        """The least loaded ready worker the hard hostname spread rules allow."""
        spec = self.deployments[name]["spec"]["template"]["spec"]
        up = [n for n in self.nodes if self.node_ready(n)]
        for rule in spec.get("topologySpreadConstraints") or []:
            if rule["topologyKey"] != HOST:
                continue
            app = rule["labelSelector"]["matchLabels"]["app"]
            count = {n: sum(1 for p in self.pods if p["node"] == n and self.deployments[p["deployment"]]["spec"]["template"]["metadata"]["labels"]["app"] == app) for n in up}
            low = 0 if len(up) < rule.get("minDomains", 1) else min(count.values(), default=0)
            up = [n for n in up if count[n] + 1 - low <= rule["maxSkew"]]
        return min(up, key=lambda n: sum(1 for p in self.pods if p["node"] == n), default=None)

    def tick(self) -> None:
        for name, d in self.deployments.items():
            wanted, h = d["spec"]["replicas"], self._hash(name)
            new = [p for p in self.pods if p["deployment"] == name and p["hash"] == h]
            old = [p for p in self.pods if p["deployment"] == name and p["hash"] != h]
            waiting = [p for p in new if not self.pod_ready(p)]
            if len(new) < wanted and not waiting:
                node = self._place(name)
                if node:
                    self._pod(name, node)
            up = len(new) - len(waiting)
            for p in old[:max(0, up + len(old) - wanted)] or (new[wanted:] if not old else []):
                self.pods.remove(p)

    def works(self, service: str) -> bool:
        """It has a running pod, on a worker that is up, and so has everything it calls."""
        up = sum(1 for p in self.pods if self.deployments[p["deployment"]]["spec"]["template"]["metadata"]["labels"]["app"] == service
                 and self.nodes[p["node"]]["stopped"] is None and self.pod_ready(p))
        if service in self.unshared and up > 1:
            self.turn += 1
            if self.turn % 2:
                return False
        return up > 0 and all(self.works(s) for s in self.calls.get(service, ()))

    # ---- the API ----

    def _deployment(self, name: str) -> dict:
        d, h = copy.deepcopy(self.deployments[name]), self._hash(name)
        mine = [p for p in self.pods if p["deployment"] == name]
        d["status"] = {"observedGeneration": d["metadata"]["generation"], "replicas": len(mine),
                       "updatedReplicas": sum(1 for p in mine if p["hash"] == h), "availableReplicas": sum(1 for p in mine if self.pod_ready(p))}
        return d

    def _pods(self) -> list[dict]:
        out = []
        for p in self.pods:
            labels = self.deployments[p["deployment"]]["spec"]["template"]["metadata"]["labels"]
            rs = f"{p['deployment']}-{p['hash']}"
            out.append({"metadata": {"namespace": self.ns, "name": p["name"], "uid": p["name"], "labels": labels,
                                     "ownerReferences": [{"kind": "ReplicaSet", "name": rs, "uid": rs, "controller": True}]},
                        "spec": {"nodeName": p["node"], "containers": [{"name": "c", "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}}}]},
                        "status": {"phase": "Running", "qosClass": "Burstable",
                                   "conditions": [{"type": "Ready", "status": "True" if self.pod_ready(p) else "False"}]}})
        return out

    def items(self, path: str) -> list[dict] | None:
        ns = f"/namespaces/{self.ns}"
        path = path.replace(ns, "")
        if path == "/api/v1/nodes":
            size = {"cpu": "4", "memory": "4Gi", "pods": "110"}
            control = {"metadata": {"name": "desktop-control-plane", "labels": {"node-role.kubernetes.io/control-plane": ""}},
                       "status": {"conditions": [{"type": "Ready", "status": "True"}], "allocatable": size, "capacity": size}}
            return [control, *({"metadata": {"name": n, "labels": {HOST: n}}, "status": {
                "conditions": [{"type": "Ready", "status": "True" if self.node_ready(n) else "Unknown"}], "allocatable": size, "capacity": size,
                "nodeInfo": {"machineID": f"machine-{n}"}}}
                for n in self.nodes)]
        if path == "/api/v1/pods":
            return self._pods()
        if path == "/api/v1/services":
            return [{"metadata": {"namespace": self.ns, "name": s}, "spec": {"selector": sel, "ports": [{"port": 9080, "protocol": "TCP"}]}}
                    for s, sel in self.services.items()]
        if path == "/apis/apps/v1/deployments":
            return [self._deployment(n) for n in self.deployments]
        if path == "/apis/apps/v1/replicasets":
            return [{"metadata": {"namespace": self.ns, "name": rs, "uid": rs, "ownerReferences": [
                {"kind": "Deployment", "name": d, "uid": f"d-{d}", "controller": True}]}}
                for d, rs in sorted({(p["deployment"], f"{p['deployment']}-{p['hash']}") for p in self.pods})]
        if path in ("/apis/autoscaling/v2/horizontalpodautoscalers", "/apis/policy/v1/poddisruptionbudgets",
                    "/api/v1/resourcequotas", "/api/v1/persistentvolumeclaims"):
            return []
        return None

    def answer(self, method: str, path: str, query: str, body: bytes) -> tuple[int, dict]:
        self.tick()
        if path == "/api/v1/namespaces/kube-system":
            return 200, {"metadata": {"name": "kube-system", "uid": "uid-sim"}}
        proxied = re.fullmatch(rf"/api/v1/namespaces/{self.ns}/services/([^/:]+):\d+/proxy(/.*)", path)
        if proxied:
            return (200 if self.works(proxied.group(1)) and proxied.group(2) != "/missing" else 503), {}
        one = re.fullmatch(rf"/apis/apps/v1/namespaces/{self.ns}/deployments/([^/]+)", path)
        if one:
            name = one.group(1)
            if name not in self.deployments:
                return 404, {"message": "not found"}
            if method == "PATCH":
                patch, held = json.loads(body), self.deployments[name]
                sent = (patch.get("metadata") or {}).pop("resourceVersion", None)
                if sent and sent != held["metadata"]["resourceVersion"]:
                    return 409, {"message": "the object has been modified"}
                merged = merge(held, patch)
                if "dryRun" not in parse_qs(query):
                    self.version += 1
                    merged["metadata"].update(generation=held["metadata"]["generation"] + 1, resourceVersion=str(self.version))
                    self.deployments[name] = merged
                    self.writes.append((name, patch["spec"]))
                return 200, merged
            return 200, self._deployment(name)
        items = self.items(path) if method == "GET" else None
        return (404, {"message": "not found"}) if items is None else (200, {"items": items, "metadata": {}})

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            status, body = self.answer(request.method, request.url.path, request.url.query.decode(), request.content)
            return httpx.Response(status, json=body)
        return httpx.MockTransport(handle)
