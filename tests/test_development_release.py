"""Verify development release identity and branch-scoped CI without network access."""

import pytest

from tools import release_verify


SHA = "a" * 40
OTHER_SHA = "b" * 40
VERSION = "2.3.0.dev1"
WORKFLOWS = (".github/workflows/ci.yml", ".github/workflows/chart-runtime.yml")


def FakeCheckout(monkeypatch, head=SHA, develop=SHA, status=""):
    """Serve only the Git queries allowed for development verification."""

    results = {("rev-parse", "HEAD"): head, ("rev-parse", "refs/remotes/origin/develop"): develop,
               ("status", "--porcelain"): status}
    monkeypatch.setattr(release_verify, "Git", lambda *arguments: results[arguments])


@pytest.mark.parametrize("version", [VERSION, "0.0.0.dev12"])
def test_AcceptExactCleanDevelopmentCheckout(version, monkeypatch):
    """Allow canonical development versions on the exact clean develop checkout."""

    FakeCheckout(monkeypatch)
    assert release_verify.CheckDevelopmentRef(f"dev/{version}/{SHA}", version) == SHA, "Development identity changed"


@pytest.mark.parametrize(("request_value", "version"), [
    (None, VERSION), (f"dev/{VERSION}/{SHA}", None),
    (f"v{VERSION}", VERSION), (f"dev/{VERSION}/{SHA.upper()}", VERSION),
    (f"dev/{VERSION}/{SHA[:-1]}", VERSION), (f"dev/{VERSION}/{SHA}f", VERSION),
    (f"dev/{VERSION}/g{SHA[1:]}", VERSION), (f"dev/{VERSION}/{SHA}\n", VERSION),
    (f"dev/{VERSION}/{SHA}/extra", VERSION), (f"dev/2.3.0.dev2/{SHA}", VERSION),
    *[(f"dev/{value}/{SHA}", value) for value in (
        "2.3.0", "2.3.0.dev0", "2.3.0.dev01", "02.3.0.dev1", "2.03.0.dev1", "2.3.00.dev1", "2.3.0.dev1+local",
    )],
])
def test_RejectInvalidDevelopmentInputBeforeGit(request_value, version, monkeypatch):
    """Reject noncanonical or mismatched release input before inspecting the repository."""

    def RejectGit(*arguments):
        """Expose any Git invocation before input validation completes."""

        pytest.fail(f"Invalid development release input reached Git: {arguments}")

    monkeypatch.setattr(release_verify, "Git", RejectGit)

    with pytest.raises(release_verify.ReleaseError):
        release_verify.CheckDevelopmentRef(request_value, version)


@pytest.mark.parametrize(("head", "develop", "status"), [
    (OTHER_SHA, SHA, ""), (SHA, OTHER_SHA, ""), (OTHER_SHA, OTHER_SHA, ""),
    (SHA, SHA, " M tracked.py"), (SHA, SHA, "?? untracked.py"),
])
def test_RejectMovedOrDirtyDevelopmentCheckout(head, develop, status, monkeypatch):
    """Bind the requested commit to both Git refs and require a clean tree."""

    FakeCheckout(monkeypatch, head, develop, status)

    with pytest.raises(release_verify.ReleaseError):
        release_verify.CheckDevelopmentRef(f"dev/{VERSION}/{SHA}", VERSION)


def CIRun(path, branch, **changes):
    """Build a single successful push record unless the test overrides it."""

    return {"path": path, "head_sha": SHA, "head_branch": branch, "event": "push",
            "run_number": 1, "status": "completed", "conclusion": "success", **changes}


@pytest.mark.parametrize("branch", ["develop", "master"])
def test_AcceptBothPushGatesForExactBranch(branch):
    """Require both gates and ignore newer runs triggered outside a branch push."""

    runs = [CIRun(path, branch) for path in WORKFLOWS]
    runs.append(CIRun(WORKFLOWS[0], branch, run_number=2, event="pull_request", conclusion="failure"))

    assert set(release_verify.CheckCI({"workflow_runs": runs}, SHA, branch=branch)) == set(WORKFLOWS), "A push gate was omitted"


@pytest.mark.parametrize("path", WORKFLOWS)
@pytest.mark.parametrize("changes", [
    {"head_sha": OTHER_SHA}, {"head_branch": "master"}, {"event": "workflow_dispatch"},
    {"head_branch": None, "event": None},
])
def test_RejectUnscopedGreenEvidenceForEitherGate(path, changes):
    """Prevent a green run from another commit, branch, trigger, or unknown scope from counting."""

    valid_path, = set(WORKFLOWS) - {path}
    runs = [CIRun(valid_path, "develop"), CIRun(path, "develop", **changes)]

    with pytest.raises(release_verify.ReleaseError):
        release_verify.CheckCI({"workflow_runs": runs}, SHA, branch="develop")
