"""Run the preregistered offline synthetic basket experiment."""

from argparse import ArgumentParser
from dataclasses import replace
from datetime import date, time
from itertools import combinations
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd

from pricegenerator.analysis import _Correlation
from pricegenerator.scenarios.basket import (
    BasketEvent, BasketInstrument, BasketSpec, GenerateBasketChunks, TargetCorrelations, ValidateBasketFrames,
)
from pricegenerator.scenarios.basket_replay import ExportBasket, ReplayBasket
from pricegenerator.scenarios.clock import ScenarioClock, SessionSchedule
from pricegenerator.scenarios.evaluation_protocol import FiveYearDailyProtocol


_HORIZON = 2049
_ERROR_LIMIT = .075
_SEEDS = FiveYearDailyProtocol().seeds
_QUANTILES = (.05, .50, .95)
_MARKET = BasketEvent(kind="market_factor", start_bar=512, bars=3, shift=4.0)
_OWN = BasketEvent(kind="instrument_return", instrument_id="ZERO", start_bar=1536, shift=.08)
_RETURN_ERROR_LIMIT = 1e-14


def ExampleSpecs(seed: int) -> dict[str, BasketSpec]:
    """Freeze three exposures, an aligned weekday calendar and two event scopes."""

    calendar = SessionSchedule(date(2024, 1, 1), date(2034, 1, 1), zone="UTC", timeframe_seconds=3600,
                               weekdays=dict.fromkeys(range(5), ((time(13), time(14)),)))
    clock = ScenarioClock(replace(calendar, windows=calendar.windows[:_HORIZON]), _HORIZON)
    assets = (BasketInstrument(instrument_id="POSITIVE", loading=.8, initial_price=100, volatility=.012),
              BasketInstrument(instrument_id="NEGATIVE", loading=-.6, initial_price=80, volatility=.017),
              BasketInstrument(instrument_id="ZERO", loading=0, initial_price=60, volatility=.010))
    control = BasketSpec(instruments=assets, clock=clock, seed=seed)

    return {
        "control": control,
        "market_only": replace(control, events=(_MARKET,)),
        "stress": replace(control, events=(_MARKET, _OWN)),
        "neutral": replace(control, events=(replace(_MARKET, shift=0), replace(_OWN, shift=0))),
    }


def _Frames(spec: BasketSpec, chunk_size: int) -> dict[str, pd.DataFrame]:
    """Assemble one bounded research sample per asset across generated batches."""

    chunks = list(GenerateBasketChunks(spec, chunk_size=chunk_size))

    return {identifier: pd.concat([chunk[identifier] for chunk in chunks], ignore_index=True)
            for identifier in chunks[0]}


def PairedReturns(spec: BasketSpec, frames: dict[str, pd.DataFrame]) -> dict[str, np.ndarray]:
    """Measure close-to-close log returns on adjacent shared UTC candles."""

    closes = ValidateBasketFrames(spec, frames)

    if spec.clock.horizon < 3:
        raise ValueError("basket dependence needs at least two matched return intervals")

    returns = {identifier: np.diff(np.log(frame["close"].to_numpy())) for identifier, frame in closes.items()}

    for identifier, moves in returns.items():
        if np.ptp(moves) == 0:
            raise ValueError(f"{identifier} has zero realized return variance")

    return returns


def _Marginal(moves: np.ndarray) -> dict[str, float]:
    """Summarize one path in one-bar log-return units."""

    low, high = np.quantile(moves, (.05, .95), method="linear")

    return {"mean": float(moves.mean()), "population_std": float(moves.std()), "p05": float(low), "p95": float(high)}


def _PairMeasurements(returns: dict[str, np.ndarray]) -> dict[tuple[str, str], float]:
    """Compare Pearson correlations only over the same validated intervals."""

    result = {}

    for first, second in combinations(returns, 2):
        estimate = _Correlation(returns[first], returns[second])

        if estimate.value is None:
            raise ValueError(f"{first} and {second}: {estimate.reason}")

        result[first, second] = estimate.value

    return result


def _Trial(seed: int) -> dict:
    """Compare one fixed set of counterfactuals using identical stream identities."""

    specs = ExampleSpecs(seed)
    control, market, stress, neutral = (_Frames(spec, size) for spec, size in zip(specs.values(), (251, 389, 509, 911)))
    baseline = PairedReturns(specs["control"], control)
    treated = PairedReturns(specs["stress"], stress)
    targets = TargetCorrelations(specs["control"])
    outcomes = _PairMeasurements(baseline)
    stressed = _PairMeasurements(treated)
    pairs = [{"pair": list(pair), "target": target, "control": outcomes[pair], "stress": stressed[pair],
              "control_absolute_error": abs(outcomes[pair] - target)}
             for pair, target in targets.items()]
    checks = {
        "neutral_equals_control": all(neutral[identifier].equals(frame) for identifier, frame in control.items()),
        "zero_exposure_unaffected_by_market": market["ZERO"].equals(control["ZERO"]),
        "unrelated_instruments_unaffected_by_own_event": all(
            market[identifier].equals(stress[identifier]) for identifier in control if identifier != "ZERO"
        ),
        "control_dependence_within_tolerance": all(pair["control_absolute_error"] <= _ERROR_LIMIT for pair in pairs),
    }
    shifts = {}
    return_error = 0.0

    for asset in specs["control"].instruments:
        identifier = asset.instrument_id
        base = _Marginal(baseline[identifier])
        after = _Marginal(treated[identifier])
        shifts[identifier] = {name: after[name] - value for name, value in base.items()}
        expected = np.zeros(len(baseline[identifier]))
        expected[_MARKET.start_bar - 1:_MARKET.EndBar() - 1] = asset.loading * asset.volatility * _MARKET.shift

        if identifier == _OWN.instrument_id:
            expected[_OWN.start_bar - 1:_OWN.EndBar() - 1] += _OWN.shift

        return_error = max(return_error, float(np.max(np.abs(treated[identifier] - baseline[identifier] - expected))))

    checks["only_declared_return_shifts"] = return_error <= _RETURN_ERROR_LIMIT

    return {
        "seed": seed, "matched_intervals": len(baseline["ZERO"]), "pairs": pairs, "stress_minus_control_marginals": shifts,
        "max_declared_shift_error": return_error, "checks": checks,
    }


def _Distribution(values: list[float]) -> dict[str, float]:
    """Record empirical between-seed quantiles with linear interpolation."""

    return dict(zip(("p05", "p50", "p95"), np.quantile(values, _QUANTILES, method="linear").tolist()))


def _Summarize(trials: list[dict]) -> dict:
    """Aggregate paired outcomes and report every unmet predeclared check."""

    pair_outcomes = []
    changes = {}
    failures = [{"seed": trial["seed"], "check": name} for trial in trials for name, result in trial["checks"].items()
                if not result]

    for index, first in enumerate(trials[0]["pairs"]):
        measurements = [trial["pairs"][index] for trial in trials]
        pair_outcomes.append({
            "pair": first["pair"], "control_target": first["target"],
            "control": _Distribution([item["control"] for item in measurements]),
            "stress": _Distribution([item["stress"] for item in measurements]),
            "stress_minus_control": _Distribution([item["stress"] - item["control"] for item in measurements]),
            "max_control_absolute_error": max(item["control_absolute_error"] for item in measurements),
        })

    for identifier, metrics in trials[0]["stress_minus_control_marginals"].items():
        changes[identifier] = {
            metric: _Distribution([trial["stress_minus_control_marginals"][identifier][metric] for trial in trials])
            for metric in metrics
        }

    return {
        "report_version": 1,
        "control_correlation_absolute_tolerance": _ERROR_LIMIT,
        "declared_return_shift_absolute_tolerance": _RETURN_ERROR_LIMIT,
        "design": {"seeds": _SEEDS, "bars_per_asset": _HORIZON, "instruments": len(changes),
                   "return_horizon": "one adjacent shared bar, excluding the initial candle",
                   "uncertainty": "linear 5th, 50th and 95th percentiles across seeds"},
        "pairs": pair_outcomes, "stress_minus_control_marginals": changes,
        "max_declared_shift_error": max(trial["max_declared_shift_error"] for trial in trials),
        "trials": trials, "failures": failures, "recommendation": "defer" if failures else "iterate",
    }


def Main() -> int:
    """Export a seed-zero fixture, verify exact replay and run the paired trial set."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="new directory for the fixtures and report")
    output = parser.parse_args().output
    started = perf_counter()
    output.mkdir()
    specs = ExampleSpecs(_SEEDS[0])
    bundles = {name: ExportBasket(specs[name], output / name, chunk_size=257) for name in ("control", "stress", "neutral")}
    stress = specs["stress"]
    replayed = ReplayBasket(output / "stress", output / "stress-replay", chunk_size=509,
                            spec=replace(stress, instruments=stress.instruments[::-1]))
    report = _Summarize([_Trial(seed) for seed in _SEEDS])
    report["artifacts"] = {
        "seed": _SEEDS[0], "stress_replays_exactly": bundles["stress"] == replayed,
        "neutral_csvs_equal_control": bundles["neutral"]["artifacts"] == bundles["control"]["artifacts"],
        "neutral_inputs_have_distinct_identity": bundles["neutral"]["identity_sha256"] != bundles["control"]["identity_sha256"],
    }
    report["failures"].extend({"seed": _SEEDS[0], "check": name} for name, result in report["artifacts"].items()
                              if name != "seed" and not result)

    if report["failures"]:
        report["recommendation"] = "defer"

    (output / "evidence.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(f"{output / 'evidence.json'} ({perf_counter() - started:.2f} seconds)")

    return bool(report["failures"])


if __name__ == "__main__":
    raise SystemExit(Main())
