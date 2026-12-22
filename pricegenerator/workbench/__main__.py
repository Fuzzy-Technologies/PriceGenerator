"""Launch the experimental, offline Textual workbench from an installed package."""

import argparse
import asyncio
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
import sys

from pricegenerator.cli import _ReadJSON
from pricegenerator.config import GenerationConfig


def _Offline(event: str, _args: tuple[object, ...]) -> None:
    """Keep this standalone process offline after its local event loop is created."""

    if event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"):
        raise RuntimeError("The workbench runs offline")


def Main() -> None:
    """Check the optional dependency and start an interactive research session."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Read initial settings from a JSON GenerationConfig.")
    parser.add_argument("--preview", choices=("text", "png"), default="text", help="Select the workbench preview format.")
    arguments = parser.parse_args()

    if find_spec("textual") is None:
        extra = "terminal-png" if arguments.preview == "png" else "terminal"
        parser.error(f"Install the optional workbench with pip install 'pricegenerator[{extra}]'.")

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("The workbench needs an interactive terminal. Use pricegenerator for batch commands.")

    try:
        values = {} if arguments.config is None else _ReadJSON(arguments.config)

        if not isinstance(values, dict):
            raise ValueError("configuration JSON must be an object")

        config = GenerationConfig.FromDict(values)

    except (OSError, ValueError) as error:
        parser.error(str(error))

    # Windows needs a loopback wakeup socket when initializing its event loop.
    with closing(asyncio.SelectorEventLoop()) as loop:
        sys.addaudithook(_Offline)
        from pricegenerator.workbench.app import Workbench

        try:
            loop.run_until_complete(Workbench(config, preview=arguments.preview).run_async())

        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())


if __name__ == "__main__":
    Main()
