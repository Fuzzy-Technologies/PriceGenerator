"""Prepare direction-independent close-path evidence for trend diagnostics."""

from typing import TYPE_CHECKING

from pricegenerator.fuzzy_diagnostics import DEFAULT_OBSERVATION_WINDOW, _WindowBalance

if TYPE_CHECKING:
    import pandas as pd


DEFAULT_SHORT_WINDOW = DEFAULT_OBSERVATION_WINDOW
DEFAULT_LONG_WINDOW = 30


def TrendPathEvidence(
    data: "pd.DataFrame", *, short_window: int = DEFAULT_SHORT_WINDOW, long_window: int = DEFAULT_LONG_WINDOW,
) -> "pd.DataFrame":
    """Return absolute close-path efficiency on two aligned trailing windows.

    An evaluation window has one price change per observed bar and therefore
    uses the close just before its first bar. A gap between recorded bars
    retains that close-to-close move. Flat windows have zero efficiency;
    warm-up and unrepresentable price moves give unavailable values.
    """

    import numpy as np
    import pandas as pd

    from pricegenerator.market_data import ValidateOHLCV

    if type(short_window) is not int or type(long_window) is not int or not 1 <= short_window < long_window:
        raise ValueError("Expected integer windows with 1 <= short_window < long_window")

    canonical = ValidateOHLCV(data)
    closes = canonical.close.to_numpy()
    short, long = np.full((2, len(closes)), np.nan)

    with np.errstate(over="ignore"):
        changes = np.diff(closes)

    for window, output in ((short_window, short), (long_window, long)):
        if window < len(closes):
            output[window:] = np.abs(_WindowBalance(changes, window))

    result = pd.DataFrame(
        {"short_efficiency": short, "long_efficiency": long},
        index=pd.DatetimeIndex(canonical.datetime).as_unit("ns"),
    )
    result.attrs.update(short_window=short_window, long_window=long_window)
    return result
