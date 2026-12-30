"""Generate the tagged API reference or a local development preview."""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from .release_verify import ReadVersion

else:
    from release_verify import ReadVersion


ROOT = Path(__file__).resolve().parents[1]
RELEASES = json.loads((ROOT / "_data/api_releases.json").read_text(encoding="utf-8"))
VERSION = RELEASES["current"]
ARCHIVE_VERSION = RELEASES["archive"]
LOCALES = ("en", "ru")
PREVIEW_CATALOG = Path("_data/api_draft.json")
PREVIEW_COPY = Path("_data/api_draft_copy.json")
# Each public module belongs to one reading topic and one editorial glossary.
TOPICS = {
    "generation": ("market", ("config", "generation", "models", "streaming", "registry")),
    "market-data": ("market", ("market_data", "io", "scenario")),
    "alternative-models": ("market", ("extended_models",)),
    "analysis": ("research", ("analysis", "fuzzy_diagnostics")),
    "monte-carlo": ("research", ("monte_carlo",)),
    "calibration": ("research", ("calibration", "evaluation")),
    "indicators": ("chart", ("indicators",)),
    "charts": ("chart", ("rendering.api", "rendering.adapters", "rendering.interactive",
                         "rendering.static", "rendering.exports", "rendering.theme")),
    "chart-types": ("chart", ("rendering.spec",)),
    "cli": ("chart", ("cli", "rendering.__main__")),
}


def CatalogPath(version: str) -> Path:
    """Return the inventory path shared by the generator and the Jekyll site."""

    return Path(f"_data/api_{version.replace('.', '_')}.json")


def PackageSources(package: Path | None, version: str = VERSION) -> dict[str, str]:
    """Read the released source tree without importing the library or optional extras."""

    if package:
        return {p.relative_to(package).as_posix(): p.read_text(encoding="utf-8")
                for p in sorted(package.rglob("*.py"))}

    tree = f"v{version}:pricegenerator"
    paths = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", tree],
                                    cwd=ROOT, text=True).splitlines()
    return {path: subprocess.check_output(["git", "show", f"{tree}/{path}"], cwd=ROOT,
                                          encoding="utf-8") for path in paths if path.endswith(".py")}


def FunctionArguments(args: ast.arguments) -> tuple[list[str], list[str]]:
    """Retain keyword-only markers, optional values and annotations from the declaration."""
    parts, names = [], []
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults

    def Add(arg: ast.arg, default: ast.expr | None = None, prefix: str = "") -> None:
        if arg.arg in ("cls", "self"):
            return
        names.append(arg.arg)
        part = prefix + ast.unparse(arg)
        if default is not None:
            part += (" = " if arg.annotation else "=") + ast.unparse(default)
        parts.append(part)

    for index, (arg, default) in enumerate(zip(positional, defaults), 1):
        Add(arg, default)
        if index == len(args.posonlyargs):
            parts.append("/")
    if args.vararg:
        Add(args.vararg, prefix="*")
    elif args.kwonlyargs:
        parts.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        Add(arg, default)
    if args.kwarg:
        Add(args.kwarg, prefix="**")
    return parts, names


def Entry(node: ast.FunctionDef | ast.ClassDef, module: str, parent: str = "") -> dict:
    """Describe one callable, including the generated constructor of a dataclass."""
    name = f"{parent}.{node.name}" if parent else node.name
    returns = ""
    if isinstance(node, ast.FunctionDef):
        parts, names = FunctionArguments(node.args)
        kind = "method" if parent else "function"
        if node.returns:
            returns = " -> " + ast.unparse(node.returns)
    else:
        fields = [s for s in node.body if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)]
        if module.startswith("scenarios."):
            fields = [
                item for item in fields if not item.target.id.startswith("_")
                and not (isinstance(item.value, ast.Call) and any(
                    kw.arg == "init" and isinstance(kw.value, ast.Constant) and kw.value.value is False
                    for kw in item.value.keywords
                ))
            ]

        parts = [ast.unparse(field) for field in fields]
        names = [field.target.id for field in fields]
        kind = "class"

    signature = f"{name}({', '.join(parts)}){returns}"
    if len(signature) > 95 and parts:
        signature = name + "(\n    " + ",\n    ".join(parts) + ",\n)" + returns
    if isinstance(node, ast.ClassDef) and node.bases:
        signature = "class " + name + "(" + ", ".join(map(ast.unparse, node.bases)) + ")"
    return {"key": f"{module}.{name}", "name": name, "kind": kind, "signature": signature,
            "terms": names, "line": node.lineno}


def Inventory(sources: dict[str, str], version: str = VERSION) -> dict:
    """Index the public definitions and resolve the package import facades."""
    modules, aliases = {}, {}
    public_paths = {path for path in sources if not any(piece.startswith("_") for piece in path.split("/"))}
    public_paths.add("rendering/__main__.py")
    topics = TOPICS.copy()

    if version != ARCHIVE_VERSION:
        # Document the supported launcher and keep the terminal and RNG internals private.
        public_paths = {path for path in public_paths if path != "rng.py" and not path.startswith("workbench/")}
        public_paths.add("workbench/__main__.py")
        domain, cli = topics["cli"]
        topics["cli"] = (domain, (*cli, "workbench.__main__"))

        if "csv_streaming.py" in sources:
            domain, market_data = topics["market-data"]
            topics["market-data"] = (domain, (*market_data, "csv_streaming"))

    scenarios = tuple(sorted(path[:-3].replace("/", ".") for path in public_paths if path.startswith("scenarios/")))

    if scenarios:
        topics["scenarios"] = ("scenarios", scenarios)

    diagnostics = tuple(name for name in ("trend_diagnostics", "volume_diagnostics", "directional_evidence")
                        if f"{name}.py" in sources)

    if diagnostics:
        domain, studies = topics["analysis"]
        topics["analysis"] = (domain, (*studies, *diagnostics))

    if "rendering/similarity.py" in sources:
        domain, charts = topics["charts"]
        topics["charts"] = (domain, (*charts, "rendering.similarity"))

    for topic, (domain, module_ids) in topics.items():
        for module in module_ids:
            path = module.replace(".", "/") + ".py"
            public_paths.remove(path)
            body = ast.parse(sources[path]).body
            entries, constants = [], []
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
                    entries.append(Entry(node, module))
                    if isinstance(node, ast.ClassDef):
                        entries.extend(Entry(member, module, node.name) for member in node.body
                                       if isinstance(member, ast.FunctionDef) and not member.name.startswith("_"))
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                    key = node.targets[0].id
                    if key.isupper() and not key.startswith("_"):
                        value = ast.unparse(node.value)
                        constants.append({"name": key, "line": node.lineno,
                                          "value": value if len(value) <= 135 else ""})
            modules[module] = {"topic": topic, "domain": domain, "file": path,
                               "entries": entries, "constants": constants}
    if public_paths:
        raise ValueError(f"Unassigned public modules: {sorted(public_paths)}")

    facades = [("pricegenerator", "__init__.py"), ("pricegenerator.rendering", "rendering/__init__.py")]

    if "scenarios/__init__.py" in sources:
        facades.append(("pricegenerator.scenarios", "scenarios/__init__.py"))

    for facade, path in facades:
        imports, exports, lazy = {}, [], {}
        for node in ast.parse(sources[path]).body:
            if isinstance(node, ast.ImportFrom):
                prefix = facade.removeprefix("pricegenerator.") + "." if node.level and facade != "pricegenerator" else ""
                target = prefix + (node.module or "").removeprefix("pricegenerator.")
                imports.update({item.asname or item.name: f"{target}.{item.name}" for item in node.names})
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == "_EXPORTS":
                    lazy = ast.literal_eval(node.value)
                    for name, (module, member) in lazy.items():
                        imports[name] = f"{module}.{member}"
                elif node.targets[0].id == "__all__":
                    for item in node.value.elts:
                        if isinstance(item, ast.Starred):
                            if item.value.id != "_EXPORTS":
                                raise ValueError(f"Unknown export group: {ast.unparse(item)}")
                            exports.extend(lazy)
                        else:
                            exports.append(ast.literal_eval(item))
        for name in exports:
            aliases[f"{facade}.{name}"] = imports[name]
    return {"version": version, "topics": list(topics), "modules": modules, "aliases": aliases}


def PreviewRoot(version: str) -> str:
    """Place the draft at a development-only route derived from the version literal."""

    match = re.fullmatch(r"(\d+\.\d+\.\d+)\.dev\d+", version)

    if match is None:
        raise ValueError(f"API preview requires a development version, found {version!r}")

    return f"/api/preview/{match[1]}/"


def PreviewRevision() -> str:
    """Identify the checked-in Python source used in draft links."""

    changed = subprocess.check_output(["git", "status", "--porcelain", "--", "pricegenerator"], cwd=ROOT, text=True)

    if changed:
        raise ValueError("API preview needs clean package sources for exact source links")

    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def OutputFiles(catalog: dict, root: Path = ROOT, *, revision: str = "") -> dict[Path, str]:
    """Create the versioned data file and the matching locales and latest aliases."""

    version = catalog["version"]
    route_root = PreviewRoot(version) if revision else f"/api/{version}/"
    catalog_path = PREVIEW_CATALOG if revision else CatalogPath(version)
    files = {root / catalog_path: json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"}

    for locale in LOCALES:
        prefix = locale.lower()

        for topic in ("index", *catalog["topics"]):
            suffix = "" if topic == "index" else topic + "/"
            route = f"{route_root}{prefix}/{suffix}"
            front_matter = f"---\nlayout: api\nlang: {locale}\napi_topic: {topic}\npermalink: {route}\n"

            if revision:
                front_matter += f"api_root: {route_root}\napi_source_ref: {revision}\n"

            else:
                front_matter += f"api_version: {version}\n"
                aliases = [f"/api/latest/{prefix}/{suffix}"] if version == VERSION else []

                if topic == "index" and locale == "en":
                    if version == VERSION:
                        aliases.extend(("/api/", "/api/latest/"))

                    aliases.append(route_root)

                if aliases:
                    front_matter += "redirect_from:\n" + "".join(f"  - {alias}\n" for alias in aliases)

            files[root / route.strip("/") / "index.html"] = front_matter + "---\n"

    return files


def ReadCopy(catalog: dict) -> dict:
    """Read the editorial glossary for the topics used in the inventory."""

    domains = {module["domain"] for module in catalog["modules"].values()}
    copies = {domain: json.loads((ROOT / f"_data/api_copy/{domain}.json").read_text(encoding="utf-8"))
              for domain in sorted(domains)}

    if catalog["version"] != ARCHIVE_VERSION:
        override_path = CatalogPath(VERSION).with_stem(CatalogPath(VERSION).stem + "_copy")
        overrides = json.loads((ROOT / override_path).read_text(encoding="utf-8"))

        for domain, sections in overrides.items():
            for section, entries in sections.items():
                copies[domain][section].update(entries)

    return copies


def CheckCopy(catalog: dict, copies: dict | None = None) -> None:
    """Require copy in both supported languages for every release declaration and parameter."""

    if copies is None:
        copies = ReadCopy(catalog)

    def Require(entries: dict, key: str) -> None:
        translations = entries.get(key, {})
        if set(translations) != set(LOCALES) or not all(isinstance(t, str) and t.strip()
                                                       for t in translations.values()):
            raise ValueError(f"Incomplete API translation: {key}")

    for mod, module in catalog["modules"].items():
        copy = copies[module["domain"]]
        Require(copy["modules"], mod)
        for constant in module["constants"]:
            Require(copy["symbols"], mod + "." + constant["name"])
        for entry in module["entries"]:
            Require(copy["symbols"], entry["key"])
            for name in entry["terms"]:
                qualified = entry["key"] + "." + name
                Require(copy["terms"], qualified if qualified in copy["terms"] else name)


def WritePreview(destination: Path) -> None:
    """Stage a bilingual draft beside a local copy of the stable site."""

    destination = destination.resolve()

    if destination.is_relative_to(ROOT) or not (destination / "_config.yml").is_file():
        raise ValueError("API preview needs a staged Jekyll source directory outside the checkout")

    package = ROOT / "pricegenerator"
    revision = PreviewRevision()
    version = ReadVersion(package / "_version.py")
    PreviewRoot(version)
    catalog = Inventory(PackageSources(package), version)
    copies = ReadCopy(catalog)
    CheckCopy(catalog, copies)
    files = OutputFiles(catalog, destination, revision=revision)
    files[destination / PREVIEW_COPY] = json.dumps(copies, indent=2, ensure_ascii=False) + "\n"

    for path in files:
        if path.resolve() != path or path.exists():
            raise ValueError(f"API preview will not overwrite or follow a link at {path}")

    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)

        with path.open("x", encoding="utf-8") as output:
            output.write(content)

    print(f"Staged {version} API preview from {revision} at {destination}")


def Main() -> int:
    """Refresh files, or check that the committed version matches the release tag."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, help="Read an unpacked wheel's pricegenerator directory")
    parser.add_argument("--check", action="store_true", help="Report stale or missing files without writing")
    parser.add_argument("--check-copy", action="store_true", help="Check translations and routes in a shallow checkout")
    parser.add_argument("--preview", type=Path, help="Write the development draft into a staged Jekyll source")
    options = parser.parse_args()

    if options.preview is not None:
        if options.package is not None or options.check or options.check_copy:
            parser.error("--preview uses the working tree and stages a separate draft")

        try:
            WritePreview(options.preview)

        except ValueError as error:
            parser.error(str(error))

        return 0

    generated = {}
    unexpected_routes = set()

    for version in (ARCHIVE_VERSION, VERSION):
        package = options.package if version == VERSION else None

        if options.check_copy or (version == ARCHIVE_VERSION and options.package is not None):
            catalog = json.loads((ROOT / CatalogPath(version)).read_text(encoding="utf-8"))

        else:
            catalog = Inventory(PackageSources(package, version), version)

        if catalog["version"] != version:
            raise ValueError(f"Expected API inventory version {version}, found {catalog['version']}")

        CheckCopy(catalog)
        generated.update(OutputFiles(catalog))
        unexpected_routes.update(set((ROOT / "api" / version).rglob("*.html")) - generated.keys())

    for path in sorted(unexpected_routes):
        print(f"Unexpected API route: {path.relative_to(ROOT)}")

    stale = []

    for path, content in generated.items():
        if path.exists() and path.read_text(encoding="utf-8") == content:
            continue
        if options.check or options.check_copy:
            stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    for path in stale:
        print(f"Out of date: {path}")

    return int(bool(stale or unexpected_routes))


if __name__ == "__main__":
    raise SystemExit(Main())
