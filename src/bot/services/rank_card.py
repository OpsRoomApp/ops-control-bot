"""Career rank card: 1200x630, dark navy with gold accent.

Header: OPS ROOM / CAREER LADDER. Gold rank stripes, big rank name, the
airline name and its real logo on a white plate (logo from the OPS ROOM app
catalog, never drawn), a progress bar to the next rank with the real progress
value, and the OPSROOM.LIVE footer.
"""

from __future__ import annotations

import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from bot.services import career

CARD_WIDTH = 1200
CARD_HEIGHT = 630

NAVY_TOP = (7, 18, 38)
NAVY_BOTTOM = (16, 40, 78)
GOLD = (232, 180, 74)
GOLD_LIGHT = (247, 219, 158)
WHITE = (246, 249, 253)
MUTED = (142, 164, 196)
TRACK = (29, 54, 92)
TRACK_EDGE = (62, 88, 128)
HAIRLINE = (42, 64, 100)
PLATE = (255, 255, 255)

_LEFT = 72
_RIGHT = CARD_WIDTH - 72
_TRACK_WIDTH = 640
_TRACK_HEIGHT = 14
_PLATE_SIZE = 250
_PLATE_X = 878
_PLATE_Y = 150

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _assets_dir() -> Path:
    value = str(os.environ.get("ASSETS_DIR") or "").strip()
    return Path(value) if value else _REPO_ROOT / "assets"


@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    path = _assets_dir() / "fonts" / "Sanchez-Regular.ttf"
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


def _font_italic(size: int) -> ImageFont.FreeTypeFont:
    path = _assets_dir() / "fonts" / "Sanchez-Italic.ttf"
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return _font(size)


def progress_pixels(progress: float | None, track_width: int = _TRACK_WIDTH) -> int:
    """Filled pixels of the progress bar for a 0..1 value. None = 0 pixels."""
    if progress is None:
        return 0
    try:
        value = float(progress)
    except (TypeError, ValueError):
        return 0
    if value != value:
        return 0
    value = max(0.0, min(1.0, value))
    return int(round(track_width * value))


def _tracked_width(draw: ImageDraw.ImageDraw, text: str, font, tracking: int) -> float:
    if not text:
        return 0.0
    total = sum(draw.textlength(ch, font=font) for ch in text)
    return total + tracking * max(0, len(text) - 1)


def _draw_tracked(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, font, fill, tracking: int = 0) -> float:
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + tracking
    return x


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _fit_rank_name(draw: ImageDraw.ImageDraw, text: str, max_width: int):
    """Biggest font that keeps the name on one line, else the best 2-line fit.

    One line: up to 96 px. Two lines: up to 72 px, so the name, airline and
    progress bar never overlap.
    """
    for size in range(96, 62, -2):
        font = _font(size)
        if draw.textlength(text, font=font) <= max_width:
            return font, [text], size
    for size in range(72, 46, -2):
        font = _font(size)
        lines = _wrap(draw, text, font, max_width)
        if len(lines) <= 2 and all(draw.textlength(line, font=font) <= max_width for line in lines):
            return font, lines, size
    font = _font(46)
    return font, _wrap(draw, text, font, max_width)[:2], 46


def _load_logo(logo_path: Path | str | None, box: int) -> Image.Image | None:
    if not logo_path:
        return None
    try:
        with Image.open(logo_path) as raw:
            logo = raw.convert("RGBA")
    except Exception:
        return None
    if logo.width <= 0 or logo.height <= 0:
        return None
    scale = min(box / logo.width, box / logo.height)
    size = (max(1, int(round(logo.width * scale))), max(1, int(round(logo.height * scale))))
    return logo.resize(size, Image.LANCZOS)


def _stripe_polygon(x: float, y: float, width: float, height: float, slant: float) -> list[tuple[float, float]]:
    return [(x + slant, y), (x + slant + width, y), (x + width, y + height), (x, y + height)]


def _star_points(cx: float, cy: float, outer: float, inner: float) -> list[tuple[float, float]]:
    import math

    points: list[tuple[float, float]] = []
    for i in range(10):
        angle = -math.pi / 2 + i * math.pi / 5
        radius = outer if i % 2 == 0 else inner
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def _gradient(width: int, height: int) -> Image.Image:
    image = Image.new("RGB", (width, height), NAVY_TOP)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / max(1, height - 1)
        colour = tuple(int(round(NAVY_TOP[i] + (NAVY_BOTTOM[i] - NAVY_TOP[i]) * t)) for i in range(3))
        draw.line([(0, y), (width, y)], fill=colour)
    return image


def render_rank_card_image(profile: dict[str, Any], logo_path: Path | str | None = None) -> Image.Image:
    """Build the card as a Pillow image (RGB, 1200x630)."""
    rank = career.normalise_rank(profile.get("rank_id"))
    if not rank:
        raise ValueError("Unknown career rank")
    info = career.rank_info(rank) or {}
    next_info = career.next_rank(rank)
    airline = str(profile.get("airline") or "").strip()
    airline_code = str(profile.get("airline_code") or "").strip().upper()
    progress = profile.get("progress")
    if progress is not None:
        try:
            progress = max(0.0, min(1.0, float(progress)))
        except (TypeError, ValueError):
            progress = None

    base = _gradient(CARD_WIDTH, CARD_HEIGHT).convert("RGBA")
    overlay = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # Soft gold glow in the top-left corner for depth (blurred so no hard edge shows).
    from PIL import ImageFilter

    od.ellipse((-260, -320, 560, 320), fill=(232, 180, 74, 34))
    overlay = overlay.filter(ImageFilter.GaussianBlur(120))
    base = Image.alpha_composite(base, overlay)
    draw = ImageDraw.Draw(base)

    # ---- header ------------------------------------------------------------
    end = _draw_tracked(draw, (_LEFT, 50), "OPS ROOM", _font(21), GOLD, tracking=6)
    draw.rectangle((end + 14, 52, end + 16, 74), fill=GOLD)
    _draw_tracked(draw, (end + 32, 50), "CAREER LADDER", _font(21), WHITE, tracking=5)
    draw.line([(_LEFT, 100), (_RIGHT, 100)], fill=HAIRLINE, width=1)

    # ---- rank stripes ------------------------------------------------------
    stripes = int(info.get("stripes") or 1)
    stripe_x, stripe_y, stripe_w, stripe_h, stripe_slant, stripe_gap = _LEFT, 128, 24, 82, 14, 18
    for i in range(4):
        x = stripe_x + i * (stripe_w + stripe_gap)
        polygon = _stripe_polygon(x, stripe_y, stripe_w, stripe_h, stripe_slant)
        if i < stripes:
            draw.polygon(polygon, fill=GOLD)
        else:
            draw.polygon(polygon, fill=(17, 36, 68))
            draw.line(polygon + [polygon[0]], fill=TRACK_EDGE, width=2)
    if info.get("training_mark"):
        cx = stripe_x + 4 * (stripe_w + stripe_gap) + 26
        cy = stripe_y + stripe_h / 2
        draw.polygon(_star_points(cx, cy, 19, 8), fill=GOLD)

    # ---- rank name ---------------------------------------------------------
    name = str(info.get("name") or rank)
    name_font, name_lines, name_size = _fit_rank_name(draw, name, 720)
    line_height = int(name_size * 1.06)
    y = 232 if len(name_lines) == 1 else 226
    for line in name_lines:
        draw.text((_LEFT, y), line, font=name_font, fill=WHITE)
        y += line_height

    # ---- airline line ------------------------------------------------------
    y += 8
    if airline:
        draw.text((_LEFT, y), airline, font=_font_italic(34), fill=GOLD_LIGHT)

    # ---- progress ----------------------------------------------------------
    bar_y = 486
    label_y = 456
    label_font = _font(17)
    if next_info is None:
        label = "HIGHEST RANK REACHED"
        right_text = "TOP RANK"
        right_colour = GOLD
        fill_px = _TRACK_WIDTH
    else:
        label = f"NEXT RANK  {next_info['name'].upper()}"
        fill_px = progress_pixels(progress)
        if progress is None:
            right_text = "NOT REPORTED"
            right_colour = MUTED
        else:
            right_text = f"{int(round(progress * 100))}%"
            right_colour = GOLD
    _draw_tracked(draw, (_LEFT, label_y), label, label_font, MUTED, tracking=2)
    right_font = _font(22)
    right_w = _tracked_width(draw, right_text, right_font, 1)
    _draw_tracked(draw, (_LEFT + _TRACK_WIDTH - right_w, label_y - 4), right_text, right_font, right_colour, tracking=1)

    draw.rounded_rectangle(
        (_LEFT, bar_y, _LEFT + _TRACK_WIDTH, bar_y + _TRACK_HEIGHT),
        radius=_TRACK_HEIGHT // 2,
        fill=TRACK,
        outline=TRACK_EDGE,
        width=1,
    )
    if fill_px > 0:
        width = max(_TRACK_HEIGHT, fill_px)
        draw.rounded_rectangle(
            (_LEFT, bar_y, _LEFT + width, bar_y + _TRACK_HEIGHT),
            radius=_TRACK_HEIGHT // 2,
            fill=GOLD,
        )

    # ---- logo plate --------------------------------------------------------
    logo = _load_logo(logo_path, _PLATE_SIZE - 56)
    if logo is not None:
        shadow = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        sd.rounded_rectangle(
            (_PLATE_X, _PLATE_Y + 10, _PLATE_X + _PLATE_SIZE, _PLATE_Y + _PLATE_SIZE + 10),
            radius=30,
            fill=(2, 8, 20, 120),
        )
        base = Image.alpha_composite(base, shadow)
        draw = ImageDraw.Draw(base)
        draw.rounded_rectangle(
            (_PLATE_X, _PLATE_Y, _PLATE_X + _PLATE_SIZE, _PLATE_Y + _PLATE_SIZE),
            radius=30,
            fill=PLATE,
        )
        left = _PLATE_X + (_PLATE_SIZE - logo.width) // 2
        top = _PLATE_Y + (_PLATE_SIZE - logo.height) // 2
        base.alpha_composite(logo, (left, top))
        draw = ImageDraw.Draw(base)

    # ---- footer ------------------------------------------------------------
    draw.line([(_LEFT, 566), (_RIGHT, 566)], fill=HAIRLINE, width=1)
    _draw_tracked(draw, (_LEFT, 584), "OPSROOM.LIVE", _font(18), GOLD, tracking=5)
    right_label = "CAREER LADDER"
    rw = _tracked_width(draw, right_label, _font(16), 4)
    _draw_tracked(draw, (_RIGHT - rw, 586), right_label, _font(16), MUTED, tracking=4)

    return base.convert("RGB")


def render_rank_card(profile: dict[str, Any], logo_path: Path | str | None = None) -> bytes:
    """Return the card as PNG bytes."""
    image = render_rank_card_image(profile, logo_path)
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
