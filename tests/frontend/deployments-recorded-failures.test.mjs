// Experiments tab: the player of the node failures recorded on the CONNECTED cluster
// (GET /api/recommendations/cluster-experiments). Run with: node --test tests/frontend/
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const script = readFileSync(
    new URL("../../app/static/js/components/deployments_live_experiments_widget.js", import.meta.url), "utf8");
const window = {};
vm.runInNewContext(script, { window, document: {}, console, encodeURIComponent, Math, String, Object, JSON });
const widget = window.DeploymentsLiveExperimentsWidget;
const plain = (value) => JSON.parse(JSON.stringify(value));

const row = (failedNode, withChange, match, extra = {}) => ({
    source: "validation-run", failedNode, withChange, match, at: extra.at || "2026-11-19T10:00:00Z",
    predictedDown: ["db"], observedDown: match === false ? [] : ["db"], recoveryVerified: true, ...extra,
});

test("one experiment per stopped worker, its runs split by without and with the change, oldest first", () => {
    const list = plain(widget.experimentList([
        row("kind-worker2", false, true, { at: "2026-11-19T11:00:00Z" }),
        row("kind-worker", true, true),
        row("kind-worker", false, true, { at: "2026-11-19T12:00:00Z" }),
        row("kind-worker", false, false, { at: "2026-11-19T09:00:00Z" }),
    ]));
    assert.deepEqual(list.map((e) => [e.id, e.name]), [["kind-worker", "worker stopped"], ["kind-worker2", "worker2 stopped"]]);
    assert.deepEqual(list[0].configs["A-no-rule"].map((r) => r.at), ["2026-11-19T09:00:00Z", "2026-11-19T12:00:00Z"]);
    assert.equal(list[0].configs["B-spread"].length, 1);
});

test("a watched failure (no change applied) counts as the cluster as it was", () => {
    const [exp] = plain(widget.experimentList([row("w1", null, true, { source: "watched-failure" })]));
    assert.equal(exp.configs["A-no-rule"].length, 1);
    assert.equal(exp.configs["B-spread"], undefined);
});

test("a cell is green only when every compared prediction came true, and unknown is never green", () => {
    const verdict = (runs) => plain(widget.cellVerdict(runs));
    assert.equal(verdict([row("w", false, true), row("w", false, true)]).variant, "success");
    assert.equal(verdict([row("w", false, true), row("w", false, false)]).variant, "danger");
    assert.equal(verdict([row("w", false, null)]).variant, "muted");
    assert.equal(verdict(undefined).text, "not run");
});

test("a run's verdict states the comparison, the recovery and the workflow, and never invents a match", () => {
    const tones = (r) => plain(widget.runVerdict(r)).map((p) => p.text);
    assert.deepEqual(tones(row("w", false, true, { workflowHeld: true })),
        ["✅ The prediction came true", "🔁 Recovery verified", "Workflow held"]);
    assert.deepEqual(tones(row("w", false, null, { recoveryVerified: false, reasons: ["More than one worker failed."] })),
        ["More than one worker failed.", "⏳ Recovery not verified"]);
});

test("the player reads this cluster's records and nothing stored with the app", () => {
    assert.ok(script.includes("/api/recommendations/cluster-experiments"));
    assert.ok(!/benchmarks\/live-experiments|standin|bookinfo/i.test(script));
});
