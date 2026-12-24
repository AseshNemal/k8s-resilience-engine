"""The v2 application: JSON API under ``/api``, the UI files at ``/``."""

import threading
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import Settings
from app.connect.routes import router as connect_router
from app.connect.run import Runner
from app.engine.workflow_discovery.store import WorkflowStore
from app.mapping.routes import router as mapping_router
from app.prediction.routes import router as prediction_router
from app.recommendation.routes import router as recommendation_router
from app.scans import Scans
from app.settings.routes import router as settings_router
from app.topology.routes import router as topology_router
from app.integrations.docker.workers import Workers
from app.integrations.kubernetes.client import open_client
from app.integrations.traces.attribution import PodIndex, open_attributing
from app.tracing.routes import router as tracing_router
from app.tracing.switch import TraceSwitch
from app.validation.experiments import Experiments
from app.validation.routes import opener as open_cluster
from app.validation.routes import router as validation_router
from app.workflows.explore import ExploreRuns
from app.workflows.explore import router as explore_router
from app.workflows.live import LiveSessions
from app.workflows.live import router as live_router
from app.workflows.routes import router as workflows_router
from app.workflows.testing import WorkflowTests
from app.workflows.testing import router as testing_router
from app.workflows.traffic import TrafficRuns
from app.workflows.traffic import router as traffic_router

UI_DIR = Path(__file__).resolve().parents[1] / "ui"

app = FastAPI(title="Resilience Engine v2")
app.state.settings = Settings.from_env()
app.state.pod_index = PodIndex(lambda: open_client(app.state.settings))
app.state.runner = Runner(app.state.settings, open_traces=lambda: open_attributing(app.state.settings, app.state.pod_index))
app.state.workflows = WorkflowStore(app.state.settings.workflows_file)
app.state.scans = Scans()
app.state.live = LiveSessions()
app.state.traffic = TrafficRuns()
app.state.explore = ExploreRuns()
app.state.workflow_tests = WorkflowTests()
app.state.tracing = TraceSwitch(lambda: open_client(app.state.settings), app.state.settings.tracing_state_file,
                                app.state.settings.tracing_otlp_endpoint, app.state.settings.tracing_idle_seconds)
app.state.experiments = Experiments(
    lambda: open_cluster(app), lambda: app.state.workflows.all(), app.state.settings.experiments_file,
    containers=Workers(app.state.settings.worker_agent_socket),
    tracing_busy=lambda: bool(app.state.tracing.operation and app.state.tracing.operation.state == "running"),
    keep_tracing=lambda: app.state.tracing.touch())
app.include_router(connect_router)
app.include_router(settings_router)
app.include_router(tracing_router)
app.include_router(live_router)
app.include_router(traffic_router)
app.include_router(explore_router)
app.include_router(testing_router)
app.include_router(workflows_router)
app.include_router(topology_router)
app.include_router(mapping_router)
app.include_router(prediction_router)
app.include_router(recommendation_router)
app.include_router(validation_router)

# On a TCP port (development, plain container) only local host names are answered, so a web page cannot
# reach the API through DNS rebinding. The extension listens on the Docker Desktop socket only.
if not app.state.settings.allow_settings_writes:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


def _idle_watch() -> None:
    """The one background loop: tracing left on with nobody watching is turned off. First, an experiment the
    last shutdown interrupted goes on, so workers it stopped are started again without a page open."""
    try:
        app.state.experiments.resume()
    except Exception:  # noqa: BLE001 - unreadable records are reported by the page
        pass
    while True:
        time.sleep(60)
        try:
            if not app.state.experiments.busy():
                app.state.tracing.check_idle()
        except Exception:  # noqa: BLE001 - a failed check must not end the loop; the next minute tries again
            pass


if app.state.settings.allow_settings_writes:
    threading.Thread(target=_idle_watch, name="tracing-idle", daemon=True).start()


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Mounted last so it does not shadow the API routes.
app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")
