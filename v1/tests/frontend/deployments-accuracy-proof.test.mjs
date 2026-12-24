// Accuracy tab: the checks of each real node failure, grouped for the "model predicted vs Kubernetes showed" view.
// Run with: node --test tests/frontend/deployments-accuracy-proof.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const script = readFileSync(
    new URL("../../app/static/js/components/deployments_academic_widget.js", import.meta.url), "utf8");
const window = {};
vm.runInNewContext(script, { window, document: {}, console });
const { failureCases } = window.DeploymentsAcademicWidget;

const check = (node, service, predicted, observed) => ({
    failed_nodes: [node], service, predicted_available: predicted, observed_available: observed,
});

test("checks are grouped per failed node, nodes and services in order", () => {
    const cases = failureCases([
        check("w2", "ratings", false, false), check("w1", "reviews", false, false),
        check("w2", "details", false, false), check("w1", "details", true, true),
    ]);
    assert.deepEqual([...cases.map((c) => c.node)], ["w1", "w2"]);
    assert.deepEqual([...cases[1].checks.map((c) => c.service)], ["details", "ratings"]);
});

test("no checks give no cases", () => {
    assert.equal(failureCases([]).length, 0);
    assert.equal(failureCases(undefined).length, 0);
});

// ---- the panel's input: the live mapping check plus this cluster's recorded failures ----------------------------

const plain = (value) => JSON.parse(JSON.stringify(value));
const groundTruth = {
    ground_truth_source: "live", namespace: "shop", pods_evaluated: 3,
    counts: { service_pod: { correct: 3, compared: 3 }, pod_node: { correct: 3, compared: 3 }, owner: { correct: 3, compared: 3 } },
};

test("the live check and this cluster's recorded failures become the panel's evaluation", () => {
    const recorded = {
        connected: true,
        accuracy: { experimentsCompared: 2, matched: 1 },
        experiments: [
            { failedNode: "w1", predictedDown: ["db"], observedDown: ["db"] },
            { failedNode: "w2", predictedDown: [], observedDown: ["cache"] },
            { failedNode: "w3", predictedDown: null, observedDown: ["web"] },   // not comparable: not a case
        ],
    };
    const ev = plain(window.DeploymentsAcademicWidget.liveEvaluation(groundTruth, recorded));
    assert.deepEqual(ev.counts.exposure, { correct: 1, compared: 2 });
    assert.equal(ev.failure_experiments, 2);
    assert.deepEqual(ev.exposure_checks.map((c) => [c.failed_nodes[0], c.service, c.predicted_available, c.observed_available]),
        [["w1", "db", false, false], ["w2", "cache", true, false]]);
    assert.deepEqual(ev.exposure_confusion, { down_predicted_down: 1, down_predicted_up: 1, up_predicted_up: 0, up_predicted_down: 0 });
});

test("with no recorded failure, or another cluster's records, outages are not measured (never 100%)", () => {
    for (const recorded of [null, { connected: false, experiments: [{ failedNode: "w1", predictedDown: [], observedDown: [] }] },
        { connected: true, accuracy: { experimentsCompared: 0, matched: 0 }, experiments: [] }]) {
        const ev = plain(window.DeploymentsAcademicWidget.liveEvaluation(groundTruth, recorded));
        assert.equal(ev.counts.exposure, undefined);
        assert.equal(ev.failure_experiments, 0);
        assert.deepEqual(ev.exposure_checks, []);
    }
});

test("the panel reads the connected cluster, never the stored recordings", () => {
    assert.ok(script.includes("/api/deployments/benchmarks/ground-truth"));
    assert.ok(!script.includes("recordings=") && !/bookinfo/i.test(script));
});

test("a run that stopped several workers is one case naming all of them, and repeated runs are never merged", () => {
    const row = (id, failedNode, down) => ({ id, failedNode, predictedDown: down, observedDown: down });
    const recorded = { connected: true, accuracy: { experimentsCompared: 3, matched: 3 }, experiments: [
        row("r1", "desktop-worker+desktop-worker2", ["productpage", "ratings"]),
        row("r2", "desktop-worker+desktop-worker2+desktop-worker3", ["details", "ratings"]),
        row("r3", "desktop-worker+desktop-worker2+desktop-worker3", ["details", "ratings"]),
    ] };
    const ev = plain(window.DeploymentsAcademicWidget.liveEvaluation(groundTruth, recorded));
    const cases = plain(window.DeploymentsAcademicWidget.failureCases(ev.exposure_checks));
    assert.equal(cases.length, 3);
    assert.deepEqual(cases.map((c) => c.node), ["desktop-worker, desktop-worker2",
        "desktop-worker, desktop-worker2, desktop-worker3", "desktop-worker, desktop-worker2, desktop-worker3"]);
    cases.forEach((c) => assert.equal(new Set(c.checks.map((x) => x.service)).size, c.checks.length));   // no service twice
});
