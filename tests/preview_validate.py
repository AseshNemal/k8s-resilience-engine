"""Look at the pages against a simulated cluster, without Docker: a development aid, never evidence.

    python -m tests.preview_validate        # http://localhost:8110

The page stops and starts the simulated workers. From outside:  curl -X POST 'localhost:8110/sim/stop?node=desktop-worker'  (or /sim/start)
A bigger one:  PREVIEW_WORKERS=20 PREVIEW_SERVICES=60 python -m …
"""

import base64
import os
import ssl
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from tests.sim_cluster import BOOKINFO, SimCluster
from app.tracing import certs

PORT, API_PORT = int(os.environ.get("PREVIEW_PORT", 8110)), int(os.environ.get("PREVIEW_API_PORT", 8111))


def serve(sim: SimCluster, folder: Path) -> Path:
    """The simulated API on a real TLS port, and a kubeconfig for it."""
    key = certs._key()
    cert = certs._text(certs._cert("localhost", key, "localhost", key, ca=False, dns="localhost", now=datetime.now(timezone.utc)))
    (folder / "tls.pem").write_text(cert + certs._pem(key))
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            import json
            path, _, query = self.path.partition("?")
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            with lock:
                status, answer = sim.answer(self.command, path, query, body)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PATCH = _answer

        def log_message(self, *_) -> None:
            pass

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "tls.pem")
    server = ThreadingHTTPServer(("127.0.0.1", API_PORT), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = folder / "config"
    config.write_text(yaml.safe_dump({
        "current-context": "simulated", "contexts": [{"name": "simulated", "context": {"cluster": "simulated", "user": "u"}}],
        "clusters": [{"name": "simulated", "cluster": {"server": f"https://localhost:{API_PORT}",
                                                       "certificate-authority-data": base64.b64encode(cert.encode()).decode()}}],
        "users": [{"name": "u", "user": {"token": "simulated"}}]}))
    return config


def main() -> None:
    folder = Path(tempfile.mkdtemp(prefix="v2-preview-"))
    grace, count = float(os.environ.get("PREVIEW_GRACE", 4)), int(os.environ.get("PREVIEW_WORKERS", 3))
    big = {f"service-{i:02d}": (f"service-{i:02d}", [i % count, *([(i + 1) % count] if i % 3 == 0 else [])]) for i in range(int(os.environ.get("PREVIEW_SERVICES", 0)))}
    sim = SimCluster({**BOOKINFO, **big}, grace=grace, workers=tuple(f"desktop-worker{i or ''}" for i in [0, *range(2, count + 1)]))
    os.environ.update(KUBECONFIG=str(serve(sim, folder)), WORKFLOWS_FILE=str(folder / "workflows.json"), TRACING_STATE_FILE=str(folder / "tracing.json"),
                      EXPERIMENTS_FILE=str(folder / "experiments.json"), ALLOW_SETTINGS_WRITES="1", JAEGER_URL="http://127.0.0.1:9")
    os.environ.pop("KUBE_LOOPBACK_HOST", None)

    import uvicorn

    from app.engine.workflow_discovery.model import Entry, Workflow, WorkflowService
    from app.main import app

    app.state.experiments._containers = sim
    app.state.workflows.add(lambda _: Workflow("w1", "Open product page", "bookinfo", "uid-sim", (
        WorkflowService("productpage", "required"), WorkflowService("details", "required"),
        WorkflowService("reviews", "required"), WorkflowService("ratings", "optional")), "declared", datetime.now(timezone.utc).isoformat(),
        entry=Entry("productpage", 9080, "/productpage")))
    # Its roles miss ratings, which the simulated reviews needs: the page must show a workflow that fails unexpectedly.
    app.state.workflows.add(lambda _: Workflow("w2", "Read reviews", "bookinfo", "uid-sim", (
        WorkflowService("reviews", "required"), WorkflowService("ratings", "optional")), "declared", datetime.now(timezone.utc).isoformat(),
        entry=Entry("reviews", 9080, "/reviews/0")))
    sim.calls["reviews"] = ("ratings",)
    sim.unshared = {"details"}  # a second copy breaks "Open product page": Apply must find it

    @app.post("/sim/{action}")
    def act(action: str, node: str) -> dict:
        {"stop": sim.stop, "start": sim.start}[action](node)
        return {"ok": True}

    app.router.routes.insert(0, app.router.routes.pop())  # before the UI mount, which answers everything else
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
