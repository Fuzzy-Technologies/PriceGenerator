"""Verify modern metadata and installed artifacts without checkout imports."""

import argparse
import ast
import asyncio
from dataclasses import replace
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from html import unescape
from importlib import import_module, metadata, resources, util
from io import BytesIO
from pathlib import Path
from time import monotonic
from xml.etree import ElementTree

SOURCE_ROOT = Path(__file__).resolve().parents[1]
OBSOLETE_MODULES = ("bokeh", "jinja2", "pandas_ta", "pandas_ta_classic", "bkcharts")
OPTIONAL_MODULES = ("resvg_py", "PIL", "notebook", "IPython", "fuzzyroutines", "textual", "textual_image")


def ReadProjectMetadata():
    """Read canonical metadata on every supported interpreter."""

    import tomllib

    return tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_CanonicalVersionIsLiteralAndShared():
    """Keep deterministic build metadata separate from runtime imports."""

    from pricegenerator import __version__

    tree = ast.parse((SOURCE_ROOT / "pricegenerator/_version.py").read_text(encoding="utf-8"))
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)]
    assert len(assignments) == 1, "Version source must contain one deterministic assignment"
    assert assignments[0].targets[0].id == "__version__", "Canonical version name changed"
    assert ast.literal_eval(assignments[0].value) == __version__, "Runtime version differs from build source"
    configuration = ReadProjectMetadata()
    assert configuration["project"]["dynamic"] == ["version"], "Version must come from canonical source"
    assert configuration["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "pricegenerator._version.__version__",
    }, "Setuptools must read the canonical version literal"
    assert "TRAVIS" not in (SOURCE_ROOT / "setup.py").read_text(), "Environment-derived version returned"


def test_CoreMetadataExcludesObsoleteDependencies():
    """Keep modern runtime independent of former render and indicator backends."""

    project = ReadProjectMetadata()["project"]
    core_names = {re.split(r"[<>=!~ ]", requirement, maxsplit=1)[0] for requirement in project["dependencies"]}
    assert core_names == {"numpy", "pandas", "python-dateutil"}, "Core dependency boundary changed"
    assert {"export", "notebook", "test", "docs", "release", "dev"} <= set(project["optional-dependencies"]), (
        "Documented optional workflow is missing"
    )
    assert not {"render", "indicators"} & set(project["optional-dependencies"]), "Legacy extras returned"
    assert project["optional-dependencies"]["fuzzy"] == ["fuzzyroutines==2.1.0"], (
        "Fuzzy diagnostics must stay pinned to the optional scalar backend"
    )
    serialized = json.dumps(project).lower()

    for name in ("bokeh", "jinja2", "pandas-ta", "bkcharts"):
        assert name not in serialized, f"Obsolete dependency returned: {name}"

    assert project["scripts"] == {"pricegenerator": "pricegenerator.cli:Main"}, "CLI must use the modern entry point"
    product_site = "https://fuzzy-technologies.com/PriceGenerator/"
    repository = "https://github.com/Fuzzy-Technologies/PriceGenerator"
    assert project["urls"] == {
        "Homepage": product_site, "Documentation": product_site,
        "Repository": repository, "Issues": repository + "/issues",
    }, "PyPI should open the rendered product site and current project repository"


def test_PythonMetadataMatchesMatrix():
    """Require explicit metadata for the Python versions checked by CI."""

    project = ReadProjectMetadata()["project"]
    assert project["requires-python"] == ">=3.13,<3.16", "Runtime window changed without matrix evidence"

    prefix = "Programming Language :: Python :: 3."
    versions = {entry.removeprefix(prefix) for entry in project["classifiers"] if entry.startswith(prefix)}
    assert versions == {"13", "14", "15"}, "Classifiers must exactly match the supported minor versions"


def SmokeInstalledCharts(output_directory, mode):
    """Render SVG, self-contained HTML and optional actual raster exports."""

    from pricegenerator.rendering import ChartCandle, ChartSpec, RenderSVG, SaveSVG
    from pricegenerator.rendering.interactive import RenderInteractive, SaveInteractive

    spec = ChartSpec((
        ChartCandle("2026-01-01T00:00:00Z", 10, 13, 9, 12, 100),
        ChartCandle("2026-01-01T01:00:00Z", 12, 13, 10, 11, 120),
        ChartCandle("2026-01-01T02:00:00Z", 11, 14, 10, 13, 150),
    ), title="Installed artifact <offline>")
    svg = RenderSVG(spec)
    root = ElementTree.fromstring(svg)
    assert root.tag == "{http://www.w3.org/2000/svg}svg", "Installed renderer did not produce SVG"
    assert len(root.findall('.//{http://www.w3.org/2000/svg}g[@data-candle-index]')) == 3, "SVG lost candles"
    assert "data:image/png;base64," in svg, "SVG lost the embedded corporate logo"
    svg_path = output_directory / "api chart.svg"
    assert SaveSVG(spec, svg_path) == svg_path, "SaveSVG lost its destination"
    assert svg_path.read_text(encoding="utf-8") == svg, "SaveSVG changed its document"
    html = RenderInteractive(spec)
    assert "PriceGeneratorView.Mount" in html, "HTML lost its offline runtime"
    assert "data:image/png;base64," in html, "HTML lost embedded corporate logo"
    asset_root = resources.files("pricegenerator.rendering").joinpath("assets", "echarts")
    runtime = asset_root.joinpath("echarts-financial.min.js").read_bytes()
    build = json.loads(asset_root.joinpath("build.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(runtime).hexdigest() == build["sha256"], "Installed runtime hash differs from build record"

    for name in ("NOTICE.txt", "LICENSE-APACHE-2.0.txt", "LICENSE-ZRENDER-BSD-3.txt", "LICENSE-TSLIB-0BSD.txt"):
        notice = asset_root.joinpath(name).read_text(encoding="utf-8")
        assert notice in unescape(html), f"Generated HTML lost notice: {name}"

    html_path = output_directory / "api chart.html"
    assert SaveInteractive(spec, html_path) == html_path, "SaveInteractive lost its destination"
    assert html_path.read_text(encoding="utf-8") == html, "SaveInteractive changed its document"

    if mode == "export":
        from PIL import Image
        from pricegenerator.rendering import RenderJPEG, RenderPNG, SaveJPEG, SavePNG

        for extension, render, save, image_format in (
            ("png", RenderPNG, SavePNG, "PNG"), ("jpg", RenderJPEG, SaveJPEG, "JPEG"),
        ):
            content = render(spec)
            destination = output_directory / f"api chart.{extension}"
            assert save(spec, destination) == destination, "Raster saver lost destination"
            assert destination.read_bytes() == content, "Raster save differs from API bytes"

            with Image.open(BytesIO(content)) as image:
                image.load()
                assert image.format == image_format, "Raster export has incorrect encoding"
                assert image.width > 100 and image.height > 100, "Raster export dimensions are empty"
                extrema = image.convert("RGB").getextrema()
                assert any(low < high for low, high in extrema), "Raster export is a blank image"


def RunInstalledCLI(directory, arguments):
    """Run the installed CLI in an isolated output directory."""

    result = subprocess.run([sys.executable, "-I", "-m", "pricegenerator", *arguments],
                            cwd=directory, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"Installed CLI failed: {arguments}: {result.stderr}"


def ChartPayload(html, name):
    """Read embedded chart data without executing JavaScript."""

    match = re.search(rf'<script id="chart-{name}" type="application/json">(.*?)</script>', html)
    assert match is not None, f"Workbench HTML omitted {name} data"

    return json.loads(match.group(1))


def SmokeWorkbenchDiagnostics(html, prices):
    """Verify both saved diagnostics against the exported candles."""

    from numpy.testing import assert_array_equal

    from pricegenerator.fuzzy_diagnostics import DirectionalPressure, MarketStress

    assert "PriceGeneratorView.Mount" in html, "Workbench HTML omitted its offline chart runtime"
    assert len(ChartPayload(html, "spec")["candles"]) == len(prices), "Workbench HTML lost exported candles"

    for name, diagnose, warmup in (("stress", MarketStress, 59), ("pressure", DirectionalPressure, 10)):
        assert f'data-action="{name}"' in html, f"Workbench HTML omitted the {name} control"
        rows = ChartPayload(html, name)
        assert len(rows) == len(prices) > warmup, f"Workbench HTML lost scored {name} candles"
        assert rows[:warmup] == [[None] * 3] * warmup, f"Workbench HTML changed the {name} warm-up"
        assert_array_equal(rows[warmup:], diagnose(prices).iloc[warmup:].to_numpy(),
                           err_msg=f"Workbench HTML misaligned {name} scores or inputs")


def SmokeInstalledWorkbench(directory):
    """Rasterize the installed preview and exercise the workbench with Textual's headless driver."""

    from textual.widgets import Input, Static

    from pricegenerator import GenerationConfig, ReadCSV
    from pricegenerator.workbench.app import Workbench
    from pricegenerator.workbench.png import RasterizePreview
    from pricegenerator.workbench.session import MakePreview

    import_module("textual_image.widget")
    config = GenerationConfig(seed=0, horizon=65, rng_engine="pcg64")
    preview = MakePreview(replace(config, seed=42))
    assert len(preview) == 48, "Workbench raster preview lost its candle limit"

    with RasterizePreview(preview) as image:
        assert image.size == (720, 440), "Workbench PNG has incorrect dimensions"
        assert any(low < high for low, high in image.convert("RGB").getextrema()), "Workbench PNG is blank"

    async def DriveKeyboard():
        """Edit the seed, refresh the preview, and save both export formats."""

        app = Workbench(config)

        async with app.run_test(size=(80, 24)) as pilot:
            status = app.query_one("#status", Static)
            chart = app.query_one("#preview", Static)
            app.query_one("#output", Input).value = str(directory / "workbench")

            async def WaitFor(prefix):
                """Wait for a visible worker result with a bounded deadline."""

                deadline = monotonic() + 15

                while not status.render().plain.startswith(prefix) and monotonic() < deadline:
                    await pilot.pause(0.02)

                assert status.render().plain.startswith(prefix), f"Expected {prefix!r}, saw {status.render().plain!r}"

            await WaitFor("Preview ready")
            await pilot.press("end", "ctrl+u", "4", "2")
            assert chart.render().plain.startswith("Stale preview"), "Seed edit did not mark the preview stale"
            await pilot.press("f2")
            await WaitFor("Preview ready")
            assert chart.render().plain.startswith("Preview\n"), "F2 did not refresh the edited preview"
            await pilot.press("f3")
            await WaitFor("Saved workbench.csv, workbench.json")
            await pilot.press("f4")
            await WaitFor("Saved workbench.html")
            await pilot.press("ctrl+q")

    asyncio.run(DriveKeyboard())
    manifest = json.loads((directory / "workbench.json").read_text(encoding="utf-8"))
    assert manifest["configuration"]["seed"] == 42, "Workbench export ignored the edited seed"
    assert manifest["rng"] == "numpy.PCG64", "Workbench export lost the configured RNG"
    assert manifest["draw_scheme"] == "regime-pcg64-split-streams-v1", "Workbench export lost the PCG64 draw scheme"
    RunInstalledCLI(directory, ["replay", "workbench.json", "--output", "replayed.csv"])
    csv = directory / "workbench.csv"
    assert csv.read_bytes() == (directory / "replayed.csv").read_bytes(), "Workbench PCG64 replay changed the CSV"
    prices = ReadCSV(csv)
    assert len(prices) == config.horizon, "Workbench CSV dropped candles"
    SmokeWorkbenchDiagnostics((directory / "workbench.html").read_text(encoding="utf-8"), prices)


def SmokeInstalledWaveArguments(directory):
    """Check that the documented shell quoting delivers one literal backslash."""

    import os
    import shutil

    expected = r"/:50,\:100,-:150"
    probe = directory / "wave_probe.py"
    probe.write_text(
        '"""Validate the shell argument with the installed package."""\n'
        "import sys\n"
        "from pricegenerator.scenarios.waves import ParseWaves\n"
        "assert len(sys.argv) == 2, 'The shell split the wave string'\n"
        "assert ParseWaves(sys.argv[1]) == ParseWaves('up:50,down:100,sideways:150'), 'Wrong phases'\n"
        "print(sys.argv[1])\n",
        encoding="utf-8",
    )
    environment = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    command = f"python -I wave_probe.py '{expected}'"

    if sys.platform == "win32":
        git = shutil.which("git")
        assert git is not None, "Install Git for Windows to exercise Git Bash argument handling"
        git_path = subprocess.check_output([git, "--exec-path"], text=True).strip()
        bash = next((base / "bin" / "bash.exe" for base in Path(git_path).parents
                     if (base / "bin" / "bash.exe").is_file()), None)
        assert bash is not None, "Git Bash is missing from this Git installation"
        shells = [
            "cmd.exe /d /c " + command.replace("'", '"'),
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            [str(bash), "--noprofile", "--norc", "-c", "MSYS2_ARG_CONV_EXCL='*' " + command],
        ]

    else:
        shells = [["sh", "-c", command], ["bash", "--noprofile", "--norc", "-c", command]]

    for arguments in shells:
        result = subprocess.run(arguments, cwd=directory, env=environment, check=False,
                                text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, f"{arguments!r} could not parse waves: {result.stderr}"
        assert result.stdout.strip() == expected, f"{arguments!r} changed the literal wave argument"


def SmokeInstalledArtifact(mode):
    """Exercise public API, CLI, replay and packaged resources in isolation."""

    from pricegenerator import Generate, GenerationConfig, ReadCSV, ValidateOHLCV, WriteCSV

    distribution = metadata.distribution("pricegenerator")
    files = [str(path) for path in distribution.files or ()]
    licenses = [path for path in files if path.endswith(".dist-info/licenses/LICENSE")]
    assert len(licenses) == 1, "Wheel lost Apache license"
    assert Path(distribution.locate_file(licenses[0])).read_bytes() == (SOURCE_ROOT / "LICENSE").read_bytes(), (
        "Installed Apache license differs from reviewed source"
    )
    assert not any(path.endswith(".j2") for path in files), "Wheel contains retired legacy templates"
    source_assets = SOURCE_ROOT / "pricegenerator/rendering/assets"
    assert source_assets.is_dir(), "Expected reviewed assets are missing from source distribution"
    installed_assets = resources.files("pricegenerator.rendering").joinpath("assets")

    for source_file in source_assets.rglob("*"):
        if source_file.is_file():
            resource = installed_assets.joinpath(*source_file.relative_to(source_assets).parts)
            assert resource.is_file(), f"Installed resource missing: {source_file.name}"
            assert resource.read_bytes() == source_file.read_bytes(), f"Installed resource changed: {source_file.name}"

    prices = Generate(GenerationConfig(seed=0, horizon=8))
    ValidateOHLCV(prices)
    assert len(prices) == 8, "Installed generation ignored requested horizon"
    assert list(prices) == ["datetime", "open", "high", "low", "close", "volume"], "Canonical columns changed"

    with tempfile.TemporaryDirectory() as temporary:
        output_directory = Path(temporary)

        if mode == "core":
            SmokeInstalledWaveArguments(output_directory)

        api_csv = output_directory / "api.csv"
        WriteCSV(prices, api_csv)
        assert len(ReadCSV(api_csv)) == 8, "Installed CSV round trip lost rows"
        commands = ([sys.executable, "-I", "-m", "pricegenerator"],
                    [str(Path(sys.executable).with_name("pricegenerator"))])

        for command in commands:
            result = subprocess.run([*command, "--help"], cwd=temporary, capture_output=True, text=True, check=False)
            assert result.returncode == 0, f"Installed CLI entry point failed: {result.stderr}"
            assert "generate" in result.stdout and "replay" in result.stdout, "Modern CLI commands are missing"

        cli_csv = output_directory / "cli.csv"
        manifest = output_directory / "scenario.json"
        replay_csv = output_directory / "replay.csv"
        commands = [
            ["generate", "--seed", "0", "--horizon", "8", "--output", str(cli_csv), "--manifest", str(manifest)],
            ["replay", str(manifest), "--output", str(replay_csv)],
            ["chart", str(cli_csv), "--output", str(output_directory / "cli.html"), "--no-view"],
        ]

        for arguments in commands:
            RunInstalledCLI(temporary, arguments)

        assert len(ReadCSV(cli_csv)) == 8, "CLI generation lost rows"
        assert cli_csv.read_bytes() == replay_csv.read_bytes(), "Manifest replay changed generated candles"
        html = (output_directory / "cli.html").read_text(encoding="utf-8")
        assert "PriceGeneratorView.Mount" in html, "CLI HTML runtime missing"
        assert ('id="chart-stress"' in html) == (mode == "fuzzy"), "Installed chart ignored the optional backend"
        assert ('id="chart-pressure"' in html) == (mode == "fuzzy"), "Installed directional chart ignored the optional backend"

        if mode == "fuzzy":
            from pricegenerator.fuzzy_diagnostics import DirectionalPressure, MarketStress

            sample = Generate(GenerationConfig(seed=0, horizon=61))
            pressure = DirectionalPressure(sample)
            assert pressure.score.iloc[:10].isna().all() and pressure.score.iloc[10:].between(-1, 1).all(), (
                "The installed Bulls/Bears series lost its warm-up or signed range"
            )
            stress = MarketStress(sample)
            assert stress.score.iloc[:59].isna().all() and stress.score.iloc[59:].notna().all(), (
                "The installed Stress series lost its causal warm-up"
            )

        else:
            assert "pricegenerator[fuzzy]" in html, "Core-only HTML must explain how to enable Market Stress"

        SmokeInstalledCharts(output_directory, mode)

    for name in OBSOLETE_MODULES:
        assert util.find_spec(name) is None, f"Modern artifact installed obsolete backend {name}"

    if mode == "core":
        for name in OPTIONAL_MODULES:
            assert util.find_spec(name) is None, f"Core installation pulled optional dependency {name}"

    if mode == "fuzzy":
        from pricegenerator.fuzzy_diagnostics import DiagnoseRegime

        diagnostic = DiagnoseRegime(1.75, 1.75)
        assert diagnostic.fuzzyroutines_version == "2.1.0", "Fuzzy extra installed the wrong backend"
        assert abs(diagnostic.score - 27 / 46) <= 1e-10, "Installed centroid differs from the analytic oracle"
        expected_rules = (
            ("both-ordinary", 0.25),
            ("activity-elevated", 0.25),
            ("volatility-elevated", 0.25),
            ("both-elevated", 0.75),
        )
        assert tuple((rule.name, rule.firing_strength) for rule in diagnostic.rules) == expected_rules, (
            "Installed scalar inference changed rule identities, strengths or order"
        )


def Main():
    """Run artifact verification with only the requested runtime dependencies."""

    import pricegenerator

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("core", "export", "fuzzy", "workbench"))
    arguments = parser.parse_args()
    package_path = Path(pricegenerator.__file__).resolve()
    assert not package_path.is_relative_to(SOURCE_ROOT), "Smoke imported source instead of installed artifact"
    assert metadata.version("pricegenerator") == pricegenerator.__version__, "Metadata and runtime versions differ"

    if arguments.mode == "workbench":
        SmokeInstalledWorkbench(Path.cwd())

    else:
        SmokeInstalledArtifact(arguments.mode)

    print(json.dumps({"version": pricegenerator.__version__, "python": sys.version.split()[0],
                      "mode": arguments.mode, "package": str(package_path)}))


if __name__ == "__main__":
    Main()
