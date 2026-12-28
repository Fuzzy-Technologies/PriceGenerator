"""Adapt the existing raster export to a native terminal graphics widget."""

from contextlib import contextmanager, suppress
from importlib.util import find_spec
from io import BytesIO
import os
import sys

from pricegenerator.rendering.api import PrepareChart
from pricegenerator.rendering.exports import RenderPNG


@contextmanager
def _VTOutput():
    """Enable Windows VT output only for the probe, before the driver starts."""

    if sys.platform != "win32" or not sys.__stdout__.isatty():
        yield

        return

    from textual.drivers.win32 import (
        ENABLE_PROCESSED_OUTPUT, ENABLE_VIRTUAL_TERMINAL_PROCESSING, get_console_mode, set_console_mode,
    )

    terminal = sys.__stdout__
    original = get_console_mode(terminal)
    mode = original | ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING

    if mode == original:
        yield

        return

    if not set_console_mode(terminal, mode):
        raise OSError("Could not enable Windows terminal output for PNG detection")

    try:
        yield

    finally:
        set_console_mode(terminal, original)


def ProbeImageWidget():
    """Choose a native image widget before Textual takes ownership of stdin."""

    if "NO_COLOR" in os.environ:
        return None, "PNG disabled by NO_COLOR"

    if any(find_spec(name) is None for name in ("textual_image", "PIL", "resvg_py")):
        return None, "PNG needs [terminal-png]"

    try:
        with _VTOutput():
            from textual_image import renderable, widget

    except UnicodeDecodeError:
        # A partial UTF-8 character may remain queued after the probe reads its first byte.
        if os.name == "posix":
            import termios

            with suppress(termios.error):
                termios.tcflush(sys.__stdin__.fileno(), termios.TCIFLUSH)

        return None, "PNG setup failed"

    except (ImportError, OSError, ZeroDivisionError):
        return None, "PNG setup failed"

    # The upstream Kitty probe does not correlate an acknowledgment with its request.
    if renderable.Image is renderable.SixelImage:
        return widget.SixelImage, ""

    return None, "PNG needs Sixel"


def RasterizePreview(data):
    """Rasterize the bounded chart and decode its actual PNG in memory."""

    from PIL import Image

    png = RenderPNG(PrepareChart(data, width=720, height=440))

    with Image.open(BytesIO(png), formats=("PNG",)) as image:
        return image.copy()
