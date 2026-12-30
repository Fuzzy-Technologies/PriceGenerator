"""Verify offline HTML, safe input handling, and reproducible bundled assets."""

import hashlib
from base64 import b64decode
from html.parser import HTMLParser
import json
import math
from pathlib import Path
from struct import iter_unpack
import subprocess
import sys

import pytest

from pricegenerator.rendering.interactive import RenderInteractive, SaveInteractive
from pricegenerator.rendering.spec import ChartCandle, ChartMarker, ChartSeries, ChartSpec


class DocumentParser(HTMLParser):
    """Collect executable surfaces without executing untrusted document text."""

    def __init__(self) -> None:
        """Initialize detached lists for each parsed HTML document."""

        super().__init__()
        self.tags = []
        self.scripts = {}
        self.current_script = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Record attributes and the identifier of script data blocks."""

        attributes = dict(attrs)
        self.tags.append((tag, attributes))

        if tag == "script":
            self.current_script = attributes.get("id", "script-" + str(len(self.scripts)))
            self.scripts[self.current_script] = ""

    def handle_data(self, data: str) -> None:
        """Preserve script text for exact JSON restoration and script counting."""

        if self.current_script is not None:
            self.scripts[self.current_script] += data

    def handle_endtag(self, tag: str) -> None:
        """Stop collecting text after the actual parser sees a script ending."""

        if tag == "script":
            self.current_script = None


def SampleSpec(**changes: object) -> ChartSpec:
    """Create a representative chart with a time gap and missing overlay point."""

    values = {
        "candles": (
            ChartCandle("2026-01-01T00:00:00Z", 100, 105, 98, 103, 10),
            ChartCandle("2026-01-01T01:00:00Z", 103, 104, 99, 101, 20),
            ChartCandle("2026-01-02T01:00:00Z", 101, 107, 100, 105, 30),
        ),
        "series": (ChartSeries("sma", "Moving average", (None, 102, 103), group="Trend", visible=False),),
        "markers": (ChartMarker(2, "Breakout"),),
        "summary": ("Three deterministic candles",),
    }
    values.update(changes)

    return ChartSpec(**values)


def ParseDocument(html: str) -> DocumentParser:
    """Return a structural document parser with all script bodies collected."""

    parser = DocumentParser()
    parser.feed(html)

    return parser


def test_OfflineDocumentEmbedsRuntimeBrandingAndLicenses() -> None:
    """An exported chart needs no CDN, package manager, or external image."""

    spec = SampleSpec()
    document = RenderInteractive(spec)
    parsed = ParseDocument(document)
    restored = ChartSpec.FromDict(json.loads(parsed.scripts["chart-spec"]))
    branding = json.loads(parsed.scripts["chart-branding"])
    assert restored == spec, "HTML must retain the exact validated market-data snapshot"
    assert len(parsed.scripts) == 7, "Only four inert data blocks and three trusted scripts may appear"
    assert all(source.startswith("data:image/png;base64,") for source in branding.values())
    assert set(branding) == {"wordmark", "emblem"}
    assert not any(attrs.get("src") or attrs.get("href") for _, attrs in parsed.tags), "No external resource references are allowed"
    page, notices = document.split('<template id="third-party-notices">', 1)
    notices = notices.split("</template>", 1)[0]
    assert not any(tag in {"details", "summary", "pre"} for tag, _ in ParseDocument(notices).tags)
    disclosures = [attrs for tag, attrs in parsed.tags if tag == "details"]
    assert len(disclosures) == 2 and all("open" not in attrs for attrs in disclosures)
    assert '<section class="overview" aria-label="Chart overview">' in page
    assert '<summary>Detailed statistics</summary>' in page
    assert set(json.loads(parsed.scripts["chart-themes"])) == {"dark", "light"}
    assert 'data-action="theme"' in page
    assert "Apache License" not in page and "BSD 3-Clause License" not in page
    assert "Apache License" in notices and "BSD 3-Clause License" in notices
    assert "Microsoft Corporation" in notices and "Apache Software Foundation" in notices
    assert "prefers-reduced-motion:reduce" in document
    assert "data-action=\"full\"" in document


@pytest.mark.parametrize("hostile", [
    '</script><script>alert("injected")</script>',
    '<img src="https://untrusted.example/logo" onerror="alert(1)">',
    '\u2028\u2029 & <b>quoted "text"</b>',
])
def test_UntrustedStringsCannotCreateMarkupOrScript(hostile: str) -> None:
    """Titles, legends, markers, groups and summaries remain inert user text."""

    spec = SampleSpec(title=hostile, summary=(hostile,), markers=(ChartMarker(0, hostile),),
        series=(ChartSeries("safe", hostile, (1, 2, 3), group=hostile),))
    parsed = ParseDocument(RenderInteractive(spec))
    assert len(parsed.scripts) == 7, "A user string must not create an extra script tag"
    assert not any(tag == "img" for tag, _ in parsed.tags), "A user string must not create an image request"
    assert ChartSpec.FromDict(json.loads(parsed.scripts["chart-spec"])) == spec
    assert "</script" not in parsed.scripts["chart-spec"].lower()


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_DeterministicThemesAndControls(theme: str) -> None:
    """Each theme exports reproducibly and explicitly disables requested controls."""

    spec = SampleSpec(theme=theme, show_controls=False)
    first = RenderInteractive(spec)
    second = RenderInteractive(spec)
    parsed = ParseDocument(first)
    controls = next(attrs for tag, attrs in parsed.tags if attrs.get("id") == "controls")
    assert first == second, "Identical snapshots must produce byte-identical HTML"
    assert "hidden" in controls
    assert json.loads(parsed.scripts["chart-spec"])["show_controls"] is False
    assert f'content="{theme}"' in first


def test_SaveInteractivePreservesExplicitPathAndUTF8(tmp_path: Path) -> None:
    """Saving writes the supplied document without starting any browser."""

    spec = SampleSpec(title="Price Δ — chart")
    path = tmp_path / "chart.html"
    result = SaveInteractive(spec, path)
    assert result == path
    assert path.read_text(encoding="utf-8") == RenderInteractive(spec)


def test_MultiscalePacksTheExactOriginalCandlesAndOverlay() -> None:
    """Keep the source in one binary payload with no duplicate candle objects."""

    spec = SampleSpec()
    result = ParseDocument(RenderInteractive(spec, multiscale=True))
    metadata = json.loads(result.scripts["chart-spec"])
    rows = list(iter_unpack("<7d", b64decode(result.scripts["chart-source"])))
    assert len(rows) == len(spec.candles), "One packed row is required for every source candle"
    assert "candles" not in metadata and "values" not in metadata["series"][0]
    assert metadata["series"][0]["key"] == spec.series[0].key

    for row, candle in zip(rows, spec.candles, strict=True):
        assert row[1:6] == (candle.open, candle.high, candle.low, candle.close, candle.volume)

    assert rows[1][0] - rows[0][0] == 3_600_000, "The packed source lost its UTC separation"
    assert math.isnan(rows[0][6]), "The original overlay gap must remain unavailable"
    assert rows[1][6] == spec.series[0].values[1]


def test_MultiscaleLimitUsesAnnouncedExactTail(monkeypatch) -> None:
    """Leave the original snapshot intact when only its tail fits the rendering limit."""

    from pricegenerator.rendering import _multiscale as multiscale

    monkeypatch.setattr(multiscale, "MAX_ROWS", 1)
    monkeypatch.setattr(multiscale, "FALLBACK_ROWS", 1)
    spec = SampleSpec()
    html = RenderInteractive(spec, multiscale=True)
    scripts = ParseDocument(html).scripts
    stored = ChartSpec.FromDict(json.loads(scripts["chart-spec"]))
    assert "Showing the last 1 of 3 original candles" in html
    assert "chart-source" not in scripts, "The fallback must omit the oversized binary source"
    assert stored.candles == spec.candles[-1:]
    assert stored.series[0].values == spec.series[0].values[-1:]
    assert len(spec.candles) == 3, "The fallback modified the original chart snapshot"


def test_SaveInteractivePropagatesFilesystemErrors(tmp_path: Path) -> None:
    """Missing output directories remain explicit errors rather than silent success."""

    with pytest.raises(FileNotFoundError):
        SaveInteractive(SampleSpec(), tmp_path / "absent" / "chart.html")


def test_RendererRequiresValidatedContract() -> None:
    """Raw dictionaries cannot bypass the shared validation boundary."""

    with pytest.raises(TypeError, match="validated ChartSpec"):
        RenderInteractive({"candles": []})


def test_HiddenExtremeOverlayFailsBeforeWritingHTML(tmp_path: Path) -> None:
    """A hidden outlier must not silently flatten all ordinary candle geometry."""

    spec = SampleSpec(series=(ChartSeries("outlier", "Hidden extreme", (1e308, 1e308, 1e308), visible=False),))

    with pytest.raises(ValueError, match="rescale prices/overlays"):
        RenderInteractive(spec)

    path = tmp_path / "chart.html"

    with pytest.raises(ValueError, match="rescale prices/overlays"):
        SaveInteractive(spec, path)

    assert not path.exists(), "An unsupported numerical domain must not create a misleading chart"


@pytest.mark.parametrize("value", [1e-308, 1e308, -1e308])
def test_HomogeneousExtremePricesRemainSupported(value: float) -> None:
    """The numerical capability guard must not reject valid small or large prices."""

    spec = ChartSpec((ChartCandle("2026-01-01T00:00:00Z", value, value, value, value, 1),))
    assert "<!doctype html>" in RenderInteractive(spec)


def test_VendoredRuntimeMatchesRecordedIntegrity() -> None:
    """The vendored artifact must match its official-source and build manifest."""

    root = Path(__file__).resolve().parents[1] / "pricegenerator/rendering/assets/echarts"
    runtime = (root / "echarts-financial.min.js").read_bytes()
    metadata = json.loads((root / "build.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(runtime).hexdigest() == metadata["sha256"]
    assert len(runtime) == metadata["raw_bytes"]
    assert metadata["echarts_version"] == "6.1.0"
    assert metadata["echarts_source"].startswith("https://registry.npmjs.org/echarts/")
    assert metadata["echarts_source_integrity"].startswith("sha512-")


def test_RendererWorksWithoutOptionalDependencies() -> None:
    """Fresh Python imports require neither legacy renderers nor data libraries."""

    code = '''"""Check that offline rendering does not import optional legacy dependencies."""
import sys
from pricegenerator.rendering.spec import ChartCandle, ChartSpec
from pricegenerator.rendering.interactive import RenderInteractive
chart = ChartSpec((ChartCandle("2026-01-01T00:00:00Z", 1, 2, 0, 1, 0),))
assert "<!doctype html>" in RenderInteractive(chart)
assert not {"bokeh", "pandas", "jinja2", "numpy"}.intersection(sys.modules)
'''
    completed = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, check=False)
    assert completed.returncode == 0, completed.stderr
