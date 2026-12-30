"""Expose the observable evidence that can lead to neutral directional pressure."""

from typing import TYPE_CHECKING

from pricegenerator.fuzzy_diagnostics import DEFAULT_OBSERVATION_WINDOW, _DirectionalMoves, _WindowBalance

if TYPE_CHECKING:
    import pandas as pd


def DirectionalEvidence(data: "pd.DataFrame", *, observation_window: int = DEFAULT_OBSERVATION_WINDOW) -> "pd.DataFrame":
    """Return pre-inference directional balances, opposition and move origins.

    A window uses one close change and one body per recorded bar. Equal
    previous closes and opens throughout a window mark a shared origin,
    so the two balances describe the same series of signed movements.
    """

    import numpy as np
    import pandas as pd

    from pricegenerator.market_data import ValidateOHLCV

    if type(observation_window) is not int or observation_window < 1:
        raise ValueError("observation_window must be a positive integer")

    canonical = ValidateOHLCV(data)
    closes = canonical.close.to_numpy()
    opens = canonical.open.to_numpy()
    path, body, opposition = np.full((3, len(closes)), np.nan)
    same_origins = pd.array([pd.NA] * len(closes), dtype="boolean")
    path_moved = same_origins.copy()
    body_moved = same_origins.copy()
    window = observation_window

    if window < len(closes):
        close_moves, body_moves = _DirectionalMoves(opens, closes)
        path[window:] = _WindowBalance(close_moves, window)
        body[window:] = _WindowBalance(body_moves, window)
        path_valid = np.isfinite(path)
        body_valid = np.isfinite(body)
        ready = path_valid & body_valid
        opposed = ((path < 0) & (body > 0)) | ((path > 0) & (body < 0))
        opposition[ready] = np.where(opposed[ready], np.minimum(np.abs(path[ready]), np.abs(body[ready])), 0)
        windows = np.lib.stride_tricks.sliding_window_view
        same_origins[window:] = windows(opens[1:] == closes[:-1], window).all(axis=1)
        path_moved[path_valid] = windows(close_moves != 0, window).any(axis=1)[path_valid[window:]]
        body_moved[body_valid] = windows(body_moves != 0, window).any(axis=1)[body_valid[window:]]

    result = pd.DataFrame(
        {"path_efficiency": path, "body_balance": body, "opposition": opposition, "same_move_origins": same_origins,
         "path_has_movement": path_moved, "body_has_movement": body_moved},
        index=pd.DatetimeIndex(canonical.datetime).as_unit("ns"),
    )
    result.attrs["observation_window"] = window
    return result
