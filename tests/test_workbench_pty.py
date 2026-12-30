"""Drive the installed Workbench through an offline pseudo-terminal."""

from contextlib import contextmanager
from importlib.util import find_spec
import os
from pathlib import Path
import re
from select import select
import signal
from struct import pack
import subprocess
import sys
from time import monotonic

import pytest


_MODULES = ("pty", "termios", "fcntl", "textual", "textual_image", "PIL", "resvg_py")
PTY_PREVIEW = pytest.mark.skipif(any(find_spec(name) is None for name in _MODULES),
                                 reason="requires a POSIX PTY and the terminal-png extra")
_DA = b"\x1b[c"
_SIXEL = re.compile(rb"\x1bP[0-9;]*q(.*?)\x1b\\", re.DOTALL)
_RASTER = re.compile(rb'"\d+;\d+;(\d+);(\d+)')
_PREVIEWS = {
    "sixel": "PNG · First 48 of 160",
    "unsupported": "PNG needs Sixel",
    "unanswered": "PNG needs Sixel",
    "no-color": "PNG disabled by NO_COLOR",
}


class WorkbenchPTY:
    """Observe Linux terminal bytes and answer only the declared capability query."""

    def __init__(self, process, master, slave, mode):
        """Keep PTY descriptors available after exit to check restored modes."""

        self.process = process
        self.master = master
        self.slave = slave
        self.mode = mode
        self.probed = False

    def Write(self, keys: bytes) -> None:
        """Send real terminal keyboard bytes or a capability reply."""

        os.write(self.master, keys)

    def Resize(self, columns: int, rows: int) -> None:
        """Update terminal geometry and notify the independent process."""

        _Resize(self.slave, columns, rows)
        self.process.send_signal(signal.SIGWINCH)

    def Wait(self, *markers: str, older_image: bytes = b"", expected_image: bytes | None = None,
             timeout: float = 15) -> bytes:
        """Wait for visible preview text and, where supported, a complete new raster."""

        deadline = monotonic() + timeout
        output = bytearray()

        while self.process.poll() is None and (remaining := deadline - monotonic()) > 0:
            readable, _, _ = select((self.master,), (), (), min(remaining, .1))

            if not readable:
                continue

            output.extend(os.read(self.master, 65536))

            if not self.probed and _DA in output:
                self.probed = True

                if self.mode == "sixel":
                    self.Write(b"\x1b[?1;2;4c")

                elif self.mode == "unsupported":
                    self.Write(b"\x1b[?1;2c")

            # Rich splits text spans with SGR resets and paints the terminal using cursor movements.
            text = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", _SIXEL.sub(b"", output))

            if all(marker.encode() in text for marker in markers):
                if self.mode == "sixel" and (older_image or any("PNG" in marker for marker in markers)):
                    image = next((match[1] for match in _SIXEL.finditer(output)
                                  if match[1] != older_image and _RASTER.search(match[1])
                                  and (expected_image is None or match[1] == expected_image)), None)

                    if image is not None:
                        return image

                else:
                    if self.mode != "sixel":
                        assert not _SIXEL.search(output), "Text preview emitted a Sixel image"

                    return bytes(output)

            assert len(output) < 4_000_000, "Workbench emitted excessive terminal data before it was ready"

        excerpt = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", _SIXEL.sub(b"", output))[-1200:]
        raise AssertionError(f"Workbench did not render {markers} before the deadline: {excerpt!r}")

    def Quit(self) -> None:
        """Drain output through Ctrl+Q and require a normal subprocess exit."""

        self.Write(b"\x11")
        deadline = monotonic() + 8
        output = bytearray()

        while (remaining := deadline - monotonic()) > 0:
            readable, _, _ = select((self.master,), (), (), min(remaining, .1))

            if readable:
                output.extend(os.read(self.master, 65536))

            elif self.process.poll() is not None:
                break

        assert self.process.poll() == 0, "Ctrl+Q failed to close the terminal Workbench"
        assert b"\x1b[?1049l" in output and b"\x1b[?25h" in output, "Workbench did not restore screen and cursor"


def _Resize(slave: int, columns: int, rows: int) -> None:
    """Supply realistic cell dimensions for the raster capability probe."""

    from fcntl import ioctl
    from termios import TIOCSWINSZ

    ioctl(slave, TIOCSWINSZ, pack("HHHH", rows, columns, columns * 9, rows * 18))


@contextmanager
def _Launch(directory: Path, mode: str):
    """Run the actual module entry point outside the checkout with no external terminal."""

    from pty import openpty
    from termios import tcgetattr

    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith("COV_CORE_") and name not in ("PYTHONHOME", "PYTHONPATH", "TMUX", "NO_COLOR")}
    environment.update(TERM="xterm-256color", PYTHONIOENCODING="utf-8")

    if mode == "no-color":
        environment["NO_COLOR"] = "1"

    master, slave = openpty()
    process = None

    try:
        _Resize(slave, 80, 24)
        original = tcgetattr(slave)
        process = subprocess.Popen(
            (sys.executable, "-I", "-X", "utf8", "-m", "pricegenerator.workbench", "--preview", "png", "--config", "preview.json"),
            stdin=slave, stdout=slave, stderr=slave, cwd=directory, env=environment, start_new_session=True,
        )
        yield WorkbenchPTY(process, master, slave, mode), original

    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)

        os.close(slave)
        os.close(master)


@PTY_PREVIEW
@pytest.mark.parametrize("mode", tuple(_PREVIEWS))
def test_PNGPreviewOfflinePTY(tmp_path, mode):
    """Check real startup, graphics or fallback, F2, resize, and terminal restoration."""

    from termios import tcgetattr

    from pricegenerator import GenerationConfig
    from pricegenerator.workbench.session import SavePreset

    SavePreset(GenerationConfig(seed=42, horizon=160, timeframe_seconds=60, model="regime_v3", rng_engine="pcg64"),
               tmp_path / "preview.json")
    started = monotonic()

    with _Launch(tmp_path, mode) as (terminal, original):
        banner = _PREVIEWS[mode]
        text_chart = ("of first 48 candles", "█ up") if mode != "sixel" else ()
        initial = terminal.Wait(banner, "Preview ready", "> Seed", *text_chart)
        startup = monotonic() - started
        assert terminal.probed == (mode != "no-color"), "The capability probe did not follow its declared path"
        terminal.Write(b"\x05\x15")
        terminal.Wait("Stale preview")
        terminal.Write(b"73")
        terminal.Wait("73      ")
        refresh = monotonic()
        terminal.Write(b"\x1bOQ")
        fresh = terminal.Wait("Preview ready", older_image=initial, timeout=8)
        f2 = monotonic() - refresh

        terminal.Resize(120, 32)
        wide_chart = ("First 48 candles",) if mode != "sixel" else ()
        wide = terminal.Wait(banner, "> Seed", *wide_chart, older_image=fresh)
        terminal.Resize(80, 24)
        narrow = terminal.Wait(banner, "> Seed", *text_chart, expected_image=fresh if mode == "sixel" else None)

        if mode == "sixel":
            assert _RASTER.search(wide).groups() != _RASTER.search(narrow).groups(), "Resize did not change raster geometry"
            assert narrow == fresh, "Resize did not restore the refreshed narrow preview"

        terminal.Quit()
        assert tcgetattr(terminal.slave) == original, "Terminal modes changed after Workbench exit"

    print(f"Offline PTY {mode}: startup {startup:.3f}s, F2 {f2:.3f}s")
