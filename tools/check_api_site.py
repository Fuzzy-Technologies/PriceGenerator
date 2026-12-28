"""Check the published reference as a reader sees it after a Jekyll build."""

from __future__ import annotations

import argparse
from collections import Counter
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from api_reference import (
    ARCHIVE_VERSION,
    LOCALES,
    PREVIEW_CATALOG,
    ROOT,
    VERSION,
    CatalogPath,
    PreviewRevision,
    PreviewRoot,
    ReadCopy,
)


ORIGIN = "https://fuzzy-technologies.com"
BASE = "/PriceGenerator"


class Page(HTMLParser):
    """Collect link destinations, anchors, locale switches and visible term descriptions."""

    def __init__(self, path: Path) -> None:
        """Read one rendered document."""
        super().__init__(convert_charrefs=True)
        self.ids = Counter()
        self.links = []
        self.locales = {}
        self.alternates = {}
        self.language = ""
        self.definitions = []
        self.canonical = ""
        self.descriptions = []
        self._active_text = None
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag: str, attrs: list) -> None:
        """Collect attributes that form the public navigation contract."""
        values = dict(attrs)
        if "id" in values:
            self.ids[values["id"]] += 1
        if tag == "a":
            self.links.append(values.get("href", ""))
            if "data-locale" in values:
                self.locales[values["data-locale"]] = values["href"]
        elif tag == "link" and values.get("rel") == "canonical":
            self.canonical = values["href"]

        elif tag == "link" and values.get("rel") == "alternate" and "hreflang" in values:
            self.alternates[values["hreflang"]] = values["href"]

        elif tag == "html":
            self.language = values.get("lang", "")
        elif tag == "dd":
            self._active_text = self.definitions
            self.definitions.append("")
        elif tag == "p" and values.get("class") == "api-description":
            self._active_text = self.descriptions
            self.descriptions.append("")

    def handle_endtag(self, tag: str) -> None:
        """Finish a term description."""
        if tag in ("dd", "p"):
            self._active_text = None

    def handle_data(self, data: str) -> None:
        """Record term text independently of markup."""
        if self._active_text is not None:
            self._active_text[-1] += data


def CheckSite(site: Path, preview_source: Path | None = None) -> None:
    """Check both published editions or the staged development preview."""

    if preview_source is not None:
        catalog = json.loads((preview_source / PREVIEW_CATALOG).read_text(encoding="utf-8"))
        CheckEdition(site, catalog, revision=PreviewRevision())

        return

    for version in (VERSION, ARCHIVE_VERSION):
        catalog = json.loads((ROOT / CatalogPath(version)).read_text(encoding="utf-8"))
        CheckEdition(site, catalog)


def CheckEdition(site: Path, catalog: dict, *, revision: str = "") -> None:
    """Check all locale surfaces and resolve every link and fragment on each reference page."""

    cache = {}

    def Read(route: str) -> Page:
        """Resolve one generated HTML page and cache its parsed links."""

        if route not in cache:
            path = site / unquote(route).removeprefix(BASE).lstrip("/")
            if path.is_dir():
                path /= "index.html"
            cache[route] = Page(path)
        return cache[route]

    version = catalog["version"]
    route_root = PreviewRoot(version) if revision else f"/api/{version}/"
    source_ref = revision or f"v{version}"
    latest = version == VERSION
    copies = ReadCopy(catalog)

    if not revision:
        aliases = ("/api/", "/api/latest/", route_root) if latest else (route_root,)

        for alias in aliases:
            assert Read(BASE + alias).canonical == f"{ORIGIN}{BASE}{route_root}en/", alias

    seen_links = set()
    pages = 0
    for language in LOCALES:
        root = f"{BASE}{route_root}{language.lower()}/"
        for topic in ["", *catalog["topics"]]:
            suffix = topic + "/" if topic else ""
            route = root + suffix
            page = Read(route)
            assert page.canonical == ORIGIN + route and page.language == language, route
            switches = {lang: f"{BASE}{route_root}{lang.lower()}/{suffix}" for lang in LOCALES}
            assert page.locales == switches, route
            assert page.alternates == {lang: ORIGIN + path for lang, path in switches.items()}, route

            if latest:
                assert Read(route.replace(route_root, "/api/latest/")).canonical == ORIGIN + route, route

            if not revision:
                other_version = ARCHIVE_VERSION if latest else VERSION
                assert f"{BASE}/api/{other_version}/{language}/" in page.links, route

            assert not [key for key, count in page.ids.items() if count > 1], route
            descriptions, definitions = [], []

            for group in catalog["topics"]:
                assert root + group + "/" in page.links, f"Missing {group} in {route}"

            for mod, module in catalog["modules"].items():
                if module["topic"] != topic:
                    continue

                copy = copies[module["domain"]]
                descriptions.append(copy["modules"][mod][language])

                for entry in module["entries"]:
                    key = entry["key"]
                    assert key in page.ids, f"Missing declaration {key} in {route}"
                    descriptions.append(copy["symbols"][key][language])

                    for term in entry["terms"]:
                        terms = copy["terms"]
                        definitions.append(terms.get(f"{key}.{term}", terms.get(term))[language])

                for constant in module["constants"]:
                    key = f"{mod}.{constant['name']}"
                    assert key in page.ids, f"Missing declaration {key} in {route}"
                    definitions.append(copy["symbols"][key][language])

                source = f"https://github.com/Fuzzy-Technologies/PriceGenerator/blob/{source_ref}/pricegenerator/{module['file']}"
                declarations = (*module["entries"], *module["constants"])
                assert all(f"{source}#L{entry['line']}" in page.links for entry in declarations), (
                    f"Missing source links in {route} ({mod})"
                )

            assert page.descriptions == descriptions, f"Wrong API descriptions in {route}"
            assert page.definitions == definitions, f"Wrong API definitions in {route}"

            for link in page.links:
                target = urlsplit(urljoin(ORIGIN + route, link))
                if target.netloc == "fuzzy-technologies.com" and target.path.startswith(BASE + "/"):
                    seen_links.add((target.path, target.fragment))
            pages += 1

    for route, fragment in sorted(seen_links):
        target = Read(route)
        if fragment:
            assert unquote(fragment) in target.ids, f"Broken target: {route}#{fragment}"
    print(f"Verified {version}: {pages} reference pages and {len(seen_links)} distinct internal link destinations.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path, help="Jekyll destination directory")
    parser.add_argument("--preview", type=Path, help="Also verify the draft from this staged Jekyll source")
    options = parser.parse_args()
    CheckSite(options.site)

    if options.preview is not None:
        CheckSite(options.site, options.preview)
