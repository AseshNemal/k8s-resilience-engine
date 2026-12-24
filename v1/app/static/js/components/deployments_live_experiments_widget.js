/**
 * Experiments tab, all from the CONNECTED cluster:
 * - a player of the node failures recorded on this cluster (GET /api/recommendations/cluster-experiments): for each
 *   stopped worker, the services the model predicted down next to the services measured down, without and with the
 *   applied change; the "All results" table under Show details;
 * - the eight disruption scenarios simulated on its real topology (GET /api/deployments/chaos/benchmarks).
 * Nothing stored with the app is shown. With no recorded failure the player says so.
 * Component: Component 2 - Deployment Topology Modeling
 */
window.DeploymentsLiveExperimentsWidget = (function () {
    "use strict";

    const api = () => window.ResilienceApi || { fetchJson: (url) => fetch(url).then((r) => r.json()) };

    // The two conditions of a recorded failure: the cluster as it was (baseline, or a watched failure) and with the
    // approved change applied. The data-config values of the page's toggle are kept.
    const CONFIGS = ["A-no-rule", "B-spread"];
    const CONFIG_LABELS = { "A-no-rule": "Without the change", "B-spread": "With the change" };
    const PLAY_MS = 2600;

    const pct = (v) => (v == null ? "n/a" : `${(v * 100).toFixed(1)}%`);

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    const shortNodeName = (node) => String(node).replace(/^.*-(worker\d*|control-plane)$/, "$1");
    const configOf = (row) => (row.withChange ? "B-spread" : "A-no-rule");

    // Recorded failures of the connected cluster, one experiment per stopped worker, its runs per condition.
    function experimentList(rows) {
        const byNode = new Map();
        (rows || []).forEach((row) => {
            if (!row.failedNode) return;
            if (!byNode.has(row.failedNode)) byNode.set(row.failedNode, { id: row.failedNode, name: `${shortNodeName(row.failedNode)} stopped`, configs: {} });
            const exp = byNode.get(row.failedNode);
            (exp.configs[configOf(row)] = exp.configs[configOf(row)] || []).push(row);
        });
        byNode.forEach((exp) => Object.values(exp.configs).forEach((runs) => runs.sort((a, b) => String(a.at).localeCompare(String(b.at)))));
        return [...byNode.values()].sort((a, b) => a.id.localeCompare(b.id));
    }

    // One condition's runs summarised for a dot or a table cell: every compared run matched, one did not, or unknown.
    function cellVerdict(runs) {
        const compared = (runs || []).filter((r) => r.match != null);
        if (!runs || !runs.length) return { variant: "muted", text: "not run" };
        if (!compared.length) return { variant: "muted", text: `${runs.length} run(s), not comparable` };
        const matched = compared.filter((r) => r.match).length;
        return matched === compared.length
            ? { variant: "success", text: `prediction came true in ${matched}/${compared.length}` }
            : { variant: "danger", text: `prediction wrong in ${compared.length - matched}/${compared.length}` };
    }

    function downChips(title, services) {
        const box = el("div", "xp-snap");
        box.appendChild(el("span", "xp-snap__title", title));
        const pods = el("div", "xp-node__pods");
        if (services == null) pods.appendChild(el("span", "xp-node__empty", "unknown"));
        else if (!services.length) pods.appendChild(el("span", "xp-node__empty", "nothing went down"));
        else services.forEach((svc) => pods.appendChild(el("span", "xp-pod", `💥 ${svc}`)));
        box.appendChild(pods);
        return box;
    }

    function runVerdict(run) {
        const parts = [];
        if (run.match === true) parts.push({ tone: "ok", text: "✅ The prediction came true" });
        else if (run.match === false) parts.push({ tone: "danger", text: "❌ The prediction was wrong" });
        else parts.push({ tone: "muted", text: (run.reasons || [])[0] || "Not comparable" });
        if (run.recoveryVerified === true) parts.push({ tone: "ok", text: "🔁 Recovery verified" });
        else if (run.recoveryVerified === false) parts.push({ tone: "warn", text: "⏳ Recovery not verified" });
        if (run.workflowHeld === true) parts.push({ tone: "ok", text: "Workflow held" });
        else if (run.workflowHeld === false) parts.push({ tone: "danger", text: "Workflow lost" });
        return parts;
    }

    function metricTile(label, value, foot) {
        const tile = el("div", "xp-metric");
        tile.append(el("span", "xp-metric__label", label), el("span", "xp-metric__value", value), el("span", "xp-metric__foot", foot));
        return tile;
    }

    const player = { experiments: [], experiment: null, config: "A-no-rule", run: 0, timer: null };

    function currentRuns() {
        return (player.experiment && player.experiment.configs[player.config]) || [];
    }

    function paintPlayer() {
        const root = document.querySelector("#tab-live-experiments [data-role='xp']");
        if (!root || !player.experiment) return;
        root.querySelectorAll(".xp-item").forEach((b) => {
            const on = b.dataset.scenario === player.experiment.id;
            b.classList.toggle("is-active", on);
            b.setAttribute("aria-pressed", String(on));
        });
        root.querySelectorAll("[data-config]").forEach((b) => {
            const on = b.dataset.config === player.config;
            b.classList.toggle("is-active", on);
            b.setAttribute("aria-pressed", String(on));
        });
        const runs = currentRuns();
        const chosen = Math.min(player.run, Math.max(runs.length - 1, 0));
        root.querySelector("[data-role='xp-runs']").replaceChildren(...runs.map((r, i) => {
            const btn = el("button", `xp-run${i === chosen ? " is-active" : ""}${r.match === false ? " xp-run--danger" : ""}`, `Run ${i + 1}`);
            btn.type = "button";
            btn.title = r.at || "";
            btn.addEventListener("click", () => { stopPlayer(); player.run = i; paintPlayer(); });
            return btn;
        }));
        root.querySelector("[data-role='xp-title']").textContent = `🛑 ${player.experiment.name} · ${CONFIG_LABELS[player.config]}`;
        const run = runs[chosen];
        const before = root.querySelector("[data-role='xp-before']");
        const after = root.querySelector("[data-role='xp-after']");
        const action = root.querySelector("[data-role='xp-action']");
        const verdict = root.querySelector("[data-role='xp-verdict']");
        const metrics = root.querySelector("[data-role='xp-metrics']");
        if (!run) {
            before.replaceChildren();
            after.replaceChildren();
            action.replaceChildren(el("span", "xp-action__text", "Not run on this cluster"));
            verdict.replaceChildren();
            if (metrics) metrics.replaceChildren();
            return;
        }
        before.replaceChildren(downChips("Model predicted down", run.predictedDown));
        after.replaceChildren(downChips("Measured down", run.observedDown));
        action.replaceChildren(el("span", "xp-action__arrow", "➜"), el("code", "xp-action__text", `${shortNodeName(run.failedNode)} stopped`));
        verdict.replaceChildren(...runVerdict(run).map((part) => el("span", `xp-verdict xp-verdict--${part.tone}`, part.text)));
        if (metrics) {
            metrics.replaceChildren(
                metricTile("Source", run.source === "watched-failure" ? "Watched failure" : "Validation run", run.at || ""),
                metricTile("Status", String(run.status || "unknown"), run.namespace ? `namespace ${run.namespace}` : ""),
                metricTile("Duration", run.durationS == null ? "n/a" : `${Math.round(run.durationS)} s`, "stop to recovery"),
            );
        }
    }

    function selectExperiment(experiment) {
        player.experiment = experiment;
        player.run = 0;
        paintPlayer();
    }

    function stopPlayer() {
        if (player.timer) clearInterval(player.timer);
        player.timer = null;
        const btn = document.querySelector("#tab-live-experiments [data-role='xp-play']");
        if (btn) btn.textContent = "▶ Play all";
    }

    function togglePlay() {
        if (player.timer) { stopPlayer(); return; }
        if (!player.experiments.length) return;
        let i = 0;
        selectExperiment(player.experiments[0]);
        document.querySelector("#tab-live-experiments [data-role='xp-play']").textContent = "■ Stop";
        player.timer = setInterval(() => {
            i++;
            if (i >= player.experiments.length) { stopPlayer(); return; }
            selectExperiment(player.experiments[i]);
        }, PLAY_MS);
    }

    function renderEmpty(root, message) {
        root.querySelector("[data-role='xp-list']").replaceChildren();
        root.querySelector("[data-role='xp-runs']").replaceChildren();
        root.querySelector("[data-role='xp-title']").textContent = message;
        // The card above already says why nothing is recorded; a player with nothing to play is hidden, not left clickable.
        root.hidden = true;
        ["xp-before", "xp-after", "xp-action", "xp-verdict", "xp-metrics"].forEach((role) => root.querySelector(`[data-role='${role}']`)?.replaceChildren());
    }

    function renderPlayer(rows) {
        const root = document.querySelector("#tab-live-experiments [data-role='xp']");
        if (!root) return;
        stopPlayer();
        player.experiments = experimentList(rows);
        if (!player.experiments.length) {
            renderEmpty(root, "No node failure has been recorded on this cluster yet.");
            return;
        }
        root.hidden = false;
        root.querySelector("[data-role='xp-list']").replaceChildren(...player.experiments.map((exp) => {
            const btn = el("button", "xp-item");
            btn.type = "button";
            btn.dataset.scenario = exp.id;
            btn.append(el("span", "xp-item__icon", "🛑"), el("span", "xp-item__name", exp.name));
            const dots = el("span", "xp-item__dots");
            CONFIGS.forEach((cfg) => {
                const v = cellVerdict(exp.configs[cfg]);
                const dot = el("span", `xp-dot xp-dot--${v.variant}`);
                dot.title = `${CONFIG_LABELS[cfg]}: ${v.text}`;
                dots.appendChild(dot);
            });
            btn.appendChild(dots);
            btn.addEventListener("click", () => { stopPlayer(); selectExperiment(exp); });
            return btn;
        }));
        selectExperiment(player.experiments.find((e) => e.id === player.experiment?.id) || player.experiments[0]);
    }

    function renderTable(tbody, rows) {
        if (!tbody) return;
        const experiments = experimentList(rows);
        if (!experiments.length) {
            const tr = el("tr");
            const td = el("td", null, "No node failure has been recorded on this cluster yet.");
            td.colSpan = 3;
            tr.appendChild(td);
            tbody.replaceChildren(tr);
            return;
        }
        tbody.replaceChildren(...experiments.map((exp) => {
            const tr = el("tr");
            tr.appendChild(el("td", null, exp.name));
            CONFIGS.forEach((cfg) => {
                const v = cellVerdict(exp.configs[cfg]);
                const td = el("td");
                td.appendChild(el("span", `status-badge status-badge--${v.variant}`, v.text));
                tr.appendChild(td);
            });
            return tr;
        }));
    }

    function initPlayer() {
        const root = document.querySelector("#tab-live-experiments [data-role='xp']");
        if (!root) return;
        root.querySelectorAll("[data-config]").forEach((b) => b.addEventListener("click", () => {
            stopPlayer();
            player.config = b.dataset.config;
            player.run = 0;
            paintPlayer();
        }));
        root.querySelector("[data-role='xp-play']").addEventListener("click", togglePlay);
    }

    // This cluster's recorded failures only: a record of another (or no identifiable) cluster is never shown here.
    async function load() {
        const root = document.querySelector("#tab-live-experiments [data-role='xp']");
        try {
            const body = await api().fetchJson("/api/recommendations/cluster-experiments");
            const rows = body && body.connected ? body.experiments || [] : [];
            if (body && !body.connected && root) {
                renderEmpty(root, "No cluster is connected, so no recorded failure is shown.");
            } else {
                renderPlayer(rows);
            }
            renderTable(document.querySelector("#tab-live-experiments [data-role='live-exp-table-body']"), rows);
        } catch (err) {
            if (root) renderEmpty(root, "The recorded failures could not be read.");
            throw err;
        }
    }

    // ---------------------------------------------------------------------------------------------------------
    // Simulation on the connected cluster
    //
    // Runs the eight disruption scenarios (GET /api/deployments/chaos/benchmarks) on the real
    // topology of one namespace of the connected cluster. It is a prediction by a fixed rule, not an
    // observation, and nothing in the cluster changes. The response is shown as live only when the server
    // says its topology was live; anything else is refused, never relabelled.
    // ---------------------------------------------------------------------------------------------------------

    const OUTCOME_VARIANT = { COMPLETED: "success", FAILED: "danger", ABORTED: "danger" };
    let simulationInFlight = false;
    let simulationRerun = false;


    function simulationParts() {
        const root = document.getElementById("tab-live-experiments");
        if (!root) return null;
        return {
            select: root.querySelector("[data-role='live-sim-namespace']"),
            run: root.querySelector("[data-role='live-sim-run']"),
            status: root.querySelector("[data-role='live-sim-status']"),
            results: root.querySelector("[data-role='live-sim-results']"),
            body: root.querySelector("[data-role='live-sim-body']"),
        };
    }

    function setSimulationStatus(parts, message, isError) {
        parts.status.textContent = message;
        parts.status.style.color = isError ? "var(--color-danger)" : "var(--color-text-muted)";
    }

    // The namespace with the most services is the default: it is the one most likely to be the workload.
    function chooseNamespace(rows) {
        let best = null;
        rows.forEach((row) => {
            const count = (row.graph?.services || []).length;
            if (count > 0 && (!best || count > best.count)) best = { name: row.namespace, count };
        });
        return best ? best.name : null;
    }

    // A transition record is one pair of nodes and the number of pods that moved between them, so the pods that
    // moved are the sum of pod_count; the number of records would count three pods moving between the same two
    // nodes as one. A record without a usable count adds nothing.
    function podsMoved(transitions) {
        return (transitions || []).reduce((total, record) => {
            const count = Number(record?.pod_count);
            return total + (Number.isFinite(count) && count > 0 ? count : 0);
        }, 0);
    }

    function renderSimulationRows(parts, payload) {
        parts.body.replaceChildren();
        const results = payload.scenario_results || [];
        results.forEach((result) => {
            const row = el("tr");
            row.appendChild(el("td", null, String(result.scenario_name || result.scenario_id).replace(" (live topology)", "")));
            const outcome = el("td");
            outcome.appendChild(el("span", `status-badge status-badge--${OUTCOME_VARIANT[result.status] || "muted"}`, result.status));
            if (result.error_message) {
                const reason = el("div", null, result.error_message);
                reason.style.fontSize = "12px";
                outcome.appendChild(reason);
            }
            row.appendChild(outcome);
            row.appendChild(el("td", null, pct(result.d_rate)));
            const exposure = el("td");
            if (result.delta_e_rate == null) {
                exposure.textContent = "n/a";
            } else {
                const sign = result.delta_e_rate > 0 ? "+" : "";
                exposure.appendChild(el("span", `status-badge status-badge--${result.delta_e_rate > 0 ? "danger" : "muted"}`,
                    `${sign}${(result.delta_e_rate * 100).toFixed(1)}%`));
            }
            row.appendChild(exposure);
            row.appendChild(el("td", null, (result.drifted_services || []).join(", ") || "none"));
            row.appendChild(el("td", null, String(podsMoved(result.transitions))));
            parts.body.appendChild(row);
        });
        parts.results.hidden = results.length === 0;
    }

    async function runSimulation() {
        const parts = simulationParts();
        if (!parts?.select?.value) return;
        if (simulationInFlight) {
            // A change made while a run is under way is run straight after it, never alongside it.
            simulationRerun = true;
            return;
        }
        simulationInFlight = true;
        parts.run.disabled = true;
        parts.results.hidden = true;
        const namespace = parts.select.value;
        setSimulationStatus(parts, `Simulating on namespace ${namespace}…`, false);
        try {
            const payload = await api().fetchJson(
                `/api/deployments/chaos/benchmarks?namespace=${encodeURIComponent(namespace)}`
            );
            const metrics = payload.aggregate_metrics || {};
            if (metrics.topology_source !== "live") {
                setSimulationStatus(parts, "The server did not report a live topology, so these results are not shown as your cluster's.", true);
                return;
            }
            renderSimulationRows(parts, payload);
            const total = Math.round(metrics.total_scenarios || 0);
            const done = Math.round(metrics.completed_count || 0);
            setSimulationStatus(
                parts,
                `Namespace ${namespace}: ${done} of ${total} scenarios completed · mean D_rate ${pct(metrics.mean_d_rate)} · ` +
                `max ${pct(metrics.max_d_rate)}. Simulated on the cluster's real topology; not experimental evidence.`,
                false
            );
        } catch (error) {
            // The server's own message names the cause: no cluster connected, no workloads in this namespace, ...
            const hint = error?.code === "TOPOLOGY_HAS_NO_WORKLOADS" ? " Choose another namespace." : "";
            setSimulationStatus(parts, `Could not simulate: ${error.message || "request failed"}.${hint}`, true);
        } finally {
            simulationInFlight = false;
            parts.run.disabled = !parts.select.value;
            if (simulationRerun) {
                simulationRerun = false;
                void runSimulation();
            }
        }
    }

    async function loadSimulationNamespaces() {
        const parts = simulationParts();
        if (!parts?.select) return;
        try {
            const overview = await api().fetchJson("/api/deployments/discovery/all");
            const rows = overview.namespaces || [];
            parts.select.replaceChildren();
            rows.forEach((row) => {
                const option = document.createElement("option");
                option.value = row.namespace;
                option.textContent = `${row.namespace} · ${(row.graph?.services || []).length} services`;
                parts.select.appendChild(option);
            });
            const chosen = chooseNamespace(rows);
            if (!rows.length || !chosen) {
                parts.select.replaceChildren();
                const none = document.createElement("option");
                none.value = "";
                none.textContent = "No namespace with workloads";
                parts.select.appendChild(none);
                parts.select.disabled = true;
                parts.run.disabled = true;
                setSimulationStatus(parts, "The connected cluster has no namespace with workloads to simulate.", false);
                return;
            }
            parts.select.value = chosen;
            parts.select.disabled = false;
            parts.run.disabled = false;
            setSimulationStatus(parts, "", false);
            await runSimulation();
        } catch (error) {
            parts.select.replaceChildren();
            const failed = document.createElement("option");
            failed.value = "";
            failed.textContent = "Cluster not available";
            parts.select.appendChild(failed);
            parts.select.disabled = true;
            parts.run.disabled = true;
            setSimulationStatus(parts, `Could not read the cluster: ${error.message || "request failed"}.`, true);
        }
    }

    function initSimulation() {
        const parts = simulationParts();
        if (!parts?.select || !parts.run) return;
        parts.run.addEventListener("click", runSimulation);
        parts.select.addEventListener("change", runSimulation);
        const start = () => {
            loadSimulationNamespaces().catch((err) => console.warn("Failed to start the cluster simulation:", err));
        };
        // The card sits under Show details; reading every namespace of the cluster waits until it is opened,
        // so it does not slow the page's own first load.
        const details = parts.select.closest("details");
        if (!details || details.open) {
            start();
            return;
        }
        details.addEventListener("toggle", function once() {
            if (!details.open) return;
            details.removeEventListener("toggle", once);
            start();
        });
    }

    function init() {
        initPlayer();
        load().catch((err) => console.warn("Failed to load the recorded failures:", err));
        initSimulation();
    }

    return {
        init: init, load: load, experimentList: experimentList, cellVerdict: cellVerdict, runVerdict: runVerdict,
        runSimulation: runSimulation, loadSimulationNamespaces: loadSimulationNamespaces,
    };
})();
