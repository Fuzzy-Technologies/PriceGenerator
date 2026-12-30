"""Launch the experimental, offline Textual workbench from an installed package."""

import argparse
import asyncio
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
import sys

from pricegenerator.config import GenerationConfig
from pricegenerator.scenarios import ScenarioSpec
from pricegenerator.workbench.session import LoadPreset


def _Offline(event: str, _args: tuple[object, ...]) -> None:
    """Keep this standalone process offline after its local event loop is created."""

    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"):
        raise RuntimeError("The workbench runs offline")


def Main() -> None:
    """Check the optional dependency and start an interactive research session."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Read initial settings from a JSON scenario preset.")
    parser.add_argument("--preview", choices=("text", "png"), default="text", help="Select the workbench preview format.")
    parser.add_argument("--wave-layout", nargs="?", const="auto", choices=("auto", "compact", "split"),
                        help="Open the wave editor. Auto follows terminal width until F7 selects a layout.")
    arguments = parser.parse_args()

    if find_spec("textual") is None:
        extra = "terminal-png" if arguments.preview == "png" else "terminal"
        parser.error(f"Install the optional workbench with pip install 'pricegenerator[{extra}]'.")

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("The workbench needs an interactive terminal. Use pricegenerator for batch commands.")

    try:
        config = None if arguments.config is None else LoadPreset(arguments.config)

    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))

    if arguments.wave_layout and isinstance(config, GenerationConfig):
        parser.error("The wave editor requires a wave scenario preset.")

    if isinstance(config, ScenarioSpec) and not arguments.wave_layout:
        arguments.wave_layout = "auto"

    if arguments.wave_layout and arguments.preview != "text":
        parser.error("The wave editor uses text preview.")

    # Windows needs a loopback wakeup socket when initializing its event loop.
    with closing(asyncio.SelectorEventLoop()) as loop:
        sys.addaudithook(_Offline)
        from pricegenerator.workbench.app import WaveLayoutTrial, Workbench

        try:
            app = WaveLayoutTrial(arguments.wave_layout, spec=config) if arguments.wave_layout else Workbench(config, preview=arguments.preview)
            loop.run_until_complete(app.run_async())

        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())


if __name__ == "__main__":
    Main()
