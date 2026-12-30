"""Keep the development examples bilingual and tied to the installed contracts."""

import json
from pathlib import Path
import re
from xml.etree import ElementTree

from pricegenerator.scenarios import PhaseSpec, ScenarioSpec
from tools.api_reference import CheckCopy, Inventory, PackageSources


_ROOT = Path(__file__).resolve().parents[1]


def _Walkthrough(locale: str) -> str:
    """Isolate the development walkthrough from archived commands on the same page."""

    page = _ROOT / "docs" / "site" / "content" / locale / "scenario-guide.md"

    return page.read_text(encoding="utf-8").split("{: #wave-editor }", 1)[1].split("\n## ", 1)[0]


def test_BilingualScenarioExamples():
    """Both languages must use the same commands, inputs, targets and Python program."""

    en, ru = (_Walkthrough(language) for language in ("en", "ru"))
    pattern = r"```(sh|python|json)\n(.*?)\n```"
    examples = re.findall(pattern, en, flags=re.DOTALL)
    assert examples == re.findall(pattern, ru, flags=re.DOTALL)
    assert [language for language, _ in examples] == ["json", "sh", "sh", "sh", "python"]
    configuration = json.loads(examples[0][1])
    assert configuration["kind"] == "scenario" and configuration["version"] == 1
    phases = tuple(PhaseSpec(**phase) for phase in configuration["phases"])
    spec = ScenarioSpec(phases, seed=configuration["seed"], initial_price=configuration["initial_price"])
    assert spec.horizon == 300 and spec.seed == 0
    assert spec.PhaseIntervals() == ((0, 50), (50, 150), (150, 300))
    assert [phase.target_fraction for phase in spec.phases] == [.08, -.06, 0]
    compile(examples[-1][1], "scenario-guide.md", "exec")


def test_WaveGalleryAssets():
    """Resolve the same three terminal views in both languages and prevent remote font requests."""

    pattern = r"!\[[^]]+\]\(([^)]+\.svg)\)"
    images = re.findall(pattern, _Walkthrough("en"))
    assert len(set(images)) == 3 and images == re.findall(pattern, _Walkthrough("ru"))

    for name in images:
        path = _ROOT / "docs" / "site" / "content" / "en" / name
        svg = ElementTree.parse(path).getroot()
        assert svg.tag == "{http://www.w3.org/2000/svg}svg"
        assert not any("url(http" in text for text in svg.itertext())


def test_DevelopmentScenarioReference():
    """Verify live aliases and translations without changing a published edition."""

    catalog = Inventory(PackageSources(_ROOT / "pricegenerator"), version="2.4.0.dev0")
    assert "scenarios" in catalog["topics"]
    assert catalog["aliases"]["pricegenerator.scenarios.ScenarioSpec"] == "scenarios.spec.ScenarioSpec"
    CheckCopy(catalog)
