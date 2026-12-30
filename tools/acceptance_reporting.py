"""Report observed functional acceptance results without changing test exit status."""

from contextlib import suppress
from hashlib import file_digest
from html import escape
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import NamedTemporaryFile


STATUSES = ("PASS", "FAIL", "SKIP")


def Metadata(root, kind, profile, artifact=None):
    """Identify the checkout, runtime and exact installed candidate when supplied."""

    revision = os.environ.get("GITHUB_SHA", "unknown")

    with suppress(OSError, subprocess.SubprocessError):
        git = subprocess.run(("git", "rev-parse", "HEAD"), cwd=root, text=True, capture_output=True, timeout=3)

        if git.returncode == 0:
            revision = git.stdout.strip()

    package_version = "unknown"
    candidate = None

    with suppress(PackageNotFoundError):
        package_version = version("pricegenerator")

    if artifact is not None:
        artifact = Path(artifact)
        candidate = {"file": artifact.name, "sha256": None}

        with suppress(OSError):
            with artifact.open("rb") as stream:
                candidate["sha256"] = file_digest(stream, "sha256").hexdigest()

        candidate_version = artifact.name.removesuffix(".tar.gz").partition("-")[2].split("-", 1)[0]
        package_version = candidate_version or package_version

    return {"kind": kind, "profile": profile, "revision": revision, "python": platform.python_version(),
            "os": platform.platform(), "package_version": package_version, "artifact": candidate}


def Row(case_id, interface, profile, kind, status, seconds, reason, command):
    """Keep enough evidence to reproduce a case without retaining test output."""

    return {"id": case_id, "interface": interface, "profile": profile, "kind": kind, "status": status,
            "seconds": round(seconds, 3), "reason": reason, "reproduce": command}


def TerminalLines(rows):
    """List outcomes compactly using plain text on any runner."""

    automatic = [row for row in rows if row["kind"] != "manual"]
    counts = ", ".join(f"{sum(row['status'] == status for row in automatic)} {status}" for status in STATUSES)
    yield f"Functional acceptance ({counts})"
    yield from (f"{row['status']:4} {row['id']} [{row['profile']}] {row['seconds']:.3f}s"
                + (f" ({row['reason']})" if row["reason"] else "") for row in rows)


def _HTML(metadata, rows):
    """Render a standalone, escaped checklist that runs without network access."""

    headings = ("Case", "Interface", "Installation profile", "Result", "Seconds", "Reason", "Reproduce")
    sections = []

    for kind in ("source", "installed", "manual"):
        group = [row for row in rows if row["kind"] == kind]

        if not group:
            continue

        name = "Manual or deferred" if kind == "manual" else kind.capitalize()
        header = "".join(f"<th scope='col'>{label}</th>" for label in headings)
        body = []

        for row in group:
            fields = (row["id"], row["interface"], row["profile"], row["status"],
                      f"{row['seconds']:.3f}", row["reason"], row["reproduce"])
            body.append("<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in fields) + "</tr>")

        sections.append(f"<h2>{name}</h2><table><thead><tr>{header}</tr></thead><tbody>{''.join(body)}</tbody></table>")

    summary = "".join(f"<dt>{escape(key)}</dt><dd>{escape(str(value))}</dd>"
                      for key, value in metadata.items() if value is not None)

    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        "<title>PriceGenerator functional acceptance</title>"
        "<style>body{font:16px system-ui;max-width:90rem;margin:auto;padding:2rem;color:#17233c}"
        "th,td{text-align:left;vertical-align:top;padding:.4rem;border-bottom:1px solid #bbb;overflow-wrap:anywhere}"
        "dt{font-weight:bold}dd{margin:0 0 .4rem}table{width:100%;border-collapse:collapse}</style>"
        f"<h1>PriceGenerator functional acceptance</h1><dl>{summary}</dl>{''.join(sections)}</html>\n"
    )


def _Write(path, content):
    """Replace a report only after the new UTF-8 content is fully written."""

    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)

        try:
            stream.write(content)
            stream.close()
            temporary.replace(path)

        finally:
            temporary.unlink(missing_ok=True)


def SaveReport(prefix, metadata, rows, exit_status):
    """Publish JSON and HTML without replacing an earlier test or install failure."""

    try:
        path = Path(prefix)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"schema": 1, "run": metadata, "exit_status": int(exit_status), "cases": rows}
        _Write(path.with_name(path.name + ".json"), json.dumps(record, indent=2, allow_nan=False) + "\n")
        _Write(path.with_name(path.name + ".html"), _HTML(metadata, rows))

    except Exception as error:
        print(f"Acceptance report could not be written: {ascii(error)}", file=sys.stderr)
