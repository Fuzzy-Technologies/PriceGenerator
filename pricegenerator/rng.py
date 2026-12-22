"""Register private random engines and the regime-model draw schemes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from random import Random
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from numpy import ndarray


DEFAULT_RNG_ENGINE = "python"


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
