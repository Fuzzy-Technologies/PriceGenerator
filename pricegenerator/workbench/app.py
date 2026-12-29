"""Provide the keyboard-first Textual adapter for the offline research session."""

from datetime import datetime
from functools import partial
import re
from math import ceil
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
from textual.suggester import SuggestFromList
from textual.widgets import Input, Label, ListItem, ListView, Rule, Select, Static
from textual.worker import Worker, WorkerState

from pricegenerator.config import REGIME_MODEL_VERSIONS, GenerationConfig
from pricegenerator.rng import RNG_ENGINE_CHOICES
from pricegenerator.scenarios import PhaseSpec, RegularClockSpec, ScenarioSpec
from pricegenerator.workbench.png import ProbeImageWidget, RasterizePreview
from pricegenerator.workbench.session import (
    LONG_RUN, Cancelled, DrawCandles, Export, LoadPreset, MakePreview, PrepareExport, RunExport, SavePreset,
)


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


class Progress(Message):
    """Carry one observed chunk boundary from the worker to the event loop."""

    def __init__(self, completed: int, total: int) -> None:
        """Store immutable progress counters and their observation time."""

        super().__init__()
        self.completed = completed
        self.total = total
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

        try:
            return data, RasterizePreview(data)

        except (ImportError, OSError, RuntimeError, ValueError):
            return data, None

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


class WaveTrialPreview(Static):
    """Measure the trial plot after Textual resizes its own pane."""

    def on_resize(self) -> None:
        """Redraw when a terminal resize has settled on new content dimensions."""

        self.app._DrawPreview()


class WaveLayoutTrial(App[None]):
    """Compare two layouts with an immutable wave fixture and a computed prefix."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f2", "preview", "Recompute preview", priority=True),
        Binding("f7", "change_layout", "Switch layout", priority=True),
        Binding("escape,ctrl+q", "quit", "Quit", priority=True),
    ]
    CSS = """
    Screen { background: #1c1c1c; color: #e4e4e4; padding: 0 1; }
    #trial-title { height: 1; color: #00f6ff; text-style: bold; }
    #trial-clock, #trial-keys { height: 1; }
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
    #trial-keys { background: #101044; }
    """
    _START = "2026-01-03T05:30:00.123456+05:30"
    _PHASE_NAMES = ("Up", "Down", "Sideways")
    _PHASE_SYMBOLS = "UDS"

    def __init__(self, layout: str) -> None:
        """Set up the trial fixture without changing the generation workbench."""

        super().__init__()
        self._layout = layout
        self._plan = ScenarioSpec(
            tuple(PhaseSpec(bars, drift_log_return_per_bar=drift) for bars, drift in (
                (50, 0.001), (100, -0.001), (150, 0.0),
            )),
            seed=42,
            clock=RegularClockSpec(datetime.fromisoformat(self._START), 60),
        )
        self._preview: DataFrame | None = None

    def compose(self) -> ComposeResult:
        """Mount the same phase list, detail and preview widgets in both layouts."""

        yield Static(id="trial-title", markup=False)
        yield Static(f"Start {self._START}   60 s/bar   PCG64   Seed {self._plan.seed}", id="trial-clock", markup=False)
        yield Static(id="trial-plan", markup=False)

        with Container(id="trial-body"):
            with Vertical(id="trial-phases"):
                yield Static("Phases", id="trial-phase-title", markup=False)
                yield ListView(*(ListItem(Label(markup=False)) for _ in self._plan.phases), id="trial-phase-list")
                yield Static(id="trial-details", markup=False)

            yield WaveTrialPreview(id="trial-preview", markup=False)

        yield Static(" ↑/↓ Select phase   F2 Preview   F7 Switch layout   Esc Quit", id="trial-keys", markup=False)

    def on_mount(self) -> None:
        """Focus the list before showing the first measured preview."""

        self.query_one("#trial-phase-list", ListView).focus()
        self.action_preview()

    def on_resize(self, _event: events.Resize) -> None:
        """Reflow the current state without replacing widgets or preview rows."""

        self._ApplyLayout()

    def on_list_view_highlighted(self, _event: ListView.Highlighted) -> None:
        """Describe the selected phase without requesting another preview."""

        self._DrawPhases()

    def action_change_layout(self) -> None:
        """Toggle compact and split views with the same keyboard selection."""

        self._layout = "split" if self._layout == "compact" else "compact"
        self._ApplyLayout()

    def action_preview(self) -> None:
        """Compute an independent 2.3-engine demo with the existing preview path."""

        clock = self._plan.clock
        self._preview = MakePreview(GenerationConfig(
            seed=self._plan.seed,
            horizon=self._plan.horizon,
            start=clock.start,
            timeframe_seconds=clock.timeframe_seconds,
            model="regime_v3",
            rng_engine="pcg64",
        ))
        self._ApplyLayout()

    def _ApplyLayout(self) -> None:
        """Set geometry before measuring the text chart after layout settles."""

        body = self.query_one("#trial-body", Container)
        body.set_class(self._layout == "split", "split")
        body.set_class(self.size.width >= 100, "wide")
        self.query_one("#trial-title", Static).update(f"PriceGenerator · Wave layout trial · {self._layout.title()}")
        self._DrawPhases()
        self.call_after_refresh(self._DrawPreview)

    def _DrawPhases(self) -> None:
        """Show exact bar intervals and keep detail provenance next to the phase."""

        phase_list = self.query_one("#trial-phase-list", ListView)
        selected = phase_list.index if phase_list.index is not None else 0
        intervals = self._plan.PhaseIntervals()

        for index, (first, end) in enumerate(intervals):
            marker = ">" if index == selected else " "
            phase_list.children[index].query_one(Label).update(
                f"{marker} {index + 1}  {self._PHASE_NAMES[index]:<8} {first + 1:>3}–{end:<3}",
            )

        phase = self._plan.phases[selected]
        per_bar = f"{phase.drift_log_return_per_bar:+.2%}" if phase.drift_log_return_per_bar else "0.00%"
        detail = f"{phase.bars} bars · {per_bar} log/bar"
        source = "Origin: planned input"
        fit = "Fit: —  Warnings: —"
        separator = "\n" if self._layout == "split" else "  "
        self.query_one("#trial-details", Static).update(f"{detail}{separator}{source}{separator}{fit}")

    def _DrawPreview(self) -> None:
        """Keep the symbolic full plan distinct from measured candles and prices."""

        if self._preview is None:
            return

        total = self._plan.horizon
        count = len(self._preview)
        width = min(self.size.width - 2, total)
        intervals = self._plan.PhaseIntervals()
        segments = [symbol * (round(end / total * width) - round(first / total * width))
                    for symbol, (first, end) in zip(self._PHASE_SYMBOLS, intervals, strict=True)]
        marker = "└" + "─" * max(round(count / total * width) - 2, 0) + "┘"
        self.query_one("#trial-plan", Static).update(
            f"Plan · {total} bars   U Up  D Down  S Sideways\n{''.join(segments)}\n{marker} {count} of {total} calculated",
        )
        preview = self.query_one("#trial-preview", Static)
        content = preview.content_size
        data = self._preview
        summary = (f"O {data.open.iat[0]:.2f}  C {data.close.iat[-1]:.2f}  "
                   f"L {data.low.min():.2f}  H {data.high.max():.2f}")
        chart = DrawCandles(data, content.width, max(2, content.height - 4))
        preview.update(f"2.3 demo OHLCV · {count} of {total}\n{summary}\n{chart}")
