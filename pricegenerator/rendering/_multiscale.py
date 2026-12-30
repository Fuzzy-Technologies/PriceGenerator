"""Pack original chart observations for bounded offline viewport rendering."""

from base64 import b64encode
from dataclasses import asdict, fields, replace
from datetime import datetime, timezone
import math
from struct import Struct

from .spec import SCHEMA_VERSION, ChartSpec


MAX_ROWS = 1_000_000
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_FUZZY_ROWS = 25_000
FALLBACK_ROWS = 1000
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def FitMultiscale(spec: ChartSpec) -> tuple[ChartSpec, str]:
    """Use a clearly announced exact tail when the full source exceeds limits."""

    count = len(spec.candles)
    width = 6 + len(spec.series)

    if count <= MAX_FUZZY_ROWS:
        width += 6

    if count <= MAX_ROWS and count * width * 8 <= MAX_SOURCE_BYTES:
        return spec, ""

    start = max(0, count - FALLBACK_ROWS)
    tail = replace(spec, candles=spec.candles[start:],
                   series=tuple(replace(series, values=series.values[start:]) for series in spec.series),
                   markers=tuple(replace(marker, candle_index=marker.candle_index - start)
                                 for marker in spec.markers if marker.candle_index >= start), summary=())
    notice = (f"Full source exceeds the multiscale limit. Showing the last {len(tail.candles):,} of {count:,} original "
              "candles. Earlier observations are outside this file.")

    return tail, notice


def _Milliseconds(timestamp: str) -> int:
    """Convert validated UTC timestamps to exact browser milliseconds."""

    delta = datetime.fromisoformat(timestamp) - _EPOCH

    return delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000


def PackMultiscale(spec: ChartSpec, fuzzy: tuple) -> tuple[dict, str]:
    """Write original Float64 rows and JSON presentation metadata independently."""

    columns = tuple(series.values for series in spec.series) + tuple(column for mode in fuzzy for column in mode)
    record = Struct("<" + "d" * (6 + len(columns)))
    packed = bytearray(len(spec.candles) * record.size)

    for index, candle in enumerate(spec.candles):
        readings = [column[index] for column in columns]
        record.pack_into(packed, index * record.size, _Milliseconds(candle.datetime), candle.open, candle.high, candle.low,
                         candle.close, candle.volume, *(math.nan if value is None else value for value in readings))

    metadata = {field.name: getattr(spec, field.name) for field in fields(spec)
                if field.name not in {"candles", "series", "markers"}}
    metadata["schema_version"] = SCHEMA_VERSION
    metadata["series"] = [{field.name: getattr(series, field.name) for field in fields(series) if field.name != "values"}
                          for series in spec.series]
    metadata["markers"] = [asdict(marker) for marker in spec.markers]
    metadata["fuzzy"] = bool(fuzzy)

    return metadata, b64encode(packed).decode("ascii")
