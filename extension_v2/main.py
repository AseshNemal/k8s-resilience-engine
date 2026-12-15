"""The v2 application: JSON API under ``/api``, the UI files at ``/``."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from extension_v2.config import Settings
from extension_v2.connect.routes import router as connect_router
from extension_v2.connect.run import Runner

UI_DIR = Path(__file__).parent / "ui"

app = FastAPI(title="Resilience Engine v2")
app.state.settings = Settings.from_env()
app.state.runner = Runner(app.state.settings)
app.include_router(connect_router)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Mounted last so it does not shadow the API routes.
app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")
