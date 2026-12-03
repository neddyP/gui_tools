"""Monitors, coordinates and pictures.

Three rulers measure the same screen:
  shot     pixels of the screenshot Claude gets. Every tool speaks only this one
  stream   real pixels of the captured frame. Mouse positions are sent in this one
  logical  the desktop's own units, which differ from real pixels when display scaling is on
"""

import io
import math
from dataclasses import dataclass
from functools import cached_property
from typing import NamedTuple

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .errors import ToolError

# An image costs one token per 28x28 patch. 2,700 tokens is 1920x1080 at full size.
PATCH, MAX_EDGE, MAX_TOKENS = 28, 2576, 2700
_MAX_PNG = 1_500_000
_RULER_LEFT, _RULER_TOP, _MAX_ZOOM = 44, 22, 4


def _affordable(w: float, h: float) -> bool:
    columns, rows = math.ceil(w / PATCH), math.ceil(h / PATCH)
    return max(columns, rows) * PATCH <= MAX_EDGE and columns * rows <= MAX_TOKENS


def fit(w: int, h: int) -> tuple[int, int]:
    """The largest size with the same shape that Claude sees without further shrinking."""
    if _affordable(w, h):
        return w, h
    low, high = 1, max(w, h)  # low always fits, high never does
    long, short = max(w, h), min(w, h)
    while low + 1 < high:
        middle = (low + high) // 2
        if _affordable(middle, max(round(middle * short / long), 1)):
            low = middle
        else:
            high = middle
    other = max(round(low * short / long), 1)
    return (low, other) if w >= h else (other, low)


@dataclass(frozen=True)
class Monitor:
    index: int
    connector: str
    x: int  # logical rectangle on the desktop
    y: int
    w: int
    h: int
    px_w: int  # real pixels
    px_h: int
    primary: bool = False

    @cached_property
    def shot(self) -> tuple[int, int]:
        return fit(self.px_w, self.px_h)

    def check(self, x: int, y: int):
        w, h = self.shot
        if not (0 <= x < w and 0 <= y < h):
            raise ToolError(f"({x}, {y}) is outside monitor {self.index}. Valid: x 0 to {w - 1}, y 0 to {h - 1}.")

    def contains(self, lx: float, ly: float) -> bool:
        return self.x <= lx < self.x + self.w and self.y <= ly < self.y + self.h

    def to_stream(self, x: float, y: float) -> tuple[float, float]:
        """Screenshot pixel -> the middle of the real pixels it covers."""
        w, h = self.shot
        return (x + 0.5) * self.px_w / w - 0.5, (y + 0.5) * self.px_h / h - 0.5

    def to_logical(self, x: float, y: float) -> tuple[float, float]:
        w, h = self.shot
        return self.x + (x + 0.5) * self.w / w, self.y + (y + 0.5) * self.h / h

    def from_logical(self, lx: float, ly: float) -> tuple[int, int]:
        """Desktop position -> screenshot pixel. Positions off this monitor give pixels outside the picture."""
        w, h = self.shot
        return math.floor((lx - self.x + 0.5) * w / self.w), math.floor((ly - self.y + 0.5) * h / self.h)


def shot(frame: Image.Image, mon: Monitor) -> Image.Image:
    return frame if frame.size == mon.shot else frame.resize(mon.shot, Image.Resampling.LANCZOS)


class Zoom(NamedTuple):
    image: Image.Image
    region: tuple[int, int, int, int]
    left: int  # where the zoomed content starts inside the image
    top: int
    scale: float  # zoomed pixels per screenshot pixel


def zoom(frame: Image.Image, mon: Monitor, region: list) -> Zoom:
    """Magnify part of the screen. Rulers on the edges count in screenshot pixels."""
    w, h = mon.shot
    x0, x1 = sorted((region[0], region[2]))
    y0, y1 = sorted((region[1], region[3]))
    x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise ToolError(f"That region is empty or off screen. Monitor {mon.index} spans 0,0 to {w},{h}.")
    rw, rh = x1 - x0, y1 - y0
    scale = min(_MAX_ZOOM, (MAX_EDGE - PATCH - _RULER_LEFT) / rw, (MAX_EDGE - PATCH - _RULER_TOP) / rh)
    while not _affordable(rw * scale + _RULER_LEFT, rh * scale + _RULER_TOP):
        scale *= 0.98
    size = max(round(rw * scale), 1), max(round(rh * scale), 1)
    fx, fy = mon.px_w / w, mon.px_h / h
    content = frame.resize(size, Image.Resampling.BICUBIC, box=(x0 * fx, y0 * fy, x1 * fx, y1 * fy))
    image = Image.new("RGB", (size[0] + _RULER_LEFT, size[1] + _RULER_TOP), "#1c1c1c")
    image.paste(content, (_RULER_LEFT, _RULER_TOP))
    _rulers(image, (x0, y0, x1, y1), scale)
    return Zoom(image, (x0, y0, x1, y1), _RULER_LEFT, _RULER_TOP, scale)


def _rulers(image: Image.Image, region: tuple, scale: float):
    draw, font = ImageDraw.Draw(image), ImageFont.load_default(size=13)
    x0, y0, x1, y1 = region

    def marks(start, end, gap):
        step = next((s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500) if s * scale >= gap), 1000)
        return range(-(-start // step) * step, end, step)

    for x in marks(x0, x1, 60):
        at = _RULER_LEFT + (x - x0 + 0.5) * scale
        draw.line((at, _RULER_TOP - 5, at, _RULER_TOP - 1), fill="#ffffff")
        draw.text((at, _RULER_TOP - 6), str(x), fill="#ffffff", font=font, anchor="mb")
    for y in marks(y0, y1, 30):
        at = _RULER_TOP + (y - y0 + 0.5) * scale
        draw.line((_RULER_LEFT - 5, at, _RULER_LEFT - 1, at), fill="#ffffff")
        draw.text((_RULER_LEFT - 7, at), str(y), fill="#ffffff", font=font, anchor="rm")


def draw_pointer(image: Image.Image, x: int, y: int) -> Image.Image:
    """The live picture has no mouse pointer in it, so that moving the mouse is not mistaken for a change."""
    arrow = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]
    ImageDraw.Draw(image).polygon([(x + dx, y + dy) for dx, dy in arrow], fill="#000000", outline="#ffffff")
    return image


def encode(image: Image.Image) -> tuple[bytes, str]:
    """PNG keeps text sharp. Photo-heavy screens would be many MB, so those become JPEG."""
    out = io.BytesIO()
    image.save(out, "PNG", compress_level=3)
    if out.tell() <= _MAX_PNG:
        return out.getvalue(), "image/png"
    for quality in (88, 70, 50):
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality, subsampling=0)
        if out.tell() <= _MAX_PNG * 2:
            break
    return out.getvalue(), "image/jpeg"


def changed(before: Image.Image, after: Image.Image, mon: Monitor) -> tuple | None:
    """The box (in screenshot pixels) around everything that looks different, or None."""
    if before.size != after.size:
        return 0, 0, *mon.shot
    step = 4
    difference = ImageChops.difference(before.reduce(step), after.reduce(step)).convert("L")
    box = difference.point(lambda value: 255 if value > 8 else 0).getbbox()
    if box is None:
        return None
    w, h = mon.shot
    fx, fy = step * w / mon.px_w, step * h / mon.px_h
    return int(box[0] * fx), int(box[1] * fy), min(math.ceil(box[2] * fx), w), min(math.ceil(box[3] * fy), h)
