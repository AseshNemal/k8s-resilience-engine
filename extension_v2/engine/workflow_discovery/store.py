"""Workflows, and the observed suggestions a person rejected, kept in one JSON file in the backend's data
volume, so they survive a restart. A rejection is keyed by cluster, application, entry service and
operation: the same group found again in later traces stays rejected until it is restored.

Writes replace the file atomically and keep it private (0600 in a 0700 directory). An unreadable file is
an error, never an empty list: silently starting over would lose what a person declared.
"""

import json
import os
import tempfile
import threading

from extension_v2.engine.workflow_discovery.model import Workflow

MAX_WORKFLOWS = 500
MAX_REJECTED = 500


class StoreError(Exception):
    pass


class WorkflowStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()

    def all(self) -> list[Workflow]:
        with self._lock:
            return self._read()[0]

    def add(self, make) -> Workflow:
        """``make(existing)`` builds the new workflow from the current list, under the lock."""
        with self._lock:
            workflows, rejected = self._read()
            if len(workflows) >= MAX_WORKFLOWS:
                raise StoreError(f"at most {MAX_WORKFLOWS} workflows can be kept")
            workflow = make(workflows)
            self._write([*workflows, workflow], rejected)
            return workflow

    def replace(self, workflow_id: str, make) -> Workflow:
        """``make(existing)`` builds the revised workflow from the current list, under the lock; it keeps its place."""
        with self._lock:
            workflows, rejected = self._read()
            workflow = make(workflows)
            self._write([workflow if w.id == workflow_id else w for w in workflows], rejected)
            return workflow

    def remove(self, workflow_id: str, guard=None) -> bool:
        """``guard(existing)`` may raise to refuse the removal, under the lock."""
        with self._lock:
            workflows, rejected = self._read()
            if guard:
                guard(workflows)
            kept = [w for w in workflows if w.id != workflow_id]
            if len(kept) == len(workflows):
                return False
            self._write(kept, rejected)
            return True

    def rejected(self, cluster_uid: str) -> set[tuple[str, str, str]]:
        """``(namespace, entry service, operation)`` of the suggestions rejected on this cluster."""
        with self._lock:
            return {(r["namespace"], r["entryService"], r["operation"]) for r in self._read()[1]
                    if r["clusterUid"] == cluster_uid}

    def set_rejected(self, cluster_uid: str, key: tuple[str, str, str], rejected: bool, now: str) -> None:
        with self._lock:
            workflows, entries = self._read()
            same = lambda r: (r["clusterUid"], r["namespace"], r["entryService"], r["operation"]) == (cluster_uid, *key)
            kept = [r for r in entries if not same(r)]
            if rejected:
                if len(kept) >= MAX_REJECTED:
                    raise StoreError(f"at most {MAX_REJECTED} suggestions can be rejected")
                namespace, entry, operation = key
                kept.append({"clusterUid": cluster_uid, "namespace": namespace, "entryService": entry,
                             "operation": operation, "rejectedAt": now})
            self._write(workflows, kept)

    def _read(self) -> tuple[list[Workflow], list[dict]]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            rejected = [dict(r) for r in data.get("rejected", [])]
            if not all({"clusterUid", "namespace", "entryService", "operation"} <= r.keys() for r in rejected):
                raise ValueError("a rejected suggestion is incomplete")
            return [Workflow.from_dict(item) for item in data["workflows"]], rejected
        except FileNotFoundError:
            return [], []
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise StoreError("the saved workflows could not be read") from error

    def _write(self, workflows: list[Workflow], rejected: list[dict]) -> None:
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, mode=0o700, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".workflows-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"workflows": [w.to_dict() for w in workflows], "rejected": rejected}, handle, indent=1)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except BaseException:
            os.unlink(temporary)
            raise
