/*
 * Backend requests from the page, in a browser or inside Docker Desktop.
 *
 * In Docker Desktop the backend listens on a Unix socket, reached through the SDK object the host
 * injects (window.ddClient). Elsewhere it is the page's own origin, reached with fetch.
 * Both resolve to { ok, data } or { ok: false, error }; they never throw.
 */
(function () {
  const service = window.ddClient && window.ddClient.extension && window.ddClient.extension.vm
    ? window.ddClient.extension.vm.service
    : null;

  async function request(method, path, body) {
    try {
      if (service) {
        return { ok: true, data: await service.request({ url: path, method, headers: {}, data: body }) };
      }
      const headers = { Accept: "application/json" };
      if (body !== undefined) headers["Content-Type"] = "application/json";
      const response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
      if (!response.ok) return { ok: false, error: `HTTP ${response.status}` };
      return { ok: true, data: await response.json() };
    } catch (error) {
      return { ok: false, error: String((error && error.message) || error) };
    }
  }

  window.api = {
    get: (path) => request("GET", path),
    post: (path, body) => request("POST", path, body),
  };
})();
