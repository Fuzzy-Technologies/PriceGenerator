"""Exercise both wave layout trials through the keyboard and Textual compositor."""

import asyncio

import pandas as pd
import pytest


@pytest.mark.parametrize("layout", ["compact", "split"])
def test_WaveLayoutTrialPreservesPreviewAndSelection(layout, monkeypatch):
    """Keep the phase selection, 300-bar plan and 48 computed bars through reflow."""

    pytest.importorskip("textual")
    from textual.widgets import ListView

    from pricegenerator.scenarios import CompileScenario
    from pricegenerator.workbench.app import WaveLayoutTrial
    from pricegenerator.workbench.session import MakePreview

    monkeypatch.setenv("NO_COLOR", "1")

    async def Check():
        """Drive the same keyboard tasks at the two supported viewport sizes."""

        async with WaveLayoutTrial(layout).run_test(size=(80, 24)) as pilot:
            app = pilot.app
            await pilot.press("down", "f2")
            await app.workers.wait_for_complete()
            await pilot.pause()
            phase_list = app.query_one(ListView)
            displayed = app._preview
            assert phase_list.index == 1 and phase_list.has_focus, "The keyboard did not select the down phase"
            assert len(displayed) == 48, "The preview must remain a bounded computed prefix"
            pd.testing.assert_frame_equal(displayed, MakePreview(CompileScenario(app._draft.Snapshot().spec)), check_exact=True)
            summary = (f"O {displayed.open.iat[0]:.2f}  C {displayed.close.iat[-1]:.2f}  "
                       f"L {displayed.low.min():.2f}  H {displayed.high.max():.2f}")

            for columns, rows in ((80, 24), (120, 32), (80, 24)):
                await pilot.resize_terminal(columns, rows)
                await pilot.pause()
                screen = "\n".join(strip.text for strip in app.screen._compositor.render_strips(app.size))
                assert "Start 2026-01-03T05:30:00.123456+05:30" in screen, "The offset or timestamp was clipped"
                assert "48 of 300 calculated" in screen and "Scenario OHLCV · 48 of 300" in screen
                assert summary in screen, "Preview summary is missing or incomplete"
                assert "> 2  Down" in screen and "-0.10% log/bar" in screen, "Selected phase or detail is hidden"
                assert "Origin: planned input" in screen and "Fit: —  Warnings: —" in screen
                assert "█ up  ░ down  ─ flat" in screen, "The computed plot legend was clipped"
                assert app._preview is displayed and phase_list.index == 1 and phase_list.has_focus

            await pilot.press("f7", "up")
            await pilot.pause()
            assert app._layout != layout, "The layout shortcut did not switch views"
            assert app._preview is displayed and phase_list.index == 0 and phase_list.has_focus

    asyncio.run(Check())
