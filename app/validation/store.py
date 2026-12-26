"""Experiments in one JSON file in the data volume: what was in the cluster before a change must survive a
restart, or Reset could not put it back. Beside them, the Services the user keeps as a single copy. Written atomically; an unreadable file is an error, never empty."""

import json
import os
import tempfile

KEEP_PER_APPLICATION = 20


class ExperimentStoreError(Exception):
    pass


class ExperimentStore:
    """Not locked: ``Experiments`` calls it under its own lock."""

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> tuple[list[dict], list[dict]]:
        """The experiments, and one ``{clusterUid, namespace, service}`` per single-copy Service."""
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            return list(data["experiments"]), list(data.get("singleCopies", []))
        except FileNotFoundError:
            return [], []
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ExperimentStoreError("the saved experiments could not be read") from error

    def save(self, experiments: list[dict], single_copies: list[dict]) -> None:
        directory = os.path.dirname(self.path) or "."
        temporary = None
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".experiments-")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"experiments": experiments, "singleCopies": single_copies}, handle)
            os.replace(temporary, self.path)
        except OSError as error:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
            raise ExperimentStoreError("the experiment could not be saved") from error
