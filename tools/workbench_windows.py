"""Smoke-test the installed workbench in a real Windows ConPTY session."""

import os
from queue import Empty, Queue
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep


TIMEOUT = 15


def ReadOutput(process, output: Queue) -> None:
    """Forward the blocking ConPTY read without blocking the test's deadline."""

    try:
        while True:
            output.put(process.read(4096))

    except EOFError:
        output.put(None)

    except OSError as error:
        output.put(error)


def CheckSession(process, started: float, *, fallback: bool) -> None:
    """Drive keyboard input, focus, repaint and clean exit against the terminal display."""

    from pyte import Screen, Stream

    screen = Screen(80, 24)
    decoder = Stream(screen)
    output = Queue()
    reader = Thread(target=ReadOutput, args=(process, output), daemon=True)
    reader.start()

    def WaitFor(*markers: str) -> float:
        """Wait for rendered screen content and include the display on failure."""

        deadline = monotonic() + TIMEOUT

        while monotonic() < deadline:
            display = "\n".join(screen.display)

            if all(marker in display for marker in markers):
                return monotonic()

            try:
                chunk = output.get(timeout=max(0, deadline - monotonic()))

            except Empty:
                break

            if isinstance(chunk, OSError):
                raise RuntimeError(f"ConPTY read failed. Last screen:\n{display}") from chunk

            if chunk is None:
                raise RuntimeError(f"Workbench exited before displaying {markers}. Last screen:\n{display}")

            decoder.feed(chunk)

        raise RuntimeError(f"Timed out waiting for {markers}. Last screen:\n{display}")

    compact = ("of first 48 candles", "█ up  ░ down  ─ flat")

    if fallback:
        compact += ("PNG disabled by NO_COLOR",)

    ready = WaitFor("Preview ready", "> Seed", "F1 Help", *compact)
    print(f"Windows ConPTY 80x24 start to ready: {(ready - started) * 1000:.0f} ms", flush=True)

    process.write("\t\t")
    WaitFor("> Interval (s)")
    process.write("\x05\x15")
    WaitFor("Stale preview")
    process.write("60")
    WaitFor("> Interval (s)", "60 ", "Stale preview")
    process.write("\x1bOP")
    WaitFor("[Commands]", "Esc Back", "F2")
    process.write("\x1b")
    WaitFor("[Scenario]", "> Interval (s)", "Stale preview")

    refresh = monotonic()
    process.write("\x1bOQ")
    ready = WaitFor("Preview ready", "│ Preview", "> Interval (s)", *compact)
    print(f"Windows ConPTY F2 to ready: {(ready - refresh) * 1000:.0f} ms", flush=True)

    screen.resize(32, 120)
    process.setwinsize(32, 120)
    WaitFor("First 48 candles", "> Interval (s)")
    screen.resize(24, 80)
    process.setwinsize(24, 80)
    WaitFor("> Interval (s)", *compact)

    for label in ("Start (ISO)", "Model", "RNG engine", "Output prefix", "Preset JSON", "Seed"):
        process.write("\t")
        WaitFor(f"> {label}")

    process.write("\x11")
    deadline = monotonic() + TIMEOUT

    while process.isalive() and monotonic() < deadline:
        sleep(0.02)

    if process.isalive() or process.exitstatus != 0:
        raise RuntimeError(f"Workbench failed to quit cleanly with Ctrl+Q (exit={process.exitstatus})")


def Main() -> None:
    """Start only on Windows, in a temporary directory with no checkout imports."""

    if os.name != "nt":
        raise SystemExit("The native ConPTY smoke requires Windows.")

    for preview in ("text", "png"):
        print(f"Checking {preview} preview with NO_COLOR", flush=True)
        RunSession(preview)

    print("Passed native Windows ConPTY workbench smoke.")


def RunSession(preview: str) -> None:
    """Keep normal text and the requested PNG fallback in separate terminals."""

    from winpty import Backend, PtyProcess

    with TemporaryDirectory(prefix="pricegenerator-conpty-") as directory:
        started = monotonic()
        process = PtyProcess.spawn(
            [sys.executable, "-I", "-m", "pricegenerator.workbench", "--preview", preview], cwd=directory,
            env={**os.environ, "NO_COLOR": "1", "TERM": "xterm-256color"}, dimensions=(24, 80),
            # pywinpty 3.1.2 treats numeric zero as an unspecified backend.
            backend=str(Backend.ConPTY),
        )

        try:
            CheckSession(process, started, fallback=preview == "png")

        finally:
            process.close(force=True)


if __name__ == "__main__":
    Main()
