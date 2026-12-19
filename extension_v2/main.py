"""The v2 application: JSON API under ``/api``, the UI files at ``/``."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from extension_v2.config import Settings
from extension_v2.connect.routes import router as connect_router
from extension_v2.connect.run import Runner
from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.mapping.routes import router as mapping_router
from extension_v2.prediction.routes import router as prediction_router
from extension_v2.recommendation.routes import router as recommendation_router
from extension_v2.scans import Scans
from extension_v2.settings.routes import router as settings_router
from extension_v2.topology.routes import router as topology_router
from extension_v2.workflows.live import LiveSessions
from extension_v2.workflows.live import router as live_router
from extension_v2.workflows.routes import router as workflows_router
from extension_v2.workflows.testing import WorkflowTests
from extension_v2.workflows.testing import router as testing_router
from extension_v2.workflows.traffic import TrafficRuns
from extension_v2.workflows.traffic import router as traffic_router

UI_DIR = Path(__file__).parent / "ui"

app = FastAPI(title="Resilience Engine v2")
app.state.settings = Settings.from_env()
app.state.runner = Runner(app.state.settings)
app.state.workflows = WorkflowStore(app.state.settings.workflows_file)
app.state.scans = Scans()
app.state.live = LiveSessions()
app.state.traffic = TrafficRuns()
app.state.workflow_tests = WorkflowTests()
app.include_router(connect_router)
app.include_router(settings_router)
app.include_router(live_router)
app.include_router(traffic_router)
app.include_router(testing_router)
app.include_router(workflows_router)
app.include_router(topology_router)
app.include_router(mapping_router)
app.include_router(prediction_router)
app.include_router(recommendation_router)

# On a TCP port (development, plain container) only local host names are answered, so a web page cannot
# reach the API through DNS rebinding. The extension listens on the Docker Desktop socket only.
if not app.state.settings.allow_settings_writes:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Mounted last so it does not shadow the API routes.
app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")
