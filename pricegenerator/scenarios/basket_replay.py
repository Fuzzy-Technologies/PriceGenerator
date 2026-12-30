"""Export and replay one experimental OHLCV basket in a shared artifact directory."""

from contextlib import ExitStack
from hashlib import file_digest, sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from pricegenerator._version import __version__
from pricegenerator.io import ReadCSV, _WriteCanonicalCSV
from pricegenerator.scenario import Environment, Fingerprint, _NewFingerprint, _UpdateFingerprint
from pricegenerator.scenarios.basket import BasketSpec, GenerateBasketChunks, STREAM_SCHEME, StreamSeeds, ValidateBasketFrames
from pricegenerator.scenarios.clock import CalendarFingerprint


_MANIFEST = "basket-manifest.json"


def _JSON(record: dict) -> str:
    """Encode canonical metadata independently of mapping insertion order."""

    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _Provenance(spec: BasketSpec) -> dict:
    """Record all effective inputs independently of the resulting candle bytes."""

    shared, residuals = StreamSeeds(spec)

    return {
        "spec": spec.ToDict(),
        "library_version": __version__,
        "environment": Environment(),
        "calendar_fingerprint": CalendarFingerprint(spec.clock.clock),
        "streams": {"scheme": STREAM_SCHEME, "factor_seed": shared, "residual_seeds": residuals},
    }


def _Identity(provenance: dict) -> str:
    """Identify configuration, calendar and streams even for a neutral event."""

    return sha256(b"pricegenerator-basket-provenance-v1\n" + _JSON(provenance).encode("ascii")).hexdigest()


def _ArtifactNames(spec: BasketSpec) -> dict[str, str]:
    """Assign fixed local filenames independently of user-supplied ID text."""

    return {item.instrument_id: f"instrument-{ordinal:03d}.csv" for ordinal, item in enumerate(spec.instruments)}


def _Digest(path: Path) -> str:
    """Hash exact CSV bytes for transport verification."""

    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _Materialize(spec: BasketSpec, directory: Path, chunk_size: int) -> dict:
    """Generate each CSV from canonical chunks and write provenance last."""

    paths = {identifier: directory / name for identifier, name in _ArtifactNames(spec).items()}
    digests = {identifier: _NewFingerprint() for identifier in paths}

    with ExitStack() as stack:
        streams = {identifier: stack.enter_context(path.open("w", encoding="utf-8", newline=""))
                   for identifier, path in paths.items()}

        for ordinal, batch in enumerate(GenerateBasketChunks(spec, chunk_size=chunk_size)):
            for identifier, frame in batch.items():
                _WriteCanonicalCSV(frame, streams[identifier], header=ordinal == 0)
                _UpdateFingerprint(digests[identifier], frame)

    provenance = _Provenance(spec)
    artifacts = {identifier: {"file": path.name, "rows": spec.clock.horizon, "csv_sha256": _Digest(path),
                              "ohlcv_fingerprint": digests[identifier].hexdigest()}
                 for identifier, path in paths.items()}
    manifest = {"manifest_version": 1, "provenance": provenance, "identity_sha256": _Identity(provenance),
                "artifacts": artifacts}
    (directory / _MANIFEST).write_text(_JSON(manifest) + "\n", encoding="utf-8", newline="\n")

    return manifest


def _Build(spec: BasketSpec, target: Path, chunk_size: int, expected: dict | None = None) -> dict:
    """Stage generation and verification before publishing into a new directory."""

    if target.exists() or target.is_symlink():
        raise FileExistsError(f"basket destination already exists: {target}")

    with TemporaryDirectory(prefix=".basket-", dir=target.parent) as temp:
        staging = Path(temp)
        result = _Materialize(spec, staging, chunk_size)

        if expected is not None and _JSON(result) != _JSON(expected):
            raise ValueError("basket replay output differs from the original manifest")

        target.mkdir()

        try:
            for name in (*_ArtifactNames(spec).values(), _MANIFEST):
                (staging / name).rename(target / name)

        except BaseException:
            shutil.rmtree(target)
            raise

    return result


def ExportBasket(spec: BasketSpec, destination: str | Path, *, chunk_size: int = 10_000) -> dict:
    """Create one CSV per instrument and a common manifest in a new directory."""

    if type(spec) is not BasketSpec:
        raise TypeError("expected an experimental BasketSpec")

    return _Build(spec, Path(destination), chunk_size)


def _UniqueObject(pairs: list[tuple[str, object]]) -> dict:
    """Reject ambiguous JSON input even when repeated keys have equal values."""

    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate basket manifest key: {key}")

        result[key] = value

    return result


def _VerifiedArtifacts(directory: Path) -> tuple[BasketSpec, dict, dict]:
    """Verify provenance, original artifact bytes, canonical values and alignment."""

    manifest_path = directory / _MANIFEST

    if manifest_path.is_symlink():
        raise ValueError("basket manifest must be a regular file, not a symlink")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"), object_pairs_hook=_UniqueObject)

    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid experimental basket manifest JSON") from error

    if (type(manifest) is not dict or set(manifest) != {"manifest_version", "provenance", "identity_sha256", "artifacts"}
            or type(manifest["manifest_version"]) is not int or manifest["manifest_version"] != 1
            or type(manifest["provenance"]) is not dict):
        raise ValueError("unsupported experimental basket manifest")

    provenance = manifest["provenance"]

    if manifest["identity_sha256"] != _Identity(provenance) or "spec" not in provenance:
        raise ValueError("basket manifest identity differs from its declared inputs")

    spec = BasketSpec.FromDict(provenance["spec"])

    if _JSON(provenance) != _JSON(_Provenance(spec)):
        raise ValueError("basket manifest model, streams, calendar or runtime does not match")

    files = _ArtifactNames(spec)
    artifacts = manifest["artifacts"]

    if type(artifacts) is not dict or set(artifacts) != set(files):
        raise ValueError("basket manifest artifact IDs do not match the basket")

    frames = {}

    for identifier, name in files.items():
        record = artifacts[identifier]

        if (type(record) is not dict or set(record) != {"file", "rows", "csv_sha256", "ohlcv_fingerprint"}
                or record["file"] != name or type(record["rows"]) is not int or record["rows"] != spec.clock.horizon):
            raise ValueError(f"{identifier} has an invalid artifact record")

        path = directory / name

        if not path.is_file() or path.is_symlink() or _Digest(path) != record["csv_sha256"]:
            raise ValueError(f"{identifier} CSV is missing or its byte digest differs")

        frames[identifier] = ReadCSV(path)

        if Fingerprint(frames[identifier]) != record["ohlcv_fingerprint"]:
            raise ValueError(f"{identifier} canonical OHLCV fingerprint differs")

    return spec, manifest, ValidateBasketFrames(spec, frames)


def ReadBasket(source: str | Path) -> tuple[BasketSpec, dict, dict]:
    """Read verified provenance and already aligned canonical frames."""

    return _VerifiedArtifacts(Path(source))


def ReplayBasket(source: str | Path, destination: str | Path, *, spec: BasketSpec | None = None,
                 chunk_size: int = 10_000) -> dict:
    """Verify the original bundle and regenerate it exactly in a new directory."""

    recorded, manifest, _ = ReadBasket(source)

    if spec is not None and (type(spec) is not BasketSpec or _JSON(spec.ToDict()) != _JSON(recorded.ToDict())):
        raise ValueError("supplied basket specification differs from recorded replay inputs")

    return _Build(recorded, Path(destination), chunk_size, manifest)
