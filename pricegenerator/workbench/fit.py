"""Prepare displayable fit evidence separately from the editable configuration."""

import json

from pricegenerator.scenarios import CompileScenario
from pricegenerator.workbench.waves import WaveSnapshot


def _DisplayNumber(value: float | None) -> str:
    """Use compact numeric text while marking missing estimates explicitly."""

    return "unavailable" if value is None else f"{value:.6g}"


def DescribeWaveFit(snapshot: WaveSnapshot) -> str:
    """Report original fit evidence, current control origins and the full preset."""

    lines = []
    fit = snapshot.fit
    index = snapshot.selected
    phase = snapshot.spec.phases[index]
    plan = CompileScenario(snapshot.spec)

    if fit is None:
        lines.append("No reference fit is recorded for this draft.")

    else:
        diagnostics = fit.Diagnostics()
        original_index = snapshot.fitted_phases[index]
        lines.extend((f"{fit.mode.title()} fit · {diagnostics['observations']} observations",
                      f"Reference {fit.reference}",
                      f"Training window {diagnostics['first_timestamp']} to {diagnostics['last_timestamp']}",
                      f"Generation seed {snapshot.spec.seed} · requested for the fit",
                      f"Initial price {_DisplayNumber(snapshot.spec.initial_price)} · observed first open",
                      f"Source SHA-256 {diagnostics['source_sha256']}",
                      f"Calendar SHA-256 {diagnostics['calendar_fingerprint']}", diagnostics["scope"]))

        if original_index is None:
            lines.extend(("", f"Phase {index + 1} · manually added · {phase.bars} bars"))

        else:
            original = fit.spec.phases[original_index]
            shape = diagnostics["shape"]["phases"][original_index]
            length = "fitted phase length" if phase.bars == original.bars else f"manually overridden from {original.bars}"
            lines.extend(("", f"Phase {index + 1} · {phase.bars} bars · {length}",
                          f"Original fit bars {shape['start_bar'] + 1}–{shape['end_bar']} · {original.bars} observations",
                          f"Fitted log-price RMSE {_DisplayNumber(shape['log_price_rmse'])}"))

            if fit.mode == "shape":
                origin = "fitted" if phase.target_fraction == original.target_fraction else "manually overridden"
                lines.extend((f"target_fraction · {_DisplayNumber(phase.target_fraction)} · {origin}",
                              "Statistical controls and uncertainty intervals unavailable in shape mode."))

            else:
                statistics = diagnostics["statistics"]
                evidence = statistics["phases"][original_index]
                lines.extend(("", "Model controls"))

                for control in evidence["controls"]:
                    name = control["name"]
                    current = getattr(phase, name, getattr(phase.waves, name, None))

                    if current != control["value"]:
                        origin = f"manually overridden from {_DisplayNumber(control['value'])}"

                    elif control["source"] == "fixed":
                        origin = "assumed · fixed fallback"

                    else:
                        origin = control["source"]

                    reason = f" · {control['reason']}" if control["reason"] else ""
                    lines.append(f"{name} · {_DisplayNumber(current)} · {origin}{reason}")

                lines.extend(("", "Original estimates and uncertainty", statistics["uncertainty_method"]))

                for estimate in evidence["estimates"]:
                    interval = estimate["interval_95"]
                    uncertainty = (f"95% interval [{_DisplayNumber(interval[0])}, {_DisplayNumber(interval[1])}]"
                                   if interval is not None else estimate["interval_reason"] or "interval unavailable")
                    reason = estimate["reason"]
                    note = f" · {reason}" if reason and reason != uncertainty else ""
                    lines.append(f"{estimate['name']} · {_DisplayNumber(estimate['value'])} · n={estimate['count']}"
                                 f" · {estimate['unit']} · {uncertainty}{note}")

    lines.extend(("", f"Generation model {plan.model} · draw scheme {plan.draw_scheme}", "Complete scenario configuration",
                  json.dumps(snapshot.spec.ToDict(), indent=2, allow_nan=False)))

    return "\n".join(lines)
