"""Register private random engines and versioned stochastic draw schemes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import math
from random import Random
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from numpy import ndarray


DEFAULT_RNG_ENGINE = "python"
WAVES_RNG_ID = "numpy.Philox"
WAVES_DRAW_SCHEME = "waves-philox-instrument-bar-innovation-v1"
WAVE_INNOVATIONS = (
    ("gap-occurrence", 1), ("gap-normal", 2), ("body-normal", 2),
    ("upper-wick-occurrence", 1), ("upper-wick-normal", 2),
    ("lower-wick-occurrence", 1), ("lower-wick-normal", 2), ("volume-normal", 2),
)


class CandleRNG(Protocol):
    """Draw scalar uniforms and Gaussians for the regime model."""

    def random(self) -> float:
        """Draw a uniform value from [0, 1)."""

    def gauss(self, mu: float, sigma: float) -> float:
        """Draw a Gaussian value with the specified location and scale."""


class _PCG64:
    """Use independent PCG64 substreams for uniform and normal variates."""

    def __init__(self, seed: int) -> None:
        """Initialize both substreams, including a separate namespace for negative seeds."""

        from numpy.random import Generator, PCG64, SeedSequence

        entropy = SeedSequence(abs(seed), spawn_key=(1,) if seed < 0 else ())
        uniform_seed, normal_seed = entropy.spawn(2)
        self._uniform = Generator(PCG64(uniform_seed))
        self._normal = Generator(PCG64(normal_seed))

    def random(self) -> float:
        """Draw the next uniform value in candle order."""

        return self._uniform.random()

    def gauss(self, mu: float, sigma: float) -> float:
        """Draw the next normal value in candle order."""

        return mu + sigma * self._normal.standard_normal()

    def DrawBatch(self, size: int) -> tuple[ndarray, ndarray]:
        """Fill the four uniform and five normal columns in candle order."""

        return self._uniform.random((size, 4)), self._normal.standard_normal((size, 5))


class WavesRNG:
    """Draw independent Philox innovations indexed by bar ordinal.

    Each stream uses a SHA-256-derived 128-bit key from its seed, Unicode
    instrument identifier and innovation name. Philox emits four raw words
    per counter. Bernoulli uniforms consume one word per ordinal. Box-Muller
    normals consume two, including when a model control disables the event.
    """

    def __init__(self, seed: int, instrument_id: str, *, start_bar: int = 0):
        """Seek directly to a starting ordinal without consuming earlier bars."""

        from numpy.random import Philox

        if type(seed) is not int or not isinstance(instrument_id, str) or not instrument_id.strip():
            raise ValueError("waves RNG requires an integer seed and nonempty instrument_id")

        if type(start_bar) is not int or start_bar < 0:
            raise ValueError("start_bar must be a nonnegative integer")

        streams = []

        for innovation, width in WAVE_INNOVATIONS:
            # ASCII JSON escapes Unicode consistently and keeps the key fields disjoint.
            inputs = json.dumps([seed, instrument_id, innovation], ensure_ascii=True, separators=(",", ":")).encode("ascii")
            digest = hashlib.sha256(WAVES_DRAW_SCHEME.encode("ascii") + b"\n" + inputs).digest()
            key = int.from_bytes(digest[:16], byteorder="little")
            counter, lane = divmod(start_bar * width, 4)
            stream = Philox(key=key, counter=counter)

            if lane:
                stream.random_raw(lane)

            streams.append((stream, width))

        self._streams = tuple(streams)

    def DrawBatch(self, size: int) -> ndarray:
        """Return ordinal-aligned uniforms and normals in WAVE_INNOVATIONS order."""

        import numpy as np

        if type(size) is not int or size < 1:
            raise ValueError("innovation batch size must be a positive integer")

        values = np.empty((size, len(self._streams)), dtype=np.float64)

        for index, (stream, width) in enumerate(self._streams):
            # The midpoint of each 52-bit bin is exactly representable and never 0 or 1.
            raw = stream.random_raw(size * width)
            uniforms = ((raw >> 12).astype(np.float64) + 0.5) * 2.0 ** -52

            if width == 1:
                values[:, index] = uniforms

            else:
                values[:, index] = np.fromiter(
                    (math.sqrt(-2.0 * math.log(first)) * math.cos(math.tau * second)
                     for first, second in zip(uniforms[::2], uniforms[1::2], strict=True)),
                    dtype=np.float64, count=size,
                )

        return values


@dataclass(frozen=True)
class RNGEngine:
    """Bind an engine implementation to its replay identifiers."""

    identity: str
    draw_scheme: str
    create: Callable[[int], CandleRNG]


_ENGINES = {
    DEFAULT_RNG_ENGINE: RNGEngine("python.random.Random/MT19937", "regime-python-interleaved-v1", Random),
    "pcg64": RNGEngine("numpy.PCG64", "regime-pcg64-split-streams-v1", _PCG64),
}
RNG_ENGINE_CHOICES = tuple(_ENGINES)


def GetRNGEngine(name: str) -> RNGEngine:
    """Return the named adapter or list the supported configuration values."""

    if not isinstance(name, str) or name not in _ENGINES:
        raise ValueError(f"Unknown rng_engine {name!r}; supported choices: {', '.join(RNG_ENGINE_CHOICES)}")

    return _ENGINES[name]
