"""Parse wave shorthand shared by the terminal editor and command line."""

from pricegenerator.scenarios.spec import PhaseSpec, _MAX_BAR_COUNT


_DIRECTION = {"up": 1, "u": 1, "/": 1, "down": -1, "d": -1, "\\": -1,
              "sideways": 0, "no": 0, "n": 0, "-": 0}
_DRIFT_PER_BAR = 0.001


class WaveSyntaxError(ValueError):
    """Report a one-based phase number and a zero-based half-open character span."""

    def __init__(self, phase: int, span: tuple[int, int], reason: str) -> None:
        """Keep source coordinates independent of shell quoting or byte encoding."""

        self.phase = phase
        self.span = span
        super().__init__(f"phase {phase} at [{span[0]}, {span[1]}): {reason}")


def ParseWaves(source: str) -> tuple[PhaseSpec, ...]:
    r"""Parse comma-separated direction:bars pairs into an immutable draft.

    The equivalent inputs ``up:50,down:100,sideways:150`` and ``/:50,\:100,-:150``
    set per-bar log drift to +0.001, -0.001 and zero, respectively. These
    are stochastic directions, without guaranteed endpoint prices.

    Pass ``'/:50,\:100,-:150'`` as one argument in sh, Bash and PowerShell,
    or ``"/:50,\:100,-:150"`` in cmd. In Git Bash, prefix the command with
    ``MSYS2_ARG_CONV_EXCL='*'`` to keep the slash literal.
    """

    if not isinstance(source, str):
        raise TypeError("waves must be text")

    phases = []
    start = 0
    horizon = 0

    for number, segment in enumerate(source.split(","), start=1):
        span = (start, start + len(segment))
        direction, separator, count = segment.partition(":")
        direction = direction.strip()
        count = count.strip()

        if not separator or direction not in _DIRECTION:
            raise WaveSyntaxError(number, span, "expected up, down or sideways followed by :bars")

        if not count.isascii() or not count.isdecimal():
            raise WaveSyntaxError(number, span, "bars must be a positive decimal integer")

        # Bound conversion before int() so the interpreter's digit limit is immaterial.
        digits = count.lstrip("0")

        if not digits:
            raise WaveSyntaxError(number, span, "bars must be positive")

        if len(digits) > len(str(_MAX_BAR_COUNT)) or horizon + int(digits) > _MAX_BAR_COUNT:
            raise WaveSyntaxError(number, span, "total bars exceed the scenario limit")

        bars = int(digits)
        horizon += bars
        phases.append(PhaseSpec(bars, drift_log_return_per_bar=_DIRECTION[direction] * _DRIFT_PER_BAR))

        start = span[1] + 1

    return tuple(phases)
