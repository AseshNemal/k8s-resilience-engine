"""The cross-layer failure portfolio page, on the connected cluster's real data.

The main application mounts this sub-application at ``PORTFOLIO_PATH``. Its inputs come from one read of the connected
cluster (``live_portfolio``): the workflows reviewed for the application and its observed placement. Node failures are
simulated on a copy of that placement; the cluster is never changed. The disposable synthetic builder in
``run_disposable_portfolio_demo`` remains a research CLI only and is not reachable from here.
"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field

from app.shared.evidence_errors import EvidenceError
from experiments.failure_impact_validation.live_portfolio import (
    build_live_portfolio_generation,
    build_live_portfolio_results,
)
from experiments.failure_impact_validation.run_disposable_portfolio_demo import (
    COMPONENT4_HANDOFF_FILE,
    CROSS_LAYER_FILE,
    DEPLOYMENT_FILE,
    METADATA_FILE,
    RESULT_FILE,
    WORKFLOWS_FILE,
)


BASE_DIR = Path(__file__).resolve().parent
PORTFOLIO_PATH = "/components/failure-impacts/portfolio"
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

app = FastAPI(
    title="Component 3 Cross-Layer Failure Portfolio",
    description="Every reviewed workflow of the connected cluster's application against a virtual failure of each worker node.",
    version="0.2.0",
)
app.mount("/assets", StaticFiles(directory=str(BASE_DIR / "static")), name="assets")


@app.exception_handler(EvidenceError)
async def evidence_unavailable(_request: Request, error: EvidenceError) -> JSONResponse:
    """Missing live evidence is an explicit, coded error, never a substituted answer."""
    return JSONResponse(status_code=error.http_status, content={"detail": error.detail()})


class PortfolioRequest(BaseModel):
    """Which application of the connected cluster; the only one when omitted."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    namespace: str | None = None


class NodeFailureRequest(PortfolioRequest):
    """The worker node to fail virtually."""

    failed_node: str = Field(alias="failedNode")


def _generation_response(artifacts: dict[str, object]) -> dict[str, object]:
    return {
        "metadata": artifacts[METADATA_FILE],
        "workflowArtifact": artifacts[WORKFLOWS_FILE],
        "deploymentGraph": artifacts[DEPLOYMENT_FILE],
        "crossLayerArtifact": artifacts[CROSS_LAYER_FILE],
    }


def _result_response(artifacts: dict[str, object]) -> dict[str, object]:
    return {
        **_generation_response(artifacts),
        "resultArtifact": artifacts[RESULT_FILE],
        "component4Handoff": artifacts[COMPONENT4_HANDOFF_FILE],
    }


@app.get("/", response_class=HTMLResponse)
def portfolio_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="disposable_portfolio.html",
        context={"page_title": "Cross-Layer Failure Portfolio"},
    )


@app.post("/api/live/generate")
def read_live_portfolio(request: PortfolioRequest) -> dict[str, object]:
    """The application's reviewed workflows, its observed topology and every cross-layer graph."""
    return _generation_response(build_live_portfolio_generation(request.namespace))


@app.post("/api/live/fail-all")
def simulate_all_worker_nodes(request: PortfolioRequest) -> dict[str, object]:
    """Each worker node of the application failed virtually, one at a time."""
    return _result_response(build_live_portfolio_results(request.namespace))


@app.post("/api/live/fail-one")
def simulate_one_worker_node(request: NodeFailureRequest) -> dict[str, object]:
    """One chosen worker node failed virtually."""
    try:
        artifacts = build_live_portfolio_results(request.namespace, [request.failed_node])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return _result_response(artifacts)
