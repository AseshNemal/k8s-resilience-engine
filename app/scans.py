"""Scans: a read and an analysis run on a worker thread, with progress the page can ask for while it runs.

The Docker Desktop SDK returns a response only when it is complete, so the page cannot stream: it starts a
scan, then asks for its progress until the result is there. What the page shows is the step the scan is on
at that moment, never a replay. Scans live in memory only; a finished one is kept until it is read or a
newer scan pushes it out.
"""

import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from time import perf_counter

KEEP = 8


class Progress:
    """Steps in the order the scan reaches them. Starting a step finishes the one before it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._steps: list[dict] = []
        self._t0 = perf_counter()

    def step(self, name: str, detail: str = "", count: int | None = None, total: int | None = None) -> None:
        with self._lock:
            now = round((perf_counter() - self._t0) * 1000)
            last = self._steps[-1] if self._steps else None
            if last and last["name"] == name:
                last.update(detail=detail, count=count, total=total)
                return
            if last:
                last.update(state="done", ms=now - last["start"])
            self._steps.append({"name": name, "detail": detail, "count": count, "total": total, "state": "running", "start": now})

    def finish(self) -> None:
        with self._lock:
            if self._steps and self._steps[-1]["state"] == "running":
                last = self._steps[-1]
                last.update(state="done", ms=round((perf_counter() - self._t0) * 1000) - last["start"])

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(s) for s in self._steps]


class Scans:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, dict] = OrderedDict()

    def start(self, run: Callable[[Progress], dict]) -> str:
        scan_id, progress = uuid.uuid4().hex, Progress()
        job = {"progress": progress, "result": None}
        with self._lock:
            self._jobs[scan_id] = job
            while len(self._jobs) > KEEP:
                self._jobs.popitem(last=False)

        def work() -> None:
            try:
                result = run(progress)
            except Exception as error:  # noqa: BLE001 - the page must hear about any failure, not wait forever
                result = {"ok": False, "error": {"code": "SCAN_FAILED", "message": str(error) or type(error).__name__}}
            progress.finish()
            job["result"] = result

        threading.Thread(target=work, name=f"scan-{scan_id[:8]}", daemon=True).start()
        return scan_id

    def read(self, scan_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(scan_id)
        if job is None:
            return {"ok": False, "error": {"code": "SCAN_UNKNOWN", "message": "this scan is no longer kept; scan again"}}
        result = job["result"]
        return {"ok": True, "state": "running" if result is None else "done", "steps": job["progress"].snapshot(), "result": result}
