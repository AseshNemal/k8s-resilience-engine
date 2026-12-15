"""Workflows kept in one JSON file in the backend's data volume, so they survive a restart.

Writes replace the file atomically and keep it private (0600 in a 0700 directory). An unreadable file is
an error, never an empty list: silently starting over would lose what a person declared.
"""

import json
import os
import tempfile
import threading

from extension_v2.engine.workflow_discovery.model import Workflow

MAX_WORKFLOWS = 500


class StoreError(Exception):
    pass


class WorkflowStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()

    def all(self) -> list[Workflow]:
        with self._lock:
            return self._read()

    def add(self, make) -> Workflow:
        """``make(existing)`` builds the new workflow from the current list, under the lock."""
        with self._lock:
            workflows = self._read()
            if len(workflows) >= MAX_WORKFLOWS:
                raise StoreError(f"at most {MAX_WORKFLOWS} workflows can be kept")
            workflow = make(workflows)
            self._write([*workflows, workflow])
            return workflow

    def remove(self, workflow_id: str) -> bool:
        with self._lock:
            workflows = self._read()
            kept = [w for w in workflows if w.id != workflow_id]
            if len(kept) == len(workflows):
                return False
            self._write(kept)
            return True

    def _read(self) -> list[Workflow]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                return [Workflow.from_dict(item) for item in json.load(handle)["workflows"]]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise StoreError("the saved workflows could not be read") from error

    def _write(self, workflows: list[Workflow]) -> None:
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, mode=0o700, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".workflows-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"workflows": [w.to_dict() for w in workflows]}, handle, indent=1)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except BaseException:
            os.unlink(temporary)
            raise
