"""Verify acceptance reporting against real pytest phases and installed marker omissions."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools import release_install


ROOT = Path(__file__).resolve().parents[1]
CASE = "cli.analyze-chart"
NODE = "tests/test_acceptance_cli.py::test_AnalysisAndOfflineChartFromCSV"


def _Pytest(directory, report, *options):
    """Run the same focused acceptance entry point used during development."""

    return subprocess.run(
        (sys.executable, "-m", "pytest", "-q", "--acceptance", f"--acceptance-case={CASE}", NODE,
         f"--junitxml={directory / 'result.xml'}", f"--acceptance-report={report}", *options),
        cwd=ROOT, text=True, capture_output=True, timeout=60, encoding="utf-8", errors="replace",
    )


@pytest.mark.parametrize("omit", [False, True])
def test_SourceReportMatchesActualPytestResult(tmp_path, omit):
    """Check pass and missing-case evidence alongside the original JUnit artifact."""

    prefix = tmp_path / "source"
    result = _Pytest(tmp_path, prefix, *((f"--deselect={NODE}",) if omit else ()))
    report = json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8"))
    row = next(item for item in report["cases"] if item["id"] == CASE)

    assert result.returncode == report["exit_status"] == (5 if omit else 0), result.stdout + result.stderr
    assert row["kind"] == report["run"]["kind"] == "source"
    assert row["status"] == ("FAIL" if omit else "PASS")
    assert row["seconds"] >= 0
    assert row["reproduce"].endswith(f"--acceptance-case={CASE}")
    assert (tmp_path / "result.xml").is_file() and prefix.with_suffix(".html").is_file()
    assert {"workbench.native", "research.realism"} <= {item["id"] for item in report["cases"] if item["kind"] == "manual"}

    if omit:
        assert "required case not collected" in row["reason"]


@pytest.mark.parametrize("omit", [False, True])
def test_ReportFilesystemFailureKeepsPytestExitAndJUnit(tmp_path, omit):
    """A report failure neither succeeds a failed gate nor fails a passing one."""

    blocked = tmp_path / "blocked"
    blocked.write_text("already a file", encoding="utf-8")
    result = _Pytest(tmp_path, blocked / "source", *((f"--deselect={NODE}",) if omit else ()))

    assert "Acceptance report could not be written" in result.stderr
    assert result.returncode == (5 if omit else 0)
    assert (tmp_path / "result.xml").is_file()


def test_InstalledMarkerOmissionFailsAndRetainsArtifactMetadata(tmp_path):
    """Consume actual child markers and fail an absent second action on exit zero."""

    candidate = tmp_path / "pricegenerator-2.3.0.dev0-py3-none-any.whl"
    candidate.write_bytes(b"fixture bytes")
    report = release_install.InstalledAcceptance(candidate, ("core",), "python tools/release_install.py dist")
    report.started = True
    command = [sys.executable, "-c", "print('contract.installed-core: PASS')"]

    with pytest.raises(ValueError, match="Incomplete installed acceptance: cli.ensemble") as missing:
        report.Observe(("contract.installed-core", "cli.ensemble"), command, tmp_path)

    assert report.Finish("core", tmp_path, missing.value)
    data = json.loads((tmp_path / "acceptance-wheel-core.json").read_text(encoding="utf-8"))
    assert [(row["id"], row["status"]) for row in data["cases"][:2]] == [
        ("contract.installed-core", "PASS"), ("cli.ensemble", "FAIL"),
    ]
    assert all(row["status"] == "SKIP" for row in data["cases"][2:])
    assert data["exit_status"] == 1
    assert data["run"]["artifact"]["sha256"] == sha256(candidate.read_bytes()).hexdigest()
    assert data["run"]["package_version"] == "2.3.0.dev0"
