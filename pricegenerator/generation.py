"""Generate canonical market data using private random state and explicit inputs."""

import numpy as np
import pandas as pd

from pricegenerator.config import GenerationConfig
from pricegenerator.models import GenerateBatches, GenerateRows
from pricegenerator.rng import DEFAULT_RNG_ENGINE


OHLCV_COLUMNS = ["datetime", "open", "high", "low", "close", "volume"]


def Generate(config: GenerationConfig) -> pd.DataFrame:
    """Return validated canonical OHLCV without consuming global random state."""

    from pricegenerator.market_data import TimestampRange, ValidateOHLCV

    if not isinstance(config, GenerationConfig):
        raise TypeError("Generate requires a GenerationConfig")

    if config.rng_engine == DEFAULT_RNG_ENGINE:
        values = GenerateRows(config)

    else:
        values = np.empty((config.horizon, len(OHLCV_COLUMNS) - 1), dtype=np.float64)
        offset = 0

        for batch in GenerateBatches(config):
            values[offset:offset + len(batch)] = batch
            offset += len(batch)

        if offset != config.horizon:
            raise RuntimeError("The generation model stopped before the configured horizon")

    prices = pd.DataFrame(values, columns=OHLCV_COLUMNS[1:], dtype="float64")
    timestamps = TimestampRange(config.start, config.horizon, config.timeframe_seconds)
    prices.insert(0, "datetime", timestamps)

    return ValidateOHLCV(prices, timeframe_seconds=config.timeframe_seconds, allow_gaps=False)
