"""Provide the keyboard-first Textual adapter for the offline research session."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from functools import partial
import re
from math import ceil
from pathlib import Path
from threading import Event
from time import monotonic

from pandas import DataFrame
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.geometry import Size
from textual.message import Message
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widgets import Input, Label, ListItem, ListView, Rule, Select, Static
from textual.worker import Worker, WorkerState

from pricegenerator.config import REGIME_MODEL_VERSIONS, GenerationConfig
from pricegenerator.rng import RNG_ENGINE_CHOICES
from pricegenerator.scenarios import PhaseSpec, RegularClockSpec, ScenarioSpec
from pricegenerator.scenarios.plan import CompileScenario, ScenarioPlan
from pricegenerator.workbench.fit import DescribeWaveFit
from pricegenerator.workbench.png import ProbeImageWidget, RasterizePreview
from pricegenerator.workbench.session import (
    LONG_RUN, Cancelled, DrawCandles, Export, LoadPreset, MakePreview, PrepareExport, RunExport, SavePreset,
)
from pricegenerator.workbench.waves import WaveDraft


_HELP = (
    ("Tab / Shift+Tab", "Move between scenario fields, output prefix, and preset path."),
    ("Enter / ↓ / ↑", "Choose a model or random engine (python / pcg64)."),
    ("Right", "Accept an interval suggestion while typing."),
    ("F2", "Refresh the first 48 candles for the current draft."),
    ("F3", "Save canonical CSV and a replay manifest."),
    ("F3 again", "Confirm a full export of 100,000 candles or more."),
    ("F4", "Save an interactive HTML chart of up to 25,000 candles."),
    ("F5", "Save all scenario settings to a new Preset JSON file."),
    ("F6", "Open the Preset JSON file and replace the draft. Press F2 to refresh."),
    ("Esc", "Return from help, dismiss a warning, or cancel export."),
    ("Ctrl+Q", "Quit after any active export finishes cleanup."),
)
_FIELD_NAMES = {
    "seed": "Seed", "horizon": "Candles", "interval": "Interval (s)", "start": "Start (ISO)",
    "model": "Model", "rng-engine": "RNG engine", "output": "Output prefix", "preset": "Preset JSON",
}
_SCENARIO_HEADING = "[Scenario]   Tab / Shift+Tab Edit fields"
type _DraftState = tuple[str, str, str, str, str, str, int]


def _PreviewImage(data: DataFrame):
    """Keep the text preview usable if the optional raster backend fails."""

    try:
        return RasterizePreview(data)

    except (ImportError, OSError, RuntimeError, ValueError):
        return None


class Progress(Message):
    """Carry one observed chunk boundary from the worker to the event loop."""

    def __init__(self, completed: int, total: int, *, run: int | None = None) -> None:
        """Store immutable progress counters and their observation time."""

        super().__init__()
        self.completed = completed
        self.total = total
        self.run = run
        self.observed_at = monotonic()


class WorkspaceScroll(VerticalScroll):
    """Offer a keyboard stop when the workspace has content to scroll."""

    def allow_focus(self) -> bool:
        """Keep the scroll pane out of the field cycle when it fits."""

        return super().allow_focus() and self.allow_vertical_scroll and self.max_scroll_y > 0

    def on_resize(self) -> None:
        """Redraw once Textual has measured the new workspace height."""

        self.app._DrawPreview()


class Workbench(App[None]):
    """Keep a draft and a short preview while a full export runs independently."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f1", "help", "Help", priority=True),
        Binding("f2", "preview", "Preview", key_display="F2", priority=True),
        Binding("f3", "save", "CSV + manifest", key_display="F3", priority=True),
        Binding("f4", "html", "HTML", key_display="F4", priority=True),
        Binding("f5", "save_preset", "Save preset", priority=True),
        Binding("f6", "open_preset", "Open preset", priority=True),
        Binding("escape", "cancel_export", "Cancel"),
        Binding("ctrl+q", "request_quit", "Quit", priority=True),
    ]
    CSS = """
    Screen { layout: vertical; background: #1c1c1c; color: #e4e4e4; }
    #identity { height: 1; background: #101044; }
    #brand { width: 17; background: #00f6ff; color: #080808; text-style: bold; }
    #scope { width: 1fr; text-align: right; }
    #heading { height: 1; padding: 0 1; color: #00f6ff; }
    Rule { color: #00f6ff; margin: 0 1; }
    #workspace, #body, #help { height: 1fr; }
    #body { padding: 0 1; }
    #help { display: none; padding: 0 2; }
    #help-copy { height: auto; }
    #panes { height: auto; layout: horizontal; }
    #scenario { width: 40; height: auto; border: solid #00f6ff; padding: 0 1; }
    #panes.narrow { layout: vertical; }
    #panes.narrow #scenario { width: 1fr; }
    .field { height: 1; }
    .field Label { width: 15; height: 1; }
    .field Label.active { color: #00f6ff; text-style: bold; }
    .field Input, .field Select { width: 1fr; }
    .field Input, SelectCurrent { color: #e4e4e4; background: #1c1c1c; }
    .field Input:focus, Select:focus SelectCurrent { color: #00f6ff; background: #101044; }
    SelectOverlay { border: solid #00f6ff; background: #1c1c1c; }
    #panes > #preview, #png-preview { height: auto; width: 1fr; border: solid #00f6ff; padding: 0 1; margin-left: 1; }
    #panes.narrow > #preview, #panes.narrow > #png-preview { margin-left: 0; }
    #png-preview { align-horizontal: center; }
    #png-preview > #preview { width: auto; max-width: 100%; }
    #preview.text-chart { text-wrap: nowrap; text-overflow: clip; }
    #preview-image { width: auto; height: auto; max-width: 100%; max-height: 18; }
    #status { height: 2; color: #e4e4e4; padding: 0 1; }
    #status.notice { color: #ffdf87; }
    #keys { height: auto; background: #101044; }
    #output-row, #preset-row { padding: 0 1; }
    #label-output, #label-preset { color: #00f6ff; }
    #label-output { width: 16; }
    """

    def __init__(self, config: GenerationConfig | None = None, *, preview: str = "text") -> None:
        """Keep the supplied configuration as the baseline for visible edits."""

        super().__init__()
        self._baseline = config if config is not None else GenerationConfig()
        self._preset_revision = 0
        self._image_widget, self._png_notice = ProbeImageWidget() if preview == "png" else (None, "")
        self._preview: DataFrame | None = None
        self._preview_draft: _DraftState | None = None
        self._requested_draft: _DraftState | None = None
        self._pending_preview: tuple[_DraftState, GenerationConfig] | None = None
        self._preview_status_active = False
        self._preview_worker: Worker | None = None
        self._export_worker: Worker | None = None
        self._pending_confirmation: Export | None = None
        self._cancelled = Event()
        self._started_at = 0.0
        self._chunks = 0
        self._quit_requested = False
        self._previous_focus = None

    def compose(self) -> ComposeResult:
        """Lay out the scenario, preview, output path and visible keyboard bindings."""

        initial = self._baseline
        start = initial.start.isoformat().replace("+00:00", "Z")
        interval_suggestions = SuggestFromList(["60", "300", "900", "3600", "14400", "86400"])
        with Horizontal(id="identity"):
            yield Static(" PriceGenerator", id="brand", markup=False)
            yield Static("RESEARCH | OFFLINE | SYNTHETIC ", id="scope", markup=False)

        yield Static(_SCENARIO_HEADING, id="heading", markup=False)
        yield Rule(line_style="solid")

        with Container(id="workspace"):
            with WorkspaceScroll(id="body"):
                with Container(id="panes"):
                    with Vertical(id="scenario"):
                        yield Horizontal(
                            Label("  Seed", id="label-seed"),
                            Input(str(initial.seed), type="integer", id="seed", compact=True), classes="field",
                        )
                        yield Horizontal(
                            Label("  Candles", id="label-horizon"),
                            Input(str(initial.horizon), type="integer", id="horizon", compact=True), classes="field",
                        )
                        yield Horizontal(
                            Label("  Interval (s)", id="label-interval"),
                            Input(str(initial.timeframe_seconds), type="integer", suggester=interval_suggestions,
                                  id="interval", compact=True), classes="field",
                        )
                        yield Horizontal(
                            Label("  Start (ISO)", id="label-start"),
                            Input(start, id="start", compact=True), classes="field",
                        )
                        yield Horizontal(
                            Label("  Model", id="label-model"),
                            Select([(name, name) for name in REGIME_MODEL_VERSIONS], value=initial.model,
                                   allow_blank=False, id="model", compact=True), classes="field",
                        )
                        yield Horizontal(
                            Label("  RNG engine", id="label-rng-engine"),
                            Select([(name, name) for name in RNG_ENGINE_CHOICES], value=initial.rng_engine,
                                   allow_blank=False, id="rng-engine", compact=True), classes="field",
                        )

                    if self._image_widget is None:
                        yield Static("Preparing preview…", id="preview", markup=False)

                    else:
                        with Vertical(id="png-preview"):
                            yield Static("Preparing preview…", id="preview", markup=False)
                            image = self._image_widget(id="preview-image")
                            image.display = False
                            yield image

            with VerticalScroll(id="help"):
                yield Static(id="help-copy", markup=False)

        yield Static("Ready", id="status", markup=False)
        yield Static(id="keys", markup=False)
        yield Horizontal(
            Label("  Output prefix", id="label-output"), Input("scenario", id="output", compact=True),
            id="output-row", classes="field",
        )
        yield Horizontal(
            Label("  Preset JSON", id="label-preset"), Input("scenario.preset.json", id="preset", compact=True),
            id="preset-row", classes="field",
        )

    def on_mount(self) -> None:
        """Begin on the seed and request the first bounded preview."""

        self._DrawKeys(self.size.width)
        self.query_one("#seed", Input).focus()
        self.action_preview()

    def on_resize(self, event: events.Resize) -> None:
        """Reflow the same widgets without losing focus or draft values."""

        self.query_one("#panes", Container).set_class(event.size.width < 72, "narrow")
        self._DrawKeys(event.size.width)

        if self.query_one("#help", VerticalScroll).display:
            self._DrawHelp(event.size.width)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Expose focus in text independently of the console's color and cursor."""

        if not self.query_one("#help", VerticalScroll).display:
            heading = self.query_one("#heading", Static)
            heading.update(
                "[Scenario]   > Scroll workspace ↑ / ↓" if event.widget.id == "body" else _SCENARIO_HEADING,
                layout=False,
            )

        for field, name in _FIELD_NAMES.items():
            label = self.query_one(f"#label-{field}", Label)
            selected = event.widget.id == field
            label.update(f"> {name}" if selected else f"  {name}")
            label.set_class(selected, "active")

    def _DrawKeys(self, columns: int) -> None:
        """Keep the available function keys in a fixed strip above the output prompt."""

        escape = "Esc Back" if self.query_one("#help", VerticalScroll).display else "Esc Cancel"
        keys = f" F1 Help F2 Preview F3 CSV+JSON F4 HTML F5 Save F6 Open {escape} Ctrl+Q Quit"

        if columns >= 100:
            keys = keys.replace("CSV+JSON", "CSV + manifest").replace("F5 Save F6 Open", "F5 Save preset F6 Open preset")

        self.query_one("#keys", Static).update(keys)

    def _DrawHelp(self, columns: int) -> None:
        """Render a compact command reference and expand its wordmark on wider terminals."""

        help_copy = Text()

        if columns >= 100:
            help_copy.append("    │     │  │     │\n", "#00f6ff")
            help_copy.append("    █  ░  █  █  ░  █    ", "#a2ff85")
            help_copy.append("PriceGenerator\n", "bold #00f6ff")
            help_copy.append("    │  │     │  │           Synthetic OHLCV scenarios\n\n", "#bdaaff")

        else:
            help_copy.append("│█│  PriceGenerator · Synthetic OHLCV scenarios\n\n", "bold #00f6ff")

        for key, description in _HELP:
            help_copy.append(f"{key:<18}", "bold #00f6ff")
            help_copy.append(f"{description}\n")

        self.query_one("#help-copy", Static).update(help_copy)

    def action_help(self) -> None:
        """Show or dismiss the command reference while retaining the focused field."""

        help_view = self.query_one("#help", VerticalScroll)
        show = not help_view.display
        heading = self.query_one("#heading", Static)

        if show:
            self._previous_focus = self.focused
            self._DrawHelp(self.size.width)
            heading.update("[Commands]   ↑ / ↓ Scroll reference   Esc Back")

        else:
            heading.update(_SCENARIO_HEADING)

        self.query_one("#body", VerticalScroll).display = not show
        help_view.display = show
        self._DrawKeys(self.size.width)

        if show:
            help_view.focus()

        elif self._previous_focus is not None:
            self._previous_focus.focus()

    def _ShowStatus(self, text: str) -> None:
        """Update a plain-text status that is legible without color."""

        status = self.query_one("#status", Static)
        self._preview_status_active = False
        status.update(text)
        status.set_class(text.startswith(("Long run", "Invalid", "Export blocked", "Export failed", "Preset blocked")), "notice")

    def _Draft(self) -> _DraftState:
        """Read the raw inputs and the revision of the loaded configuration."""

        inputs = tuple(self.query_one(f"#{name}", Input).value for name in ("seed", "horizon", "interval", "start"))
        selections = tuple(str(self.query_one(f"#{name}", Select).value) for name in ("model", "rng-engine"))

        return (*inputs, *selections, self._preset_revision)

    def _Configuration(self, draft: _DraftState) -> GenerationConfig:
        """Normalize integer fields and delegate scenario validation to the CLI's configuration type."""

        seed, horizon, interval, start, model, rng_engine, _ = draft
        configuration = self._baseline.ToDict()

        for field, value in (("seed", seed), ("horizon", horizon), ("timeframe_seconds", interval)):
            try:
                configuration[field] = int(value)

            except ValueError as error:
                raise ValueError(f"{field} must be an integer") from error

        configuration.update(start=start, model=model, rng_engine=rng_engine)

        try:
            return GenerationConfig.FromDict(configuration)

        except OverflowError as error:
            raise ValueError("Scenario values exceed the supported range") from error

    def _DrawPreview(self) -> None:
        """Repaint the bounded preview for the actual terminal geometry."""

        body = self.query_one("#body", WorkspaceScroll)

        if body.has_focus:
            self.call_after_refresh(self._MoveFocusIfWorkspaceFits)

        if self._preview is None or self._preview_draft is None:
            return

        columns, rows = self.size
        width = columns - 10 if columns < 72 else columns - 50
        height = min(18, max(rows - 12, 5))
        freshness = "Preview" if self._preview_draft == self._Draft() else "Stale preview · F2 to refresh"
        preview = self.query_one("#preview", Static)

        if self._image_widget is not None:
            image = self.query_one("#preview-image", self._image_widget)
            image.styles.max_height = height
            image.display = image.image is not None

            if image.display:
                preview.remove_class("text-chart")
                # The available height can limit the raster before the panel width does.
                image.styles.max_width = image.get_content_width(Size(max(1, width), height), self.size)
                count = len(self._preview)
                total = int(self._preview_draft[1])
                span = f"First {count} of {total}" if count < total else f"{count} candles"
                preview.update(Text(f"{freshness} · PNG · {span}", style="bold #00f6ff"))

                return

        if columns >= 72 and body.size.height:
            frame = preview if self._image_widget is None else self.query_one("#png-preview", Vertical)
            # The plot shares its pane with the title, candle count, legend and frame.
            height = min(height, max(body.size.height - frame.styles.gutter.height - 3, 5))

        preview.add_class("text-chart")
        chart = DrawCandles(self._preview, width, height - bool(self._png_notice))

        if self._png_notice:
            chart = f"{self._png_notice}\n{chart}"

        painted = Text(f"{freshness}\n{chart}")
        painted.stylize("bold #00f6ff", 0, len(freshness))

        for match in re.finditer(r"█+|░+", chart):
            color = "#a2ff85" if match.group().startswith("█") else "#bdaaff"
            painted.stylize(color, match.start() + len(freshness) + 1, match.end() + len(freshness) + 1)

        preview.update(painted)

    def _MoveFocusIfWorkspaceFits(self) -> None:
        """Return to a form field when a reflow removes the active scroll stop."""

        body = self.query_one("#body", WorkspaceScroll)

        if body.has_focus and not body.allow_focus():
            self.query_one("#seed", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        """Keep preview provenance and long-run confirmation tied to the draft."""

        if event.input.id != "preset":
            self._DraftChanged(scenario=event.input.id != "output")

    def on_select_changed(self, _event: Select.Changed) -> None:
        """Mark the old data stale after a model or random engine selection."""

        self._DraftChanged(scenario=True)

    def _DraftChanged(self, *, scenario: bool) -> None:
        """Disarm the export warning and redraw any preview affected by the edit."""

        if self._pending_confirmation is not None:
            self._pending_confirmation = None
            self._ShowStatus("Draft changed · F3 to review the full export")

        elif scenario and self._preview is not None and self._preview_worker is None and self._export_worker is None:
            self._ShowStatus("Preview ready" if self._preview_draft == self._Draft() else "Draft changed · F2 to refresh")

        if scenario:
            self._DrawPreview()

    def action_preview(self) -> None:
        """Run the requested preview or replace the single queued draft."""

        if self.query_one("#help", VerticalScroll).display:
            return

        draft = self._Draft()

        try:
            config = self._Configuration(draft)

        except ValueError as error:
            self._pending_preview = None
            self._ShowStatus(f"Invalid scenario: {error}")

            return

        if self._preview_worker is None:
            self._StartPreview(draft, config)

        else:
            self._pending_preview = None if draft == self._requested_draft else (draft, config)

            if self._export_worker is None and self._pending_confirmation is None:
                status = "Preview queued for the latest draft" if self._pending_preview else "Generating preview…"
                self._ShowStatus(status)
                self._preview_status_active = True

    def _StartPreview(self, draft: _DraftState, config: GenerationConfig) -> None:
        """Start one bounded worker for the supplied immutable draft."""

        self._pending_preview = None
        self._requested_draft = draft

        if self._export_worker is None and self._pending_confirmation is None:
            self._ShowStatus("Generating preview…")
            self._preview_status_active = True

        self._preview_worker = self.run_worker(partial(self._GeneratePreview, config), thread=True, exit_on_error=False)

    def _GeneratePreview(self, config: GenerationConfig):
        """Generate the same bounded data for either presentation mode."""

        data = MakePreview(config)

        if self._image_widget is None:
            return data, None

        return data, _PreviewImage(data)

    def action_save(self) -> None:
        """Request a full canonical CSV and replay manifest."""

        self._RequestExport(html=False)

    def action_html(self) -> None:
        """Request the full interactive HTML chart within the prototype's cap."""

        self._RequestExport(html=True)

    def action_save_preset(self) -> None:
        """Validate the live draft and create a preset without replacing any file."""

        if self._export_worker is not None or self.query_one("#help", VerticalScroll).display:
            return

        self._pending_confirmation = None

        try:
            config = self._Configuration(self._Draft())
            path = SavePreset(config, self.query_one("#preset", Input).value)

        except (OSError, RuntimeError, ValueError) as error:
            self._ShowStatus(f"Preset blocked: {error}")

        else:
            self._ShowStatus(f"Saved preset {path.name}")

    def action_open_preset(self) -> None:
        """Apply a valid preset atomically to the form and invalidate older requests."""

        if self._export_worker is not None or self.query_one("#help", VerticalScroll).display:
            return

        self._pending_confirmation = None
        filename = self.query_one("#preset", Input).value

        try:
            config = LoadPreset(filename)

            if isinstance(config, ScenarioSpec):
                raise ValueError("Open this wave preset with --wave-layout compact or split")

        except (OSError, RuntimeError, ValueError) as error:
            self._ShowStatus(f"Preset blocked: {error}")

            return

        self._baseline = config
        self._preset_revision += 1
        self._pending_preview = None
        inputs = {"seed": str(config.seed), "horizon": str(config.horizon), "interval": str(config.timeframe_seconds),
                  "start": config.start.isoformat().replace("+00:00", "Z")}

        with self.prevent(Input.Changed, Select.Changed):
            for name, value in inputs.items():
                self.query_one(f"#{name}", Input).value = value

            self.query_one("#model", Select).value = config.model
            self.query_one("#rng-engine", Select).value = config.rng_engine

        self._DrawPreview()
        self._ShowStatus("Preset opened · F2 to refresh")

    def _RequestExport(self, *, html: bool) -> None:
        """Confirm expensive work without blocking keyboard navigation."""

        if self._export_worker is not None or self.query_one("#help", VerticalScroll).display:
            return

        try:
            config = self._Configuration(self._Draft())
            job = PrepareExport(config, self.query_one("#output", Input).value, html=html)

        except (OSError, ValueError, RuntimeError) as error:
            self._pending_confirmation = None
            self._ShowStatus(f"Export blocked: {error}")

            return

        if config.horizon >= LONG_RUN and self._pending_confirmation != job:
            self._pending_confirmation = job
            self._ShowStatus(f"Long run: {config.horizon:,} candles. F3 to start, Esc to cancel.")

            return

        self._pending_confirmation = None
        self._cancelled.clear()
        self._chunks = 0
        self._started_at = monotonic()
        self._ShowStatus(f"Exporting 0/{config.horizon:,} candles · Estimating…")
        self._export_worker = self.run_worker(
            partial(RunExport, job, self._cancelled, self._ReportProgress), thread=True, exit_on_error=False,
        )

    def _ReportProgress(self, completed: int, total: int) -> None:
        """Send worker observations without writing widgets from the worker."""

        if completed:
            self.post_message(Progress(completed, total))

    def on_progress(self, event: Progress) -> None:
        """Estimate from completed work after two observations and show finalization separately."""

        if self._export_worker is None or self._cancelled.is_set():
            return

        self._chunks += 1
        elapsed = event.observed_at - self._started_at
        estimate = "Estimating…"

        if event.completed == event.total:
            estimate = "Finalizing…"

        elif self._chunks >= 2:
            estimate = f"ETA {ceil((event.total - event.completed) * elapsed / event.completed)}s"

        self._ShowStatus(f"Exporting {event.completed:,}/{event.total:,} candles · {estimate}")

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        """Publish worker results, preserving the draft even after a failure or cancellation."""

        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return

        worker = event.worker

        if worker is self._preview_worker:
            self._preview_worker = None

            if self._pending_preview is not None:
                self._StartPreview(*self._pending_preview)

                return

            if event.state == WorkerState.SUCCESS:
                self._preview, png = worker.result
                self._preview_draft = self._requested_draft

                if self._image_widget is not None:
                    self.query_one("#preview-image", self._image_widget).image = png
                    self._png_notice = "PNG rendering failed" if png is None else ""

                self._DrawPreview()

            if self._preview_status_active and self._export_worker is None and self._pending_confirmation is None:
                if self._requested_draft != self._Draft():
                    status = "Draft changed · F2 to refresh"

                else:
                    status = "Preview ready" if event.state == WorkerState.SUCCESS else f"Preview failed: {worker.error}"

                self._ShowStatus(status)

        elif worker is self._export_worker:
            self._export_worker = None
            elapsed = monotonic() - self._started_at

            if event.state == WorkerState.SUCCESS:
                self._ShowStatus(f"Saved {worker.result} in {elapsed:.2f}s")

            elif isinstance(worker.error, Cancelled):
                self._ShowStatus("Export cancelled")

            else:
                self._ShowStatus(f"Export failed: {worker.error}")

            if self._quit_requested:
                self.exit()

    def action_cancel_export(self) -> None:
        """Disarm the warning or request cleanup at the next work boundary."""

        if self.query_one("#help", VerticalScroll).display:
            self.action_help()

        elif self._pending_confirmation is not None:
            self._pending_confirmation = None
            self._ShowStatus("Long run cancelled")

        elif self._export_worker is not None:
            self._cancelled.set()
            self._ShowStatus("Cancelling export…")

    def action_request_quit(self) -> None:
        """Wait for an active export worker to leave its staging directory before quitting."""

        if self._export_worker is None:
            self.exit()

        else:
            self._quit_requested = True
            self._cancelled.set()
            self._ShowStatus("Cancelling export…")


class WaveTrialPreview(Static, can_focus=True):
    """Measure the trial plot after Textual resizes its own pane."""

    def on_resize(self) -> None:
        """Redraw when a terminal resize has settled on new content dimensions."""

        self.app._DrawPreview()


class WaveForm(ModalScreen[str | None]):
    """Collect a keyboard edit in a dialog before applying it to the draft."""

    BINDINGS = [Binding("escape", "dismiss", "Close", priority=True)]
    DEFAULT_CSS = """
    WaveForm { align: center middle; background: #101044 75%; }
    WaveForm #wave-dialog { width: 72; max-width: 100%; height: auto; padding: 1 2;
                            border: solid #00f6ff; background: #1c1c1c; }
    WaveForm #wave-dialog-title { height: auto; color: #00f6ff; }
    WaveForm Label { height: 1; }
    WaveForm Input { height: 1; }
    WaveForm #wave-form-error { height: auto; color: #ffdf87; }
    """

    def __init__(self, title: str, inputs: tuple[tuple[str, str, str], ...] = (),
                 submit: Callable[..., str] | None = None) -> None:
        """Associate labeled fields with a single validation and commit callback."""

        super().__init__()
        self._title = title
        self._inputs = inputs
        self._submit = submit

    def compose(self) -> ComposeResult:
        """Present all edit fields within the smaller terminal layout."""

        with Vertical(id="wave-dialog"):
            yield Static(self._title, id="wave-dialog-title", markup=False)

            for name, label, value in self._inputs:
                yield Label(label, markup=False)
                yield Input(value, id=name, compact=True)

            keys = "Tab Next field   Enter Apply   Esc Cancel" if len(self._inputs) > 1 else "Enter Apply   Esc Cancel"
            yield Static(keys if self._inputs else "Esc Close", markup=False)
            yield Static(id="wave-form-error", markup=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Keep the dialog open on invalid input so the user can correct it."""

        event.stop()
        values = [self.query_one(f"#{name}", Input).value for name, _, _ in self._inputs]

        try:
            status = self._submit(*values)

        except (OSError, RuntimeError, TypeError, ValueError) as error:
            self.query_one("#wave-form-error", Static).update(str(error))

        else:
            self.dismiss(status)


class WaveFitReport(ModalScreen[None]):
    """Show complete configuration and fit evidence in a keyboard-scrollable view."""

    BINDINGS = [Binding("escape", "dismiss", "Close", priority=True)]
    DEFAULT_CSS = """
    WaveFitReport { align: center middle; background: #101044 75%; }
    WaveFitReport #fit-report-dialog { width: 96; max-width: 100%; height: 90%; padding: 1 2;
                                       border: solid #00f6ff; background: #1c1c1c; }
    WaveFitReport #fit-report-scroll { height: 1fr; }
    WaveFitReport #fit-details { height: auto; }
    """

    def __init__(self, report: str) -> None:
        """Capture the report for the displayed immutable snapshot."""

        super().__init__()
        self._report = report

    def compose(self) -> ComposeResult:
        """Provide a scroll area with visible keyboard instructions."""

        with Vertical(id="fit-report-dialog"):
            yield Static("Wave fit and configuration", markup=False)
            yield VerticalScroll(Static(self._report, id="fit-details", markup=False), id="fit-report-scroll")
            yield Static("↑/↓ or PgUp/PgDn Scroll   Esc Close", markup=False)

    def on_mount(self) -> None:
        """Focus the evidence so it is immediately scrollable."""

        self.query_one("#fit-report-scroll", VerticalScroll).focus()


def _FitReference(reference: Path, *, mode: str, seed: int) -> tuple[ScenarioSpec, dict]:
    """Run the shared local fitter and detach evidence on the worker thread."""

    from pricegenerator.scenarios.fit import FitScenario

    result = FitScenario(reference, mode=mode, seed=seed)

    return result.spec, result.Diagnostics()


class WaveLayoutTrial(App[None]):
    """Edit one wave scenario with the same controls in both trial layouts."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f1", "help", "Keys"),
        Binding("f2", "preview", "Preview"),
        Binding("f3", "save", "CSV + manifest"),
        Binding("f4", "html", "HTML"),
        Binding("f5", "save_preset", "Save preset"),
        Binding("f6", "open_preset", "Open preset"),
        Binding("f7", "change_layout", "Switch layout"),
        Binding("f8", "fit_reference", "Fit reference"),
        Binding("f9", "show_fit", "Fit details"),
        Binding("a", "add_phase", "Add", show=False),
        Binding("d", "duplicate_phase", "Duplicate", show=False),
        Binding("p", "paste_phases", "Paste", show=False),
        Binding("shift+up", "move_phase(-1)", "Move up", show=False),
        Binding("shift+down", "move_phase(1)", "Move down", show=False),
        Binding("delete", "remove_phase", "Remove", show=False),
        Binding("ctrl+z", "undo", "Undo", show=False),
        Binding("escape", "cancel_or_quit", "Cancel or quit"),
        Binding("ctrl+q", "request_quit", "Quit", priority=True),
    ]
    CSS = """
    Screen { background: #1c1c1c; color: #e4e4e4; padding: 0 1; }
    #trial-title { height: 1; color: #00f6ff; text-style: bold; }
    #trial-clock, #trial-status, #trial-keys { height: 1; }
    #trial-plan { height: 3; }
    #trial-body { height: 1fr; }
    #trial-body.split { layout: horizontal; }
    #trial-phases { width: 1fr; height: auto; border: solid #00f6ff; padding: 0 1; }
    #trial-body.split #trial-phases { width: 30; height: 1fr; margin-right: 1; }
    #trial-body.split.wide #trial-phases { width: 36; }
    #trial-phase-title { height: 1; text-style: bold; }
    #trial-phase-list { height: 3; background: #1c1c1c; }
    #trial-phase-list ListItem { height: 1; }
    #trial-phase-list:focus ListItem.-highlight { background: #101044; color: #00f6ff; }
    #trial-details { height: auto; }
    #trial-preview { width: 1fr; height: 1fr; border: solid #00f6ff; padding: 0 1;
                     text-wrap: nowrap; text-overflow: clip; }
    #trial-preview:focus { border: solid #ffdf87; }
    #trial-preview-caption { height: 2; }
    #trial-preview-image { width: auto; height: auto; max-width: 100%; max-height: 18; }
    #trial-output-row { height: 1; }
    #trial-output-row Label { width: 14; }
    #trial-output { width: 1fr; }
    #trial-keys { background: #101044; }
    """
    _START = "2026-01-03T05:30:00.123456+05:30"

    def __init__(self, layout: str, *, spec: ScenarioSpec | None = None, preview: str = "text") -> None:
        """Use the selected layout and the supplied preset or standard example."""

        super().__init__()
        self._layout = layout
        self._example_clock = RegularClockSpec(datetime.fromisoformat(self._START), 60)
        initial = spec if spec is not None else ScenarioSpec(
            tuple(PhaseSpec(bars, drift_log_return_per_bar=drift) for bars, drift in (
                (50, 0.001), (100, -0.001), (150, 0.0),
            )),
            seed=42,
            clock=self._example_clock,
        )
        self._draft = WaveDraft(initial, focus="trial-phase-list")
        self._rendered_revision = self._draft.Revision()
        self._syncing_list = False
        self._preset_path = "waves.preset.json"
        self._image_widget, self._png_notice = ProbeImageWidget() if preview == "png" else (None, "")
        self._preview: DataFrame | None = None
        self._preview_worker: Worker | None = None
        self._requested_revision: int | None = None
        self._pending_preview: tuple[int, ScenarioPlan] | None = None
        self._preview_revision: int | None = None
        self._export_worker: Worker | None = None
        self._pending_confirmation: Export | None = None
        self._cancelled = Event()
        self._export_run = 0
        self._quit_requested = False
        self._fit_worker: Worker | None = None
        self._fit_request: tuple[int, Path] | None = None
        self._ignore_fit = False

    def compose(self) -> ComposeResult:
        """Mount the same phase list, detail and preview widgets in both layouts."""

        yield Static(id="trial-title", markup=False)
        yield Static(id="trial-clock", markup=False)
        yield Static(id="trial-plan", markup=False)

        with Container(id="trial-body"):
            with Vertical(id="trial-phases"):
                yield Static("Phases", id="trial-phase-title", markup=False)
                spec = self._draft.Snapshot().spec
                yield ListView(*(ListItem(Label(markup=False)) for _ in spec.phases), id="trial-phase-list")
                yield Static(id="trial-details", markup=False)

            with WaveTrialPreview(id="trial-preview", markup=False):
                if self._image_widget is not None:
                    caption = Static(id="trial-preview-caption", markup=False)
                    image = self._image_widget(id="trial-preview-image")
                    caption.display = image.display = False
                    yield caption
                    yield image

        yield Horizontal(Label("Output prefix"), Input("waves", id="trial-output", compact=True), id="trial-output-row")
        yield Static("Ready", id="trial-status", markup=False)
        yield Static(" F1 Keys  F2 Preview  F3 CSV  F4 HTML  F7 Layout  F8 Fit  F9 Details", id="trial-keys", markup=False)

    def on_mount(self) -> None:
        """Focus the list before showing the first measured preview."""

        self.query_one("#trial-phase-list", ListView).focus()
        self._ApplyLayout()
        self.action_preview()

    def on_resize(self, _event: events.Resize) -> None:
        """Reflow the current state without replacing widgets or preview rows."""

        self._ApplyLayout()

    def on_list_view_highlighted(self, _event: ListView.Highlighted) -> None:
        """Describe the selected phase without requesting another preview."""

        if self._syncing_list:
            return

        index = self.query_one("#trial-phase-list", ListView).index

        if index is not None:
            self._draft.Select(index)

        self._DrawPhases()

    def on_list_view_selected(self, _event: ListView.Selected) -> None:
        """Open the highlighted phase for keyboard editing."""

        self._PhaseForm(add=False)

    def _RememberFocus(self) -> None:
        """Capture the logical focus before a new undoable edit begins."""

        if self.focused is not None and self.focused.id in {"trial-phase-list", "trial-preview", "trial-output"}:
            self._draft.Focus(self.focused.id)

    async def _SyncDraft(self, message: str | None) -> None:
        """Refresh phase rows after a committed edit without changing the layout."""

        if message is None:
            return

        if self._rendered_revision != self._draft.Revision():
            snapshot = self._draft.Snapshot()
            self._preview = None
            self._preview_revision = None
            self._pending_preview = None
            self._pending_confirmation = None
            self._DrawPreview()
            phase_list = self.query_one("#trial-phase-list", ListView)
            self._syncing_list = True

            try:
                await phase_list.clear()
                await phase_list.extend(ListItem(Label(markup=False)) for _ in snapshot.spec.phases)
                phase_list.index = snapshot.selected

            finally:
                self._syncing_list = False

            self._rendered_revision = self._draft.Revision()
            self.query_one(f"#{snapshot.focus}").focus()
            self._ApplyLayout()

        self._SetWaveStatus(message)

    async def _EditImmediately(self, edit: Callable[[], bool], success: str) -> None:
        """Validate a shortcut edit and report whether it changed the draft."""

        self._RememberFocus()

        try:
            changed = edit()

        except ValueError as error:
            await self._SyncDraft(str(error))

        else:
            await self._SyncDraft(success if changed else "No change")

    def _PhaseForm(self, *, add: bool) -> None:
        """Open a form whose edits preserve the selected phase's hidden controls."""

        self._DiscardFitBeforeEdit()
        self._RememberFocus()
        snapshot = self._draft.Snapshot()
        phase = snapshot.spec.phases[snapshot.selected]
        target_mode = phase.target_fraction is not None
        current = phase.target_fraction if target_mode else phase.drift_log_return_per_bar
        operation = self._draft.Add if add else self._draft.Edit
        title = "Add phase" if add else f"Edit phase {snapshot.selected + 1}"

        def Apply(bars: str, value: str) -> str:
            """Commit the two visible phase fields as one validated edit."""

            if not bars.strip().isascii() or not bars.strip().isdecimal():
                raise ValueError("Bars must be a positive decimal integer")

            field = "target_fraction" if target_mode else "drift_log_return_per_bar"
            changed = operation(replace(phase, bars=int(bars), **{field: float(value)}))

            return ("Phase added" if add else "Phase updated") if changed else "No change"

        label = "Phase target fraction (0.08 = +8%)" if target_mode else "Log return per bar (0.001 = rising drift)"
        self.push_screen(WaveForm(title, (("wave-bars", "Bars", str(1 if add else phase.bars)),
                                          ("wave-return", label, str(0 if add else current))), Apply), self._SyncDraft)

    def action_add_phase(self) -> None:
        """Insert a new phase using the keyboard form."""

        self._PhaseForm(add=True)

    async def action_duplicate_phase(self) -> None:
        """Duplicate the selected phase after its current position."""

        await self._EditImmediately(self._draft.Duplicate, "Phase duplicated")

    async def action_move_phase(self, offset: int) -> None:
        """Move the selected phase one place up or down."""

        await self._EditImmediately(partial(self._draft.Move, offset), "Phase moved")

    async def action_remove_phase(self) -> None:
        """Remove the selected phase if the remaining draft is valid."""

        await self._EditImmediately(self._draft.Remove, "Phase removed")

    async def action_undo(self) -> None:
        """Restore the previous draft and its selection and focus."""

        await self._EditImmediately(self._draft.Undo, "Edit undone")

    def action_paste_phases(self) -> None:
        """Validate the entire shorthand string before replacing any phase."""

        self._DiscardFitBeforeEdit()
        self._RememberFocus()

        def Apply(source: str) -> str:
            """Apply one parsed wave list with no extra escaping."""

            return "Waves pasted" if self._draft.Paste(source) else "No change"

        self.push_screen(WaveForm("Paste waves", (("wave-source", "Example  up:50,down:100,sideways:150", ""),), Apply),
                         self._SyncDraft)

    def _PresetForm(self, *, save: bool) -> None:
        """Use the existing exclusive preset publisher and strict JSON reader."""

        if not save:
            self._DiscardFitBeforeEdit()

        self._RememberFocus()
        snapshot = self._draft.Snapshot()

        def Apply(filename: str) -> str:
            """Save or reopen all scenario settings, including hidden parameters."""

            if save:
                path = SavePreset(snapshot.spec, filename)
                message = f"Saved preset {path.name}"

            else:
                self._draft.Open(LoadPreset(filename))
                message = "Wave preset opened"

            self._preset_path = filename

            return message

        title = "Save wave preset" if save else "Open wave preset"
        self.push_screen(WaveForm(title, (("wave-preset", "Preset JSON path", self._preset_path),), Apply), self._SyncDraft)

    def action_save_preset(self) -> None:
        """Save the complete draft as a new CLI-compatible JSON preset."""

        self._PresetForm(save=True)

    def action_open_preset(self) -> None:
        """Reopen a validated preset as one undoable edit."""

        self._PresetForm(save=False)

    def _DiscardFitBeforeEdit(self) -> None:
        """Avoid replacing a draft while its next edit is still in a dialog."""

        if self._fit_worker is not None and not self._ignore_fit:
            self._ignore_fit = True
            self._SetWaveStatus("Fit discarded · editing draft")

    def action_fit_reference(self) -> None:
        """Choose a local reference and explicit fit mode and generation seed."""

        if self._fit_worker is not None:
            self._SetWaveStatus("Waiting for the previous fit to finish" if self._ignore_fit else "Fitting reference… · Esc cancels")

            return

        self._RememberFocus()
        fit = self._draft.Snapshot().fit
        request = None

        def Validate(filename: str, mode: str, seed: str) -> str:
            """Validate the request before leaving the local reference dialog."""

            nonlocal request
            mode = mode.strip()

            if not filename.strip():
                raise ValueError("Enter a local reference CSV path")

            if mode not in {"statistical", "shape"}:
                raise ValueError("Choose statistical or shape fitting")

            request = (Path(filename).expanduser(), mode, int(seed))

            return "Fitting reference…"

        def Start(message: str | None) -> None:
            """Run the fit after the dialog closes and before any result is applied."""

            if message is None or request is None:
                return

            reference, mode, seed = request
            self._fit_request = (self._draft.Revision(), reference)
            self._ignore_fit = False
            self._SetWaveStatus(message)
            self._fit_worker = self.run_worker(partial(_FitReference, reference, mode=mode, seed=seed), thread=True, exit_on_error=False)

        inputs = (("fit-reference", "Local OHLCV CSV path", fit.reference if fit is not None else ""),
                  ("fit-mode", "Fit mode (statistical or shape)", "statistical"),
                  ("fit-seed", "Generation seed", "0"))
        self.push_screen(WaveForm("Fit a wave scenario from reference data", inputs, Validate), Start)

    def action_show_fit(self) -> None:
        """Open the complete current configuration with its original evidence."""

        self.push_screen(WaveFitReport(DescribeWaveFit(self._draft.Snapshot())))

    def action_help(self) -> None:
        """Show compact keyboard instructions for either layout."""

        self.push_screen(WaveForm(
            "Wave editor keys\n↑/↓ Select · Enter Edit · A Add · D Duplicate\n"
            "Shift+↑/↓ Move · Delete Remove · P Paste · Ctrl+Z Undo\n"
            "Tab Focus phases, preview or output prefix · F2 Preview\n"
            "F3 CSV + replay manifest · F4 HTML · Esc Cancel\n"
            "F5 Save preset · F6 Open preset · F7 Switch layout\n"
            "F8 Fit from a local CSV · F9 Fit details and full configuration"
        ))

    def action_change_layout(self) -> None:
        """Toggle compact and split views with the same keyboard selection."""

        self._layout = "split" if self._layout == "compact" else "compact"
        self._ApplyLayout()

    def action_preview(self) -> None:
        """Coalesce repeated requests and queue only the newest draft revision."""

        revision = self._draft.Revision()

        if self._preview_revision == revision or self._requested_revision == revision or (
            self._pending_preview is not None and self._pending_preview[0] == revision
        ):
            return

        try:
            plan = CompileScenario(self._draft.Snapshot().spec)

        except ValueError as error:
            self._SetWaveStatus(f"Preview blocked: {error}")

            return

        if self._preview_worker is None:
            self._StartWavePreview(revision, plan)

        else:
            self._pending_preview = (revision, plan)

            if self._export_worker is None and self._pending_confirmation is None:
                self._SetWaveStatus("Preview queued for current draft")

    def _StartWavePreview(self, revision: int, plan: ScenarioPlan) -> None:
        """Start a worker that reads one bounded prefix of the frozen plan."""

        self._pending_preview = None
        self._requested_revision = revision
        self._preview_worker = self.run_worker(partial(self._GenerateWavePreview, plan), thread=True, exit_on_error=False)

        if self._export_worker is None and self._pending_confirmation is None:
            self._SetWaveStatus("Generating preview…")

    def _GenerateWavePreview(self, plan: ScenarioPlan):
        """Generate one canonical prefix and display it at the raster clock precision."""

        data = MakePreview(plan)

        if self._image_widget is None:
            return data, None

        # Scenario clocks can retain microseconds. The raster display uses millisecond ticks.
        display = data.assign(datetime=data["datetime"].dt.floor("ms"))

        return data, _PreviewImage(display)

    def _SetWaveStatus(self, message: str) -> None:
        """Display status and errors in the same compact row in both layouts."""

        self.query_one("#trial-status", Static).update(message)

    def _RequestWaveExport(self, *, html: bool) -> None:
        """Freeze one plan and destination before asking for confirmation or exporting."""

        if self._export_worker is not None:
            return

        try:
            prefix = self.query_one("#trial-output", Input).value
            job = PrepareExport(CompileScenario(self._draft.Snapshot().spec), prefix, html=html)

        except (OSError, ValueError) as error:
            self._pending_confirmation = None
            self._SetWaveStatus(f"Export blocked: {error}")

            return

        if not html and job.config.horizon >= LONG_RUN and job != self._pending_confirmation:
            self._pending_confirmation = job
            self._SetWaveStatus(f"{job.config.horizon:,} bars · F3 confirm · Esc cancel")

            return

        self._pending_confirmation = None
        self._cancelled = Event()
        self._export_run += 1
        run = self._export_run
        self._SetWaveStatus("Exporting…")

        def Report(completed: int, total: int) -> None:
            """Send progress back to Textual with the frozen export's identity."""

            self.post_message(Progress(completed, total, run=run))

        self._export_worker = self.run_worker(partial(RunExport, job, self._cancelled, Report), thread=True, exit_on_error=False)

    def action_save(self) -> None:
        """Export the current wave scenario as complete CSV and a manifest."""

        self._RequestWaveExport(html=False)

    def action_html(self) -> None:
        """Export the current wave scenario as a complete offline chart."""

        self._RequestWaveExport(html=True)

    def on_input_changed(self, event: Input.Changed) -> None:
        """Require renewed confirmation whenever the destination changes."""

        if event.input.id == "trial-output" and self._pending_confirmation is not None:
            self._pending_confirmation = None
            self._SetWaveStatus("Destination changed · F3 to review the full export")

    def on_progress(self, event: Progress) -> None:
        """Ignore observations from cancelled or superseded exports."""

        if self._export_worker is not None and event.run == self._export_run and not self._cancelled.is_set():
            self._SetWaveStatus(f"Exporting {event.completed:,}/{event.total:,} bars")

    async def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        """Apply current fit and preview results and report staged exports."""

        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return

        worker = event.worker

        if worker is self._preview_worker:
            revision = self._requested_revision
            pending = self._pending_preview
            self._preview_worker = None
            self._requested_revision = None
            self._pending_preview = None
            current = self._draft.Revision()

            if pending is not None and pending[0] == current:
                self._StartWavePreview(*pending)

            elif revision == current:
                if event.state == WorkerState.SUCCESS:
                    self._preview, png = worker.result
                    self._preview_revision = revision

                    if self._image_widget is not None:
                        self.query_one("#trial-preview-image", self._image_widget).image = png
                        self._png_notice = "PNG rendering failed" if png is None else ""

                    self._DrawPreview()

                if self._export_worker is None and self._pending_confirmation is None:
                    status = "Preview ready" if event.state == WorkerState.SUCCESS else f"Preview failed: {worker.error}"
                    self._SetWaveStatus(status)

        elif worker is self._export_worker:
            self._export_worker = None

            if event.state == WorkerState.SUCCESS:
                self._SetWaveStatus(f"Saved {worker.result}")

            elif event.state == WorkerState.CANCELLED or isinstance(worker.error, Cancelled):
                self._SetWaveStatus("Export cancelled")

            else:
                self._SetWaveStatus(f"Export failed: {worker.error}")

            if self._quit_requested:
                self.exit()

        elif worker is self._fit_worker:
            revision, reference = self._fit_request
            self._fit_worker = None
            self._fit_request = None

            if self._ignore_fit:
                return

            if revision != self._draft.Revision():
                self._SetWaveStatus("Fit discarded · draft changed")

                return

            if event.state != WorkerState.SUCCESS:
                self._SetWaveStatus(f"Fit failed: {worker.error}")

                return

            spec, diagnostics = worker.result

            try:
                self._draft.ApplyFit(spec, diagnostics, reference=str(reference))

            except (TypeError, ValueError) as error:
                self._SetWaveStatus(f"Fit blocked: {error}")

            else:
                await self._SyncDraft("Fit applied · F9 details · F2 preview")

    def action_cancel_or_quit(self) -> None:
        """Cancel an active or pending export before treating Esc as quit."""

        if self._export_worker is not None:
            self._cancelled.set()
            self._SetWaveStatus("Cancelling export…")

        elif self._pending_confirmation is not None:
            self._pending_confirmation = None
            self._SetWaveStatus("Long run cancelled")

        elif self._fit_worker is not None:
            self._ignore_fit = True
            self._SetWaveStatus("Fit cancelled")

        else:
            self.exit()

    def action_request_quit(self) -> None:
        """Wait for a running export to clean up its staging files before quitting."""

        self._ignore_fit = True

        if self._export_worker is None:
            self.exit()

        else:
            self._quit_requested = True
            self.action_cancel_or_quit()

    def _ApplyLayout(self) -> None:
        """Set geometry before measuring the text chart after layout settles."""

        body = self.query_one("#trial-body", Container)
        body.set_class(self._layout == "split", "split")
        body.set_class(self.size.width >= 100, "wide")
        self.query_one("#trial-title", Static).update(f"PriceGenerator · Wave layout trial · {self._layout.title()}")
        spec = self._draft.Snapshot().spec
        clock = spec.clock
        start = clock.start if isinstance(clock, RegularClockSpec) else clock.windows[0].start
        display = self._START if clock == self._example_clock else start.isoformat()
        self.query_one("#trial-clock", Static).update(f"Start {display}   {clock.timeframe_seconds} s/bar   Seed {spec.seed}")
        self._DrawPhases()
        self.call_after_refresh(self._DrawPreview)

    def _DrawPhases(self) -> None:
        """Show exact bar intervals and keep detail provenance next to the phase."""

        phase_list = self.query_one("#trial-phase-list", ListView)
        snapshot = self._draft.Snapshot()
        spec = snapshot.spec
        selected = snapshot.selected

        for index, ((first, end), phase, item) in enumerate(zip(spec.PhaseIntervals(), spec.phases, phase_list.children)):
            marker = ">" if index == selected else " "
            value = phase.target_fraction if phase.target_fraction is not None else phase.drift_log_return_per_bar
            name = "Up" if value > 0 else "Down" if value < 0 else "Sideways"
            item.query_one(Label).update(
                f"{marker} {index + 1}  {name:<8} {first + 1:>3}–{end:<3}",
            )

        phase = spec.phases[selected]
        target_mode = phase.target_fraction is not None
        value = phase.target_fraction if target_mode else phase.drift_log_return_per_bar
        return_text = f"{value:+.2%}" if value else "0.00%"
        detail = f"{phase.bars} bars · {return_text} {'target' if target_mode else 'log/bar'}"
        if snapshot.fit is None:
            source = "Origin: planned input"
            fit = "Fit: —  Warnings: —"

        elif snapshot.fitted_phases[selected] is None:
            source = "Origin · manual phase"
            fit = "F9 configuration"

        else:
            original = snapshot.fit.spec.phases[snapshot.fitted_phases[selected]]
            source = "Origin · fit + manual" if phase != original else "Origin · fitted"
            fit = f"{original.bars} fit observations · F9"
        separator = "\n" if self._layout == "split" else "  "
        self.query_one("#trial-details", Static).update(f"{detail}{separator}{source}{separator}{fit}")

    def _DrawPreview(self) -> None:
        """Keep the symbolic full plan distinct from measured candles and prices."""

        spec = self._draft.Snapshot().spec
        total = spec.horizon
        count = len(self._preview) if self._preview is not None else 0
        width = min(max(self.size.width - 2, 1), total)
        segments = []

        for (first, end), phase in zip(spec.PhaseIntervals(), spec.phases, strict=True):
            value = phase.target_fraction if phase.target_fraction is not None else phase.drift_log_return_per_bar
            symbol = "U" if value > 0 else "D" if value < 0 else "S"
            segments.append(symbol * (round(end / total * width) - round(first / total * width)))

        marker = "└" + "─" * max(round(count / total * width) - 2, 0) + "┘" if count else ""
        self.query_one("#trial-plan", Static).update(
            f"Plan · {total} bars   U Up  D Down  S Sideways\n{''.join(segments)}\n{marker} {count} of {total} calculated",
        )
        preview = self.query_one("#trial-preview", Static)
        content = preview.content_size
        data = self._preview
        shown = False

        if self._image_widget is not None:
            widget = self.query_one("#trial-preview-image", self._image_widget)
            caption = self.query_one("#trial-preview-caption", Static)

            if data is None and widget.image is not None:
                widget.image = None

            height = min(18, content.height - 2)
            shown = widget.image is not None and content.width > 0 and height > 0
            caption.display = widget.display = shown

            if shown:
                widget.styles.max_height = height
                widget.styles.max_width = widget.get_content_width(Size(content.width, height), self.size)

        if data is None:
            preview.update("F2 previews this scenario")

            return

        title = f"Scenario OHLCV · {count} of {total}"
        summary = (f"O {data.open.iat[0]:.2f}  C {data.close.iat[-1]:.2f}  "
                   f"L {data.low.min():.2f}  H {data.high.max():.2f}")

        if shown:
            preview.update("")
            caption.update(f"{title} · PNG\n{summary}")

            return

        notice = f"\n{self._png_notice}" if self._png_notice else ""
        chart = DrawCandles(data, content.width, max(2, content.height - 4 - bool(notice)))
        preview.update(f"{title}\n{summary}{notice}\n{chart}")
