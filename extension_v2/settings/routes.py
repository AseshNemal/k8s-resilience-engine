"""Settings API: what the backend is running with, and the recovery actions of the Settings page.

Every answer is HTTP 200 with ``ok``, because the Docker Desktop SDK drops the body of other statuses.
Actions that change state answer only when ``allow_settings_writes`` is set (inside the extension).
"""

import os
import threading
from datetime import datetime, timezone

import yaml
from fastapi import APIRouter, Request

from extension_v2.integrations.status import IntegrationError
from extension_v2.integrations.traces.jaeger import JaegerTraceSource

router = APIRouter(prefix="/api/settings")
STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")
WRITES_DISABLED = {"ok": False, "error": {"code": "WRITES_DISABLED",
                                          "message": "this action is available only inside Docker Desktop"}}


def _credential(path: str) -> dict:
    """Which cluster the saved kubeconfig points at. Never its token."""
    try:
        stat = os.stat(path)
        with open(path, "rb") as handle:
            document = yaml.safe_load(handle.read(1024 * 1024)) or {}
    except FileNotFoundError:
        return {"saved": False}
    except (OSError, yaml.YAMLError):
        return {"saved": True, "readable": False}
    context = document.get("current-context") if isinstance(document, dict) else None
    clusters = document.get("clusters") if isinstance(document, dict) else None
    server = next((c.get("cluster", {}).get("server") for c in clusters or [] if isinstance(c, dict)), None)
    saved_at = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
    return {"saved": True, "readable": True, "context": context, "server": server, "savedAt": saved_at}


def _traces(url: str) -> dict:
    try:
        with JaegerTraceSource(url, 3.0) as source:
            return {"url": url, "answers": True, "services": len(source.list_services())}
    except IntegrationError as error:
        return {"url": url, "answers": False, "error": error.message}


@router.get("/status")
def status(request: Request) -> dict:
    settings = request.app.state.settings
    return {
        "ok": True,
        "backend": {"startedAt": STARTED_AT, "version": os.environ.get("V2_VERSION", "dev"),
                    "writesAllowed": settings.allow_settings_writes},
        "credential": _credential(settings.kubeconfig),
        "traces": _traces(settings.jaeger_url),
    }


@router.post("/forget-cluster")
def forget_cluster(request: Request) -> dict:
    """Delete the saved kubeconfig. The account stays in the cluster; connecting again reuses it."""
    settings = request.app.state.settings
    if not settings.allow_settings_writes:
        return WRITES_DISABLED
    try:
        os.remove(settings.kubeconfig)
    except FileNotFoundError:
        pass
    except OSError:
        return {"ok": False, "error": {"code": "CREDENTIAL_NOT_REMOVED", "message": "the saved kubeconfig could not be removed"}}
    return {"ok": True, "run": request.app.state.runner.start()}


@router.post("/restart")
def restart(request: Request) -> dict:
    """End the process after answering; the container's restart policy starts it again."""
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED
    threading.Timer(0.5, os._exit, args=(1,)).start()
    return {"ok": True}
