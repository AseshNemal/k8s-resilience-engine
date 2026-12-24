"""Guard unrelated component files while allowing the explicitly requested integration work.

The branch under test is compared with where it left ``main`` (the merge base), plus whatever is changed or untracked in the working
tree, so the guard holds before and after a commit. Component 3's evaluator and Component 2's discovery are CALLED by Member 4
(``application/live_analyser.py``). The 2026-11-16 recovery request authorizes changes
across components for deployment-only prediction and hybrid workflow management.
It reads the repository's git state only.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Other members' engine components, their API routers, pages (template, script, style) and the contracts everyone shares.
PROTECTED = (
    "app/engine/workflow_dependency_modeling/",
    "app/engine/deployment_topology_modeling/",
    "app/engine/failure_impact_prediction/",
    "app/api/workflows.py", "app/api/deployments.py", "app/api/failure_impacts.py",
    "app/templates/components/workflows.html", "app/templates/components/deployments", "app/templates/components/failure_impacts.html",
    "app/static/js/components/workflows.js", "app/static/js/components/deployments", "app/static/js/components/failure_impacts.js",
    "app/static/js/workflow-discovery-poller.js",
    "app/static/css/pages/workflows.css", "app/static/css/pages/deployments", "app/static/css/pages/failure_impacts.css",
    "app/shared/schemas/",
    "app/main.py",
)

# Exact integration files authorized by the recovery/hybrid-dashboard request;
# unrelated files remain guarded. Keep the service-interface assertion below.
AUTHORIZED_INTEGRATION_PATHS = {
    # The production workflow evidence policy explicitly covers Member 1 provenance and Member 3 runtime inputs.
    "app/engine/workflow_dependency_modeling/operational_evidence.py",
    "app/engine/failure_impact_prediction/runtime_provider.py",
    # Production-readiness request explicitly authorizes shared probe transport hardening across components.
    "app/engine/workflow_dependency_modeling/workflow_probe_runner.py",
    "app/api/failure_impacts.py", "app/api/workflows.py",
    "app/engine/failure_impact_prediction/deployment_impact.py",
    "app/engine/failure_impact_prediction/service.py",
    # Member 3's own whole-cluster overview (the Failure impact page's single read) and its page styles.
    "app/engine/failure_impact_prediction/overview.py", "app/engine/failure_impact_prediction/workflow_basis.py",
    "app/static/css/pages/failure_impacts.css",
    # The probe entry point is a Service that selects the application's pods; discovery must leave it out of the topology (two one-line filters).
    "app/engine/deployment_topology_modeling/discovery.py", "app/engine/deployment_topology_modeling/live_state/ownership_resolver.py",
    "app/engine/workflow_dependency_modeling/management.py",
    "app/engine/workflow_dependency_modeling/service.py",
    # New files of the same authorized hybrid-workflow work: service.py (above) imports test_discovery, which imports the
    # evidence schema. They are named exactly; nothing else under either directory is opened.
    "app/engine/workflow_dependency_modeling/test_discovery.py",
    "app/shared/schemas/workflow_test_evidence.py",
    "app/shared/schemas/failure_impact.py", "app/shared/schemas/workflow_management.py",
    "app/static/js/components/failure_impacts.js",
    "app/templates/components/failure_impacts.html", "app/templates/components/workflows.html",
    # The product Assessment is the integrated entry point, so its router is mounted in app/main.py. That one file is
    # shared, so it is allowed ONLY for the two lines below (see test_main_changes_only_mount_the_assessment_router).
    "app/main.py",
    # 2026-11-19 request to stop stored research results reading as live evidence: Member 2's Experiments and Accuracy tabs now say
    # they are RECORDED results from a test cluster, with a shared "not your cluster, not live" note. Wording only; no figure or
    # algorithm changed.
    "app/static/js/components/deployments_academic_widget.js", "app/static/js/components/deployments_live_experiments_widget.js",
    "app/templates/components/deployments.html", "app/templates/components/deployments_live_experiments_tab.html",
    # 2026-12-14 live-data-only request, agreed by Members 2 and 3: Member 2's chaos, report and accuracy routes read the connected
    # cluster (live ground truth from EndpointSlices), and the Experiments/Accuracy tabs show the recorded Fail a Node runs.
    "app/api/deployments.py", "app/engine/deployment_topology_modeling/live_ground_truth.py",
    "app/engine/deployment_topology_modeling/service.py", "app/static/css/pages/deployments.css",
    "app/static/js/components/deployments.js", "app/templates/components/deployments_academic_panel.html",
}

# The only lines the integration may add to app/main.py (an import and the router mount). Anything else needs team sign-off.
MAIN_PY_ALLOWED_ADDITIONS = {
    "    assessment,", "app.include_router(assessment.router)",
    # 2026-12-14, agreed by Members 2 and 3: Member 3's portfolio mount reads live inputs instead of synthetic values.
    "    PORTFOLIO_PATH,", "    app as portfolio_app,",
    "# Member 3's cross-layer portfolio of the connected cluster's application (live inputs, virtual failures).",
    "    PORTFOLIO_PATH,", "    portfolio_app,", '    name="failure-portfolio",',
}
# Lines the same 2026-12-14 agreement lets app/main.py lose: the synthetic portfolio mount it replaces. Nothing else may go.
MAIN_PY_ALLOWED_REMOVALS = {
    "    SYNTHETIC_PORTFOLIO_PATH,", "    app as synthetic_portfolio_app,",
    "# Explicitly labelled, temporary viva demonstration. It remains isolated in",
    "# experiments/ and never substitutes its synthetic values into live endpoints.",
    "    synthetic_portfolio_app,", '    name="synthetic-portfolio",',
}


def git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def changed_paths() -> set[str]:
    if shutil.which("git") is None or not (ROOT.parent / ".git").exists():
        pytest.skip("not a git checkout")
    try:
        base = git("merge-base", "main", "HEAD").strip()
    except subprocess.CalledProcessError:
        pytest.skip("no main branch to compare with")
    untracked = set(git("ls-files", "--others", "--exclude-standard").split())
    return edited(base, "HEAD") | edited("HEAD") | untracked


def edited(*revisions: str) -> set[str]:
    """Paths relative to v1/ whose content changed; a file that was only moved is not an edit."""
    lines = [line.split("\t") for line in git("diff", "--name-status", "-C", *revisions).splitlines()]
    return {path[-1].removeprefix("v1/") for status, *path in lines if status not in ("R100", "C100") and path[-1].startswith("v1/")}


def test_no_unrelated_component_page_or_shared_contract_is_changed():
    touched = sorted(path for path in changed_paths()
                     if path.startswith(PROTECTED) and path not in AUTHORIZED_INTEGRATION_PATHS)

    assert touched == [], f"another member's files were changed: {touched}"


def test_main_changes_only_mount_the_assessment_router():
    """app/main.py is a shared file: the authorized integration may add the Assessment router and nothing else."""
    if "app/main.py" not in changed_paths():  # skips when there is no git checkout or no main branch
        return
    diff = git("diff", git("merge-base", "main", "HEAD").strip(), "--", "app/main.py")
    lines = [line for line in diff.splitlines() if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    removed = [line for line in lines if line.startswith("-") and line[1:] not in MAIN_PY_ALLOWED_REMOVALS]
    added = {line[1:] for line in lines if line.startswith("+")}

    assert removed == [], f"app/main.py lines were removed: {removed}"
    assert added <= MAIN_PY_ALLOWED_ADDITIONS, f"app/main.py gained more than the Assessment router: {sorted(added - MAIN_PY_ALLOWED_ADDITIONS)}"


def test_member_four_reaches_the_other_components_only_through_their_public_services():
    analyser = (ROOT / "app/engine/recommendation_evaluation_validation/application/live_analyser.py").read_text()

    assert "from app.engine.failure_impact_prediction.service import predict_failure_impact" in analyser
    assert "from app.engine.failure_impact_prediction.runtime_provider import get_runtime_component_inputs" in analyser
    assert "from app.engine.deployment_topology_modeling.service import discover_live" in analyser
    assert "blast_radius =" not in analyser and "calculate_blast_radius" not in analyser, "no impact algorithm is re-implemented here"
