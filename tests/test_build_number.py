"""Verify deterministic CI version calculation and source stamping offline."""

import pytest

from tools import release_verify


SOURCE_VERSION = "2.3.0.dev0"
DEVELOP_REF = "refs/heads/develop"


@pytest.mark.parametrize(("ref", "expected"), [
    (DEVELOP_REF, "2.3.dev298"),
    ("refs/heads/master", "2.3.298"),
    ("refs/pull/42/merge", "2.3.dev298"),
    ("refs/heads/feature/dev", "2.3.dev298"),
    ("refs/heads/release-2.3", "2.3.dev298"),
])
@pytest.mark.parametrize("run_number", [198, "198"])
def test_DeriveBranchBuildVersion(ref, expected, run_number):
    """Use the same run number offset for each branch and pull request."""

    actual = release_verify.BuildVersion(SOURCE_VERSION, run_number, ref)
    assert actual == expected, "CI version does not match the ref and run number"


@pytest.mark.parametrize("run_number", [0, "0", -1, True, "01", 198.0, "198.0", " 198", "+198", ""])
def test_RejectNoncanonicalRunNumber(run_number):
    """Require a positive integer or its canonical decimal spelling."""

    with pytest.raises(release_verify.ReleaseError):
        release_verify.BuildVersion(SOURCE_VERSION, run_number, DEVELOP_REF)


@pytest.mark.parametrize("source", ["", "2.3.dev0", "2.3.1.dev0", "02.3.0.dev0", "2.3.0.dev1", "2.3.0.dev0+local"])
def test_RejectNoncanonicalSourceVersion(source):
    """Accept only the canonical unnumbered source version."""

    with pytest.raises(release_verify.ReleaseError):
        release_verify.BuildVersion(source, 198, DEVELOP_REF)


@pytest.mark.parametrize("ref", ["", "refs/tags/v2.3.0"])
def test_RejectNonBuildRefs(ref):
    """Keep tag builds and missing refs outside CI version derivation."""

    with pytest.raises(release_verify.ReleaseError):
        release_verify.BuildVersion(SOURCE_VERSION, 198, ref)


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_StampOnlyCanonicalLiteralAndRejectRestamping(tmp_path, newline):
    """Write the generated version once and preserve all surrounding bytes."""

    path = tmp_path / "_version.py"
    header = b'"""CI template 2.3.0.dev0."""' + newline + newline
    assignment = b'__version__ = "2.3.0.dev0"  # release version' + newline
    path.write_bytes(header + assignment)
    version = release_verify.BuildVersion(SOURCE_VERSION, 198, DEVELOP_REF)
    expected = header + assignment.replace(SOURCE_VERSION.encode(), version.encode())
    release_verify.StampVersion(path, version)
    assert path.read_bytes() == expected, "Stamping changed source bytes outside the version literal"
    assert release_verify.ReadVersion(path) == version, "Stamped version cannot be read from canonical source"

    with pytest.raises(release_verify.ReleaseError):
        release_verify.StampVersion(path, release_verify.BuildVersion(SOURCE_VERSION, 199, DEVELOP_REF))

    assert path.read_bytes() == expected, "Rejected restamping changed the stamped source"
