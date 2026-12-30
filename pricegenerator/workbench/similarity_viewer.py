"""Display prepared scenario similarity evidence in a keyboard-driven terminal."""

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Static

from pricegenerator.scenarios.similarity_report import SimilarityMetric, SimilarityReport
from pricegenerator.workbench.similarity import SimilaritySummary


_STATUS = {"pass": "pass", "fail": "fail", "not-evaluated": "unassessed"}


class _ReportDetail(ModalScreen[None]):
    """Keep long seed lists and study information scrollable at terminal width."""

    BINDINGS = [Binding("escape", "dismiss", "Close", priority=True)]
    DEFAULT_CSS = """
    _ReportDetail { align: center middle; background: $background 80%; }
    _ReportDetail Vertical {
        width: 96; max-width: 100%; height: 90%; padding: 1 2;
        background: $surface; border: solid $primary;
    }
    _ReportDetail VerticalScroll { height: 1fr; }
    _ReportDetail #similarity-detail-text { height: auto; }
    """

    def __init__(self, title: str, text: str) -> None:
        """Store the prepared view without retaining an editable report."""

        super().__init__()
        self._title = title
        self._text = text

    def compose(self) -> ComposeResult:
        """Show the evidence and its navigation keys."""

        with Vertical():
            yield Static(Text(self._title, style="bold"))
            yield VerticalScroll(Static(Text(self._text), id="similarity-detail-text"))
            yield Static("↑/↓ or PgUp/PgDn Scroll   Esc Close")

    def on_mount(self) -> None:
        """Give the evidence initial keyboard focus."""

        self.query_one(VerticalScroll).focus()


class SimilarityViewer(App[None]):
    """Browse method-level metrics and per-seed observations from a saved report."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("left", "method(-1)", "Previous method", priority=True),
        Binding("right", "method(1)", "Next method", priority=True),
        Binding("i", "information", "Report info"),
        Binding("q", "quit", "Quit"),
    ]
    CSS = """
    Screen { padding: 0 1; }
    #similarity-method { height: auto; }
    #similarity-metrics { height: 1fr; margin: 1 0; }
    """

    def __init__(self, report: SimilarityReport) -> None:
        """Keep the original report and select its first declared method."""

        super().__init__()
        self._report = report
        self._methods = tuple(dict.fromkeys(metric.method for metric in report.metrics))
        self._method_index = 0

    def compose(self) -> ComposeResult:
        """Lay out the current method, metric table and keyboard controls."""

        yield Static(Text("PriceGenerator · Similarity report", style="bold"))
        yield Static(id="similarity-method")
        yield DataTable[str](id="similarity-metrics", cursor_type="row")
        yield Static("↑/↓ Metrics   ←/→ Methods   Enter Seeds   I Report info   Q Quit")

    def on_mount(self) -> None:
        """Prepare the table and let the keyboard select a metric immediately."""

        table = self.query_one(DataTable)
        table.add_columns("Metric", "Result", "Estimate", "Tolerance")
        self._ShowMethod()
        table.focus()

    def _ShowMethod(self) -> None:
        """Show statuses and median path values from the original method evidence."""

        method = self._methods[self._method_index]
        self._rows: tuple[SimilarityMetric, ...] = tuple(metric for metric in self._report.metrics if metric.method == method)
        summary = SimilaritySummary(self._report, method=method, columns=78)
        position = f"Method {self._method_index + 1}/{len(self._methods)}"
        context = f"{position} · {summary[0]} · {len(self._report.evaluation.protocol.seeds)} seeds"
        self.query_one("#similarity-method", Static).update(Text(context))
        table = self.query_one(DataTable)
        table.clear()

        for metric in self._rows:
            quantiles = metric.candidate_quantiles
            median = next((value for level, value in zip(quantiles.levels, quantiles.values) if level == .5), None)
            estimate = "—" if median is None else f"p50 {median:.4g}"
            table.add_row(Text(metric.reference.id), _STATUS[metric.decision.status], estimate, f"{metric.tolerance:.4g}")

        table.move_cursor(row=0)

    def action_method(self, offset: int) -> None:
        """Move between existing comparison methods without recalculation."""

        selected = (self._method_index + offset) % len(self._methods)

        if selected != self._method_index:
            self._method_index = selected
            self._ShowMethod()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Open the selected metric across every recorded seed."""

        metric = self._rows[event.cursor_row]
        lines = SimilaritySummary(self._report, method=metric.method, metric_id=metric.reference.id, columns=88)
        self.push_screen(_ReportDetail("Metric by seed", "\n".join(lines)))

    def action_information(self) -> None:
        """Show provenance and limitations from the original report."""

        evaluation = self._report.evaluation
        training = "Included in the JSON report" if self._report.TrainingUncertainty() is not None else "Unavailable"
        seeds = ", ".join(map(str, evaluation.protocol.seeds))
        lines = [
            f"Schema version {self._report.schema_version} · {evaluation.training_rows:,} training rows · "
            f"{evaluation.holdout_rows:,} held-out rows",
            f"Seeds: {seeds}",
            f"Training estimation uncertainty · {training}",
            "",
            *self._report.limitations,
        ]
        self.push_screen(_ReportDetail("Study information", "\n".join(lines)))
