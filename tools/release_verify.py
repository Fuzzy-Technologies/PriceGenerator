"""Validate an exact release ref and the two immutable distribution artifacts."""

import argparse
import ast
import hashlib
import json
import re
import subprocess
import tarfile
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile


BUILD_OFFSET = 100
SERIES = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
QUALITY_WORKFLOW = ".github/workflows/ci.yml"


class ReleaseError(ValueError):
    """Describe a release invariant that must stop publication."""


def Git(*arguments):
    """Read repository state without invoking a shell."""

    return subprocess.run(["git", *arguments], check=True, capture_output=True, text=True).stdout.strip()


def ReadVersion(path):
    """Read the literal source version without importing the package."""

    tree = ast.parse(Path(path).read_text(encoding="utf-8"))

    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "__version__"
                                               for target in node.targets):
            return ast.literal_eval(node.value)

    raise ReleaseError("Canonical version literal is missing")


def SourceSeries(source):
    """Extract the major and minor components of an unnumbered checkout."""

    if not isinstance(source, str) or not re.fullmatch(rf"{SERIES}\.0\.dev0", source):
        raise ReleaseError("Expected the unnumbered X.Y.0.dev0 source version")

    return source.removesuffix(".0.dev0")


def BuildVersion(source, run_number, ref):
    """Derive a package version from the quality workflow's run number and full Git ref."""

    if not isinstance(run_number, (int, str)) or not re.fullmatch(r"[1-9][0-9]*", str(run_number)):
        raise ReleaseError("Expected a positive decimal CI run number")

    if not isinstance(ref, str) or not re.fullmatch(r"refs/(?:heads/\S+|pull/[1-9][0-9]*/merge)", ref):
        raise ReleaseError("Expected a branch or pull request ref")

    suffix = "" if ref == "refs/heads/master" else "dev"
    return f"{SourceSeries(source)}.{suffix}{int(run_number) + BUILD_OFFSET}"


def StampVersion(path, version):
    """Replace only the unnumbered literal in a disposable build checkout."""

    source = ReadVersion(path)
    match = re.fullmatch(rf"{re.escape(SourceSeries(source))}\.(?:dev)?([1-9][0-9]*)", version)

    if not match or int(match[1]) <= BUILD_OFFSET:
        raise ReleaseError("Build version does not match the source series")

    data = path.read_bytes()
    literal = f'__version__ = "{source}"'.encode()

    if data.count(literal) != 1:
        raise ReleaseError("Expected exactly one canonical version assignment")

    path.write_bytes(data.replace(literal, f'__version__ = "{version}"'.encode()))


def CheckRef(tag, version, publish=False):
    """Require a matching version tag at the fetched master and checked-out commit."""

    if not re.fullmatch(r"v[0-9][0-9A-Za-z.!+_-]*", tag):
        raise ReleaseError("Release tag must be v followed by the exact canonical version")

    if tag != f"v{version}":
        raise ReleaseError(f"Release tag {tag!r} does not match source version {version!r}")

    if publish and version == "2.0.0":
        raise ReleaseError("The 2.0.0 test baseline cannot be published to PyPI")

    if publish and version == "2.1.0":
        raise ReleaseError("The 2.1.0 GitHub pre-release cannot be published to PyPI")

    if publish and (".dev" in version or "+" in version):
        raise ReleaseError("Development and local versions cannot be published from master")

    head = Git("rev-parse", "HEAD")
    master = Git("rev-parse", "refs/remotes/origin/master")
    tagged = Git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")

    if head != master or head != tagged:
        raise ReleaseError("Release tag, checked-out commit and origin/master must identify the same exact commit")

    if Git("status", "--porcelain"):
        raise ReleaseError("Source checkout contains tracked changes or nonignored untracked files")

    return head


def CheckDevelopmentRef(request, version):
    """Bind an explicit development publication request to the current clean develop commit."""

    match = re.fullmatch(rf"{SERIES}\.dev([1-9][0-9]*)", version) if isinstance(version, str) else None

    if not match or int(match[1]) <= BUILD_OFFSET:
        raise ReleaseError("Expected a numbered X.Y.devN development build")

    prefix = f"dev/{version}/"

    if not isinstance(request, str) or not request.startswith(prefix) or not re.fullmatch(r"[a-f0-9]{40}", request[len(prefix):]):
        raise ReleaseError("Development requests must specify dev/<exact-version>/<full-commit>")

    commit = request[len(prefix):]

    if Git("rev-parse", "HEAD") != commit or Git("rev-parse", "refs/remotes/origin/develop") != commit:
        raise ReleaseError("Development request must match both HEAD and origin/develop")

    if Git("status", "--porcelain"):
        raise ReleaseError("Development checkout must be clean")

    return commit


def CheckArtifacts(directory, version):
    """Verify metadata, license presence and matching source/wheel versions."""

    directory = Path(directory)
    archives = sorted(path for path in directory.iterdir() if path.name != "SHA256SUMS")
    wheels = [path for path in archives if path.suffix == ".whl"]
    sources = [path for path in archives if path.name.endswith(".tar.gz")]

    if len(archives) != 2 or len(wheels) != 1 or len(sources) != 1:
        raise ReleaseError("Release directory must contain exactly one wheel and one sdist")

    with ZipFile(wheels[0]) as archive:
        names = archive.namelist()
        metadata_names = [name for name in names if name.endswith(".dist-info/METADATA")]

        if len(metadata_names) != 1 or not any(name.endswith(".dist-info/licenses/LICENSE") for name in names):
            raise ReleaseError("Wheel metadata or Apache license is missing")

        wheel_metadata = BytesParser().parsebytes(archive.read(metadata_names[0]))

        if any(name.endswith((".j2", ".py.txt", ".j2.txt", "/PriceGenerator.py", "/UniLogger.py")) for name in names):
            raise ReleaseError("Retired runtime modules and templates must not be shipped")

    with tarfile.open(sources[0]) as archive:
        names = archive.getnames()
        metadata_names = [name for name in names if name.count("/") == 1 and name.endswith("/PKG-INFO")]

        if len(metadata_names) != 1 or not any(name.count("/") == 1 and name.endswith("/LICENSE") for name in names):
            raise ReleaseError("Source metadata or Apache license is missing")

        source_metadata = BytesParser().parsebytes(archive.extractfile(metadata_names[0]).read())

        if any(name.endswith((".j2", ".py.txt", ".j2.txt", "/PriceGenerator.py", "/UniLogger.py")) for name in names):
            raise ReleaseError("Retired runtime modules and templates must not be shipped in the sdist")

    for package_metadata in (wheel_metadata, source_metadata):
        if package_metadata["Name"] != "pricegenerator" or package_metadata["Version"] != version:
            raise ReleaseError("Artifact identity differs from canonical source version")

        python_specs = {item.strip() for item in (package_metadata["Requires-Python"] or "").split(",")}

        if python_specs != {">=3.13", "<3.16"}:
            raise ReleaseError("Artifact Python support differs from the verified matrix")

        requirements = " ".join(package_metadata.get_all("Requires-Dist", [])).lower()

        if any(name in requirements for name in ("bokeh", "jinja2", "pandas-ta", "bkcharts")):
            raise ReleaseError("Artifact metadata contains an obsolete runtime dependency")

    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in archives}


def CheckedRuns(pages, commit, branch=None):
    """Require the latest quality and Canvas workflow runs for one exact commit."""

    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ReleaseError("CI evidence requires an exact lowercase 40-character commit SHA")

    if branch not in (None, "master", "develop"):
        raise ReleaseError("CI evidence must identify a release branch")

    if isinstance(pages, dict):
        pages = [pages]

    if not isinstance(pages, list) or not pages:
        raise ReleaseError("CI API response must contain workflow-run pages")

    runs = []

    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            raise ReleaseError("CI API response is missing workflow_runs")

        runs.extend(page["workflow_runs"])

    evidence = {}

    for path in (QUALITY_WORKFLOW, ".github/workflows/chart-runtime.yml"):
        candidates = [run for run in runs if isinstance(run, dict) and run.get("path") == path and run.get("head_sha") == commit]

        if branch is not None:
            candidates = [run for run in candidates if run.get("event") == "push" and run.get("head_branch") == branch]

        if not candidates:
            raise ReleaseError(f"Missing CI evidence for {path} at {commit}; run the quality and chart runtime gates first")

        for run in candidates:
            for value in (run.get("run_number"), run.get("run_attempt", 1)):
                if type(value) is not int or value < 1:
                    raise ReleaseError(f"Malformed CI run identity for {path}")

        latest = max(candidates, key=lambda run: (run["run_number"], run.get("run_attempt", 1)))

        if latest.get("status") != "completed" or latest.get("conclusion") != "success":
            raise ReleaseError(f"Latest CI run for {path} at {commit} is not completed successfully: "
                               f"{latest.get('status')}/{latest.get('conclusion')}")

        evidence[path] = latest

    return evidence


def CheckCI(pages, commit, branch=None):
    """Return evidence links for the quality and chart gates."""

    return {path: run.get("html_url", "success") for path, run in CheckedRuns(pages, commit, branch).items()}


def PrepareRelease(path, pages, commit, branch, tag=None, development=None, publish=False):
    """Bind the clean branch tip and requested version to its successful push before stamping."""

    if (tag is None) == (development is None) or branch != ("master" if tag is not None else "develop"):
        raise ReleaseError("Expected a stable tag on master or a development request on develop")

    runs = CheckedRuns(pages, commit, branch)
    run_number = runs[QUALITY_WORKFLOW]["run_number"]
    version = BuildVersion(ReadVersion(path), run_number, f"refs/heads/{branch}")
    head = CheckRef(tag, version, publish) if tag is not None else CheckDevelopmentRef(development, version)

    if head != commit:
        raise ReleaseError("CI evidence belongs to a different commit")

    StampVersion(path, version)
    return {"version": version, "commit": head, "run_number": run_number,
            "ci": {name: run.get("html_url", "success") for name, run in runs.items()}}


def Main():
    """Prepare a numbered checkout or verify already built artifacts."""

    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--tag")
    target.add_argument("--development")
    target.add_argument("--build-number")
    target.add_argument("--artifacts", type=Path)
    parser.add_argument("--build-ref")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--ci-runs", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--branch", choices=("master", "develop"))
    parser.add_argument("--version-file", type=Path, default=Path("pricegenerator/_version.py"))
    arguments = parser.parse_args()
    version = ReadVersion(arguments.version_file)
    evidence = {"version": version}

    if arguments.publish and arguments.tag is None and arguments.development is None:
        parser.error("--publish requires an explicit target")

    if arguments.build_number is not None:
        version = BuildVersion(version, arguments.build_number, arguments.build_ref)
        StampVersion(arguments.version_file, version)
        evidence = {"version": version}

    elif arguments.development is not None or arguments.tag is not None:
        if not arguments.ci_runs or not arguments.commit or not arguments.branch:
            parser.error("release targets require --ci-runs, --commit and --branch")

        evidence = PrepareRelease(arguments.version_file, json.loads(arguments.ci_runs.read_text(encoding="utf-8")),
                                  arguments.commit, arguments.branch, arguments.tag, arguments.development, arguments.publish)

    elif arguments.ci_runs:
        evidence["ci"] = CheckCI(json.loads(arguments.ci_runs.read_text(encoding="utf-8")), arguments.commit or "", arguments.branch)

    if arguments.artifacts:
        hashes = CheckArtifacts(arguments.artifacts, version)
        manifest = "".join(f"{digest}  {name}\n" for name, digest in sorted(hashes.items()))
        (arguments.artifacts / "SHA256SUMS").write_text(manifest, encoding="utf-8")
        evidence["sha256"] = hashes

    print(json.dumps(evidence, sort_keys=True))


if __name__ == "__main__":
    Main()
