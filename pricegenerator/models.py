"""Implement the fixed random-consumption contracts of the stochastic models."""

from itertools import islice
import math
from typing import TYPE_CHECKING, Callable, Iterator

import numpy as np

from pricegenerator.config import COUNT_MODEL_ID, GenerationConfig
from pricegenerator.rng import CandleRNG, GetRNGEngine, WavesRNG, _PCG64


if TYPE_CHECKING:
    from pricegenerator.scenarios.plan import ScenarioPlan
    from pricegenerator.scenarios.spec import EventSpec


DEFAULT_BATCH_SIZE = 65_536
_WAVE_EVENT_DEFAULTS = {"opening_gap": 0.0, "volatility_multiplier": 1.0, "volume_multiplier": 1.0}


def _Reflect(value: float, lower: float, upper: float) -> float:
    """Reflect an arbitrary log-price proposal within two finite boundaries."""

    if lower <= value <= upper:
        return value

    width = upper - lower
    position = (value - lower) % (2 * width)

    return lower + (position if position <= width else 2 * width - position)


def GenerateRows(config: GenerationConfig, rng: CandleRNG | None = None) -> Iterator[tuple[float, float, float, float, float]]:
    """Yield OHLCV with continuous opens and independently sampled bounded wicks.

    Each candle consumes a regime uniform, Gaussian return, shock uniform and
    Gaussian shock (even when inactive), then independent upper/lower wick
    uniforms and Gaussian wicks, and Gaussian volume
    innovation, in that order. The draw scheme determines how those variates
    are sampled. Changing the equations requires a new model ID.
    Activity uses the realized reflected return, normalized by current regime
    volatility and capped at ten, so extreme proposals cannot overflow volume.
    """

    if rng is None:
        rng = GetRNGEngine(config.rng_engine).create(config.seed)

    lower, upper = math.log(config.price_floor), math.log(config.price_ceiling)
    log_close = math.log(config.initial_price)
    previous_close = config.initial_price
    stressed = False
    log_volume_noise = 0.0
    volume_innovation = config.volume_sigma * math.sqrt(1 - config.volume_persistence ** 2)
    log_volume_base, log_volume_ceiling = math.log(config.volume_base), math.log(config.volume_ceiling)
    count_ceiling = int(config.volume_ceiling) if config.model == COUNT_MODEL_ID else None

    for _ in range(config.horizon):
        if rng.random() >= config.regime_persistence:
            stressed = not stressed

        sigma = config.volatility * (config.regime_scale if stressed else 1)
        innovation = rng.gauss(0, 1)
        shock_active = rng.random() < config.shock_probability
        shock = rng.gauss(0, 1)
        proposed_return = config.drift + sigma * innovation + config.volatility * config.shock_scale * shock * shock_active
        log_open = log_close
        log_close = _Reflect(log_open + proposed_return, lower, upper)
        upper_outlier = rng.random() < config.wick_outlier_probability
        upper_wick = abs(rng.gauss(0, 1)) * sigma * config.wick_scale * (config.wick_outlier_scale if upper_outlier else 1)
        lower_outlier = rng.random() < config.wick_outlier_probability
        lower_wick = abs(rng.gauss(0, 1)) * sigma * config.wick_scale * (config.wick_outlier_scale if lower_outlier else 1)
        log_volume_noise = config.volume_persistence * log_volume_noise + volume_innovation * rng.gauss(0, 1)
        activity = min(abs(log_close - log_open) / sigma, 10.0) if sigma else 0.0
        volume_log = log_volume_base + log_volume_noise + config.volume_return_coupling * activity
        open_price = previous_close
        close_price = open_price if log_close == log_open else min(config.price_ceiling, max(config.price_floor, math.exp(log_close)))
        high = max(open_price, close_price) if upper_wick == 0 else min(config.price_ceiling, max(open_price, close_price, math.exp(min(upper, max(log_open, log_close) + upper_wick))))
        low = min(open_price, close_price) if lower_wick == 0 else max(config.price_floor, min(open_price, close_price, math.exp(max(lower, min(log_open, log_close) - lower_wick))))
        volume = min(config.volume_ceiling, math.exp(max(-700.0, min(log_volume_ceiling, volume_log))))
        if count_ceiling is not None:
            volume = max(1, min(count_ceiling, round(volume)))

        previous_close = close_price

        yield open_price, high, low, close_price, volume


def _Exp(values: np.ndarray) -> np.ndarray:
    """Use the scalar model's binary64 exponentiation at every batch alignment."""

    return np.fromiter(map(math.exp, values.tolist()), dtype=np.float64, count=values.size)


def _PCG64Batches(config: GenerationConfig, rng: _PCG64, batch_size: int) -> Iterator[np.ndarray]:
    """Vectorize independent operations while carrying both serial recurrences."""

    lower, upper = math.log(config.price_floor), math.log(config.price_ceiling)
    log_close = math.log(config.initial_price)
    previous_close = config.initial_price
    stressed = False
    log_volume_noise = 0.0
    volume_innovation = config.volume_sigma * math.sqrt(1 - config.volume_persistence ** 2)
    log_volume_base, log_volume_ceiling = math.log(config.volume_base), math.log(config.volume_ceiling)

    for offset in range(0, config.horizon, batch_size):
        size = min(batch_size, config.horizon - offset)
        uniforms, normals = rng.DrawBatch(size)
        regime_draw, shock_draw, upper_draw, lower_draw = uniforms.T
        innovation, shock, upper_wick_draw, lower_wick_draw, volume_draw = normals.T
        switches = regime_draw >= config.regime_persistence
        switches[0] ^= stressed
        regimes = np.logical_xor.accumulate(switches)
        stressed = bool(regimes[-1])

        # Subnormal products can round to zero and large activity ratios saturate below.
        with np.errstate(under="ignore", over="ignore"):
            sigmas = config.volatility * np.where(regimes, config.regime_scale, 1.0)
            proposals = (config.drift + sigmas * innovation
                         + config.volatility * config.shock_scale * shock * (shock_draw < config.shock_probability))
            innovations = volume_innovation * volume_draw
            log_closes = np.empty(size)
            log_noises = np.empty(size)
            initial_log_open = log_close

            for index, (proposal, noise) in enumerate(zip(proposals.tolist(), innovations.tolist())):
                log_close = _Reflect(log_close + proposal, lower, upper)
                log_volume_noise = config.volume_persistence * log_volume_noise + noise
                log_closes[index] = log_close
                log_noises[index] = log_volume_noise

            log_opens = np.empty(size)
            log_opens[0], log_opens[1:] = initial_log_open, log_closes[:-1]
            activity = np.zeros(size)
            np.divide(abs(log_closes - log_opens), sigmas, out=activity, where=sigmas != 0)
            volume_logs = log_volume_base + log_noises + config.volume_return_coupling * np.minimum(activity, 10.0)
            upper_wicks = abs(upper_wick_draw) * sigmas * config.wick_scale * np.where(
                upper_draw < config.wick_outlier_probability, config.wick_outlier_scale, 1.0,
            )
            lower_wicks = abs(lower_wick_draw) * sigmas * config.wick_scale * np.where(
                lower_draw < config.wick_outlier_probability, config.wick_outlier_scale, 1.0,
            )

        closes = np.clip(_Exp(log_closes), config.price_floor, config.price_ceiling)
        changed = log_closes != log_opens
        first_change = np.argmax(changed)
        closes[:first_change if changed[first_change] else size] = previous_close
        opens = np.empty(size)
        opens[0], opens[1:] = previous_close, closes[:-1]
        previous_close = closes[-1]

        body_high = np.maximum(opens, closes)
        body_low = np.minimum(opens, closes)
        highs = np.clip(_Exp(np.minimum(upper, np.maximum(log_opens, log_closes) + upper_wicks)), body_high, config.price_ceiling)
        lows = np.clip(_Exp(np.maximum(lower, np.minimum(log_opens, log_closes) - lower_wicks)), config.price_floor, body_low)
        np.copyto(highs, body_high, where=upper_wicks == 0)
        np.copyto(lows, body_low, where=lower_wicks == 0)
        volumes = np.minimum(config.volume_ceiling, _Exp(np.clip(volume_logs, -700.0, log_volume_ceiling)))

        if config.model == COUNT_MODEL_ID:
            volumes = np.clip(np.rint(volumes), 1, config.volume_ceiling)

        yield np.column_stack((opens, highs, lows, closes, volumes))


def GenerateBatches(config: GenerationConfig, *, batch_size: int = DEFAULT_BATCH_SIZE) -> Iterator[np.ndarray | list]:
    """Generate numeric OHLCV blocks with the selected engine and continuous state."""

    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    rng = GetRNGEngine(config.rng_engine).create(config.seed)

    if isinstance(rng, _PCG64):
        yield from _PCG64Batches(config, rng, batch_size)

    else:
        rows = GenerateRows(config, rng)
        size = min(batch_size, config.horizon)

        while batch := list(islice(rows, size)):
            yield batch


def _WaveValue(log_value: float, bar: int, name: str) -> float:
    """Return a positive finite price or volume and fail on unrepresentable values."""

    try:
        result = math.exp(log_value)

    except OverflowError as error:
        raise ValueError(f"waves_v1 {name} is outside the positive finite range at bar {bar}") from error

    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"waves_v1 {name} is outside the positive finite range at bar {bar}")

    return result


def _WaveEventValue(events: dict[str, "EventSpec"], kind: str, bar: int) -> float:
    """Read an event only within its half-open bar interval."""

    event = events.get(kind)

    if event is not None and bar < event.EndBar():
        return event.value

    return _WAVE_EVENT_DEFAULTS[kind]


def GenerateWavesBatches(
    plan: "ScenarioPlan", *, batch_size: int = DEFAULT_BATCH_SIZE, innovation_trace: Callable[[bytes], None] | None = None,
) -> Iterator[list[tuple[float, float, float, float, float]]]:
    """Yield timestamp-free waves_v1 OHLCV rows with continuous serial state.

    Apply an opening gap to the previous close, then draw the candle body,
    wicks and positive continuous volume. Volatility multipliers affect body
    volatility, and volume multipliers affect emitted volume only. Keep the
    latent log activity, previous close and innovation ordinals across phases.
    When requested, send the actual draws in ordinal order as immutable
    little-endian binary64 values to the trace consumer before applying events.
    """

    from pricegenerator.scenarios.plan import ScenarioPlan

    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    if type(plan) is not ScenarioPlan or plan.model != "waves_v1":
        raise ValueError("GenerateWavesBatches requires a waves_v1 scenario plan")

    if any(event.kind not in _WAVE_EVENT_DEFAULTS for event in plan.events):
        raise ValueError("waves_v1 plan contains an unsupported event kind")

    rng = WavesRNG(plan.seed, plan.instrument_id)
    close = plan.initial_price
    log_close = math.log(close)
    log_activity = 0.0
    phases = iter(plan.phases)
    phase = next(phases)
    parameters = phase.waves
    volume_noise_scale = parameters.volume_log_sigma * math.sqrt(1.0 - parameters.volume_persistence ** 2)
    log_volume_base = math.log(parameters.volume_base)
    scheduled_events = iter(plan.events)
    pending_event = next(scheduled_events, None)
    active_events = {}

    for offset in range(0, plan.horizon, batch_size):
        draws = rng.DrawBatch(min(batch_size, plan.horizon - offset))

        if innovation_trace is not None:
            innovation_trace(draws.astype("<f8", copy=False).tobytes())

        rows = []

        for bar, (gap_uniform, gap_normal, body_normal, upper_uniform, upper_normal,
                  lower_uniform, lower_normal, volume_normal) in enumerate(draws.tolist(), start=offset):
            if bar == phase.end_bar:
                phase = next(phases)
                parameters = phase.waves
                volume_noise_scale = parameters.volume_log_sigma * math.sqrt(1.0 - parameters.volume_persistence ** 2)
                log_volume_base = math.log(parameters.volume_base)

            while pending_event is not None and pending_event.start_bar == bar:
                active_events[pending_event.kind] = pending_event
                pending_event = next(scheduled_events, None)

            log_gap = parameters.gap_log_return_std * gap_normal if gap_uniform < parameters.gap_probability else 0.0
            log_gap += math.log1p(_WaveEventValue(active_events, "opening_gap", bar))
            log_open = log_close + log_gap
            opening = close if log_open == log_close else _WaveValue(log_open, bar, "open")
            sigma = parameters.volatility_log_return_per_bar * _WaveEventValue(active_events, "volatility_multiplier", bar)
            log_close = log_open + (phase.drift_log_return_per_bar + sigma * body_normal)
            close = opening if log_close == log_open else _WaveValue(log_close, bar, "close")
            high, low = max(opening, close), min(opening, close)

            if upper_uniform < parameters.wick_probability and (upper_wick := parameters.wick_log_return_scale * abs(upper_normal)):
                high = max(high, _WaveValue(max(log_open, log_close) + upper_wick, bar, "high"))

            if lower_uniform < parameters.wick_probability and (lower_wick := parameters.wick_log_return_scale * abs(lower_normal)):
                low = min(low, _WaveValue(min(log_open, log_close) - lower_wick, bar, "low"))

            log_activity = parameters.volume_persistence * log_activity + volume_noise_scale * volume_normal
            body_activity = min(abs(log_close - log_open) / sigma, 10.0) if sigma else 0.0
            log_volume = log_volume_base + log_activity + parameters.volume_return_coupling * body_activity
            log_volume += math.log(_WaveEventValue(active_events, "volume_multiplier", bar))
            volume = _WaveValue(log_volume, bar, "volume")
            rows.append((opening, high, low, close, volume))

        yield rows
