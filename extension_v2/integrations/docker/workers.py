"""Stop and start the connected cluster's workers through the worker agent.

A container counts as a worker only when its name and its machine id both equal what the cluster's own API
reports for that node. A cluster elsewhere that happens to use the same node names never matches.
"""

import httpx

from extension_v2.integrations.status import ErrorCode, IntegrationError


class Workers:
    def __init__(self, socket: str | None) -> None:
        self._socket = socket

    def _send(self, method: str, path: str) -> object:
        if not self._socket:
            raise IntegrationError(ErrorCode.WORKERS_UNREACHABLE, "workers can be stopped only inside Docker Desktop")
        try:
            with httpx.Client(transport=httpx.HTTPTransport(uds=self._socket), base_url="http://agent", timeout=40) as http:
                answer = http.request(method, path)
        except httpx.TransportError as error:
            raise IntegrationError(ErrorCode.WORKERS_UNREACHABLE, f"the worker agent cannot be reached ({type(error).__name__})") from None
        if answer.status_code != 200:
            raise IntegrationError(ErrorCode.WORKERS_UNREACHABLE, f"the worker agent answered HTTP {answer.status_code}")
        return answer.json()

    def containers(self) -> list[dict]:
        return self._send("GET", "/workers")

    def usage(self) -> list[dict]:
        return self._send("GET", "/usage")

    def stop(self, name: str) -> None:
        self._send("POST", f"/workers/{name}/stop")

    def start(self, name: str) -> None:
        self._send("POST", f"/workers/{name}/start")

    def of_cluster(self, machine_ids: dict[str, str]) -> dict[str, bool]:
        """Worker name → is its container running, for the workers proven to belong to this cluster."""
        return {c["name"]: c["running"] for c in self.containers() if c["machineId"] and machine_ids.get(c["name"]) == c["machineId"]}
