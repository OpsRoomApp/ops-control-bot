"""Career rank card: 1200x630, cream paper with Lufthansa navy and yellow.

Matches the owner-approved mock (docs/evidence/round7/mock_card_dlh_fo.png):

  * cream paper background, navy #05164D text, yellow #F0B400 accent
  * Barlow (body, labels) and Barlow Condensed (airline, rank name)
  * top row: OPS ROOM . FLIGHT CAREER | CAREER LADDER, hairline divider
  * real airline logo (app catalog PNG, never drawn) on a light round plate
    beside the airline name, navy epaulette badge with flat yellow stripes
  * "<Airline> . rank unlocked", huge title-case rank name
  * "Progress to <Next Rank>" with the real percent and a flat progress bar
  * 7-rank ladder line with the current rank highlighted
  * footer: OPS ROOM | opsroom.live

All values are dynamic per member and rank. Missing logo = no plate (no fake
logo is ever drawn). Missing progress = empty bar and 0%.
"""

from __future__ import annotations

import math
import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from bot.services import career

CARD_WIDTH = 1200
CARD_HEIGHT = 630

# Mock-sampled palette.
CREAM = (244, 240, 231)          # paper background
NAVY = (5, 22, 77)               # #05164D
NAVY_INK = (11, 27, 58)          # body labels (near navy)
GOLD = (240, 180, 0)             # #F0B400 progress fill
STRIPE = (229, 185, 60)          # flat epaulette stripes on the badge
TRACK = (225, 218, 203)          # progress bar track
HAIRLINE = (207, 200, 184)       # divider under the header
MUTED = (90, 100, 119)           # secondary text (header right, ladder)
MUTED_SOFT = (115, 123, 140)     # footer
MUTED_NAVY = (76, 86, 107)       # ". rank unlocked" part
DOT = (214, 146, 90)             # dot in "OPS ROOM . FLIGHT CAREER"
PLATE = (255, 255, 255)          # light round plate behind the real logo
SHADOW = (223, 217, 204)         # soft badge shadow

# Backwards-compatible aliases for older callers/tests.
WHITE = (255, 255, 255)
BG = CREAM
TRACK_EDGE = TRACK
PLATE_EDGE = NAVY

LEFT = 64
RIGHT = CARD_WIDTH - 64
CONTENT_WIDTH = RIGHT - LEFT          # 1072
TRACK_Y = 504
TRACK_HEIGHT = 12
TRACK_WIDTH = CONTENT_WIDTH

# ---- geometry (measured from the mock) -------------------------------------
_HEADER_Y = 52
_DIVIDER_Y = 86
_LOGO_BOX = (64, 122, 109, 167)       # mock: 46 px circle
_LOGO_CX, _LOGO_CY, _LOGO_D = 86.5, 144.5, 46
_AIRLINE_X = 139
_AIRLINE_BASELINE = 160
_BADGE_X, _BADGE_Y, _BADGE_W, _BADGE_H = 1018, 118, 118, 146
_BADGE_RADIUS = 14
_STRIPE_H = 15
_STRIPE_INSET_X = 16
_UNLOCKED_BASELINE = 256
_RANK_BASELINE = 409
_RANK_MAX_SIZE = 168
_RANK_MIN_ONE_LINE = 104
_PROGRESS_LABEL_BASELINE = 491
_PERCENT_BASELINE = 490
_LADDER_BASELINE = 544
_FOOTER_BASELINE = 592

_REPO_ROOT = Path(__file__).resolve().parents[3]

# Font files shipped in assets/fonts (SIL Open Font License, see OFL-*.txt).
_FONT_FILES = {
    "regular": "Barlow-Regular.ttf",
    "medium": "Barlow-Medium.ttf",
    "semibold": "Barlow-SemiBold.ttf",
    "bold": "Barlow-Bold.ttf",
    "cond_semibold": "BarlowCondensed-SemiBold.ttf",
    "cond_bold": "BarlowCondensed-Bold.ttf",
    "cond_xbold": "BarlowCondensed-ExtraBold.ttf",
}


def _assets_dir() -> Path:
    value = str(os.environ.get("ASSETS_DIR") or "").strip()
    return Path(value) if value else _REPO_ROOT / "assets"


@lru_cache(maxsize=64)
def _font(size: int, weight: str = "medium") -> ImageFont.FreeTypeFont:
    """Barlow / Barlow Condensed at a pixel size (falls back to a system font)."""
    path = _assets_dir() / "fonts" / _FONT_FILES.get(weight, _FONT_FILES["medium"])
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        try:
            return ImageFont.truetype(str(_assets_dir() / "fonts" / "Barlow-Medium.ttf"), size)
        except OSError:
            return ImageFont.load_default()


def progress_pixels(progress: float | None, track_width: int = TRACK_WIDTH) -> int:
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


def _tracked_width(draw: ImageDraw.ImageDraw, text: str, font, tracking: float) -> float:
    if not text:
        return 0.0
    total = sum(draw.textlength(ch, font=font) for ch in text)
    return total + tracking * max(0, len(text) - 1)


def _draw_tracked(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font,
    fill,
    tracking: float = 0.0,
) -> float:
    """Draw letter-spaced text on a left/baseline anchor; returns the end x."""
    x, y = xy
    if not text:
        return x
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill, anchor="ls")
        x += draw.textlength(ch, font=font) + tracking
    return x - tracking if tracking else x


def _fit_rank_name(draw: ImageDraw.ImageDraw, text: str, max_width: int):
    """Biggest condensed size that keeps the rank name on one line, else two.

    One line: starts at 168 px (mock cap height ~120 px) and shrinks to fit the
    content width. Two lines only when even the minimum one-line size is too
    wide, so a long name is never clipped.
    """
    for size in range(_RANK_MAX_SIZE, _RANK_MIN_ONE_LINE - 1, -2):
        font = _font(size, "cond_xbold")
        if draw.textlength(text, font=font) <= max_width:
            return font, [text], size, "one"
    for size in range(_RANK_MIN_ONE_LINE - 4, 70, -2):
        font = _font(size, "cond_xbold")
        words = text.split()
        if len(words) > 2:
            lines = [" ".join(words[:1]), " ".join(words[1:])]
        elif len(words) == 2:
            lines = words
        else:
            lines = [text]
        if len(lines) <= 2 and all(draw.textlength(line, font=font) <= max_width for line in lines):
            return font, lines, size, "two"
    font = _font(70, "cond_xbold")
    return font, [text], 70, "one"


def _load_logo(logo_path: Path | str | None, box: int) -> Image.Image | None:
    """Load the real airline logo PNG scaled into a box. Never draws a logo."""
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


def _star_points(cx: float, cy: float, outer: float, inner: float) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for i in range(10):
        angle = -math.pi / 2 + i * math.pi / 5
        radius = outer if i % 2 == 0 else inner
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def _parse_progress(profile: dict[str, Any]) -> float | None:
    progress = profile.get("progress")
    if progress is None:
        return None
    try:
        value = float(progress)
    except (TypeError, ValueError):
        return None
    if value != value:
        return None
    return max(0.0, min(1.0, value))


def _draw_header(draw: ImageDraw.ImageDraw) -> None:
    y = _HEADER_Y + 12  # baseline: 13 px cap height for 18 px Barlow Bold
    font = _font(18, "bold")
    x = float(LEFT)
    x = _draw_tracked(draw, (x, y), "OPS ROOM", font, NAVY, tracking=1.0)
    x = _draw_tracked(draw, (x + 4, y), "\u00b7", font, DOT, tracking=0)
    x = _draw_tracked(draw, (x + 5, y), "FLIGHT CAREER", font, NAVY, tracking=1.0)
    right_font = _font(12, "semibold")
    right_text = "CAREER LADDER"
    right_w = _tracked_width(draw, right_text, right_font, 2.3)
    _draw_tracked(draw, (RIGHT - right_w, y - 1), right_text, right_font, MUTED, tracking=2.3)
    draw.line([(LEFT, _DIVIDER_Y), (RIGHT - 1, _DIVIDER_Y)], fill=HAIRLINE, width=1)


def _draw_logo(base: Image.Image, draw: ImageDraw.ImageDraw, logo_path) -> bool:
    """Real airline logo on a light round plate with a thin navy ring.

    Returns True when a real logo was placed; False leaves the row empty (no
    plate and no fake logo are drawn).
    """
    logo = _load_logo(logo_path, _LOGO_D - 13)
    if logo is None:
        return False
    x0, y0, x1, y1 = _LOGO_BOX
    draw.ellipse((x0, y0, x1, y1), fill=PLATE, outline=NAVY, width=2)
    left = int(round(_LOGO_CX - logo.width / 2))
    top = int(round(_LOGO_CY - logo.height / 2))
    base.alpha_composite(logo, (left, top))
    return True


def _draw_badge(draw: ImageDraw.ImageDraw, stripes: int, training_mark: bool) -> None:
    """Navy rounded square with flat yellow epaulette stripes (one per stripe)."""
    x0, y0, w, h = _BADGE_X, _BADGE_Y, _BADGE_W, _BADGE_H
    # Soft shadow under the badge (two offset copies keep it subtle and flat).
    for dx, dy, colour in ((3, 8, SHADOW), (1, 4, SHADOW)):
        draw.rounded_rectangle(
            (x0 + dx, y0 + dy, x0 + w - 1 + dx, y0 + h - 1 + dy),
            radius=_BADGE_RADIUS,
            fill=colour,
        )
    draw.rounded_rectangle((x0, y0, x0 + w - 1, y0 + h - 1), radius=_BADGE_RADIUS, fill=NAVY)

    n = max(1, min(4, int(stripes or 1)))
    gap = 31 if n <= 3 else 20
    total = n * _STRIPE_H + (n - 1) * gap
    top = y0 + (h - total) / 2.0
    bar_x0 = x0 + _STRIPE_INSET_X
    bar_x1 = x0 + w - 1 - _STRIPE_INSET_X
    for i in range(n):
        by = round(top + i * (_STRIPE_H + gap))
        draw.rectangle((bar_x0, by, bar_x1, by + _STRIPE_H - 1), fill=STRIPE)
    if training_mark:
        # Small star beside the badge marks the training/check captain ranks.
        draw.polygon(_star_points(x0 - 26, y0 + h // 2, 11, 4.6), fill=GOLD)


def _draw_ladder(draw: ImageDraw.ImageDraw, current_id: str) -> None:
    """All seven rank names spread across the width; current rank in bold navy."""
    names = [(r["id"], r["name"]) for r in career.RANK_LADDER]
    fonts = {rid: _font(14, "bold" if rid == current_id else "medium") for rid, _ in names}
    widths = [draw.textlength(name, font=fonts[rid]) for rid, name in names]
    gap = (CONTENT_WIDTH - sum(widths)) / max(1, len(names) - 1)
    gap = max(10.0, gap)
    x = float(LEFT)
    for (rid, name), width in zip(names, widths):
        colour = NAVY if rid == current_id else MUTED
        draw.text((x, _LADDER_BASELINE), name, font=fonts[rid], fill=colour, anchor="ls")
        x += width + gap


def render_rank_card_image(profile: dict[str, Any], logo_path: Path | str | None = None) -> Image.Image:
    """Build the card as a Pillow image (RGB, 1200x630)."""
    rank = career.normalise_rank(profile.get("rank_id"))
    if not rank:
        raise ValueError("Unknown career rank")
    info = career.rank_info(rank) or {}
    next_info = career.next_rank(rank)
    airline = str(profile.get("airline") or "").strip()
    progress = _parse_progress(profile)

    base = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), CREAM + (255,))
    draw = ImageDraw.Draw(base)

    # ---- header ------------------------------------------------------------
    _draw_header(draw)

    # ---- airline row: real logo on a light plate + airline name ------------
    if airline:
        has_logo = _draw_logo(base, draw, logo_path)
        draw = ImageDraw.Draw(base)
        airline_x = _AIRLINE_X if has_logo else LEFT
        _draw_tracked(draw, (airline_x, _AIRLINE_BASELINE + 1), airline, _font(45, "cond_bold"), NAVY, tracking=2.8)

    # ---- badge -------------------------------------------------------------
    _draw_badge(draw, int(info.get("stripes") or 1), bool(info.get("training_mark")))

    # ---- "<Airline> . rank unlocked" ---------------------------------------
    unlocked_font = _font(20, "semibold")
    x = float(LEFT)
    if airline:
        x = _draw_tracked(draw, (x, _UNLOCKED_BASELINE), airline, unlocked_font, NAVY, tracking=0.1)
        x = _draw_tracked(draw, (x + 5, _UNLOCKED_BASELINE), "\u00b7", unlocked_font, MUTED_NAVY, tracking=0)
        x += 6
        text = "rank unlocked"
    else:
        text = "Rank unlocked"
    _draw_tracked(draw, (x, _UNLOCKED_BASELINE), text, unlocked_font, MUTED_NAVY, tracking=0.1)

    # ---- huge rank name ----------------------------------------------------
    name = str(info.get("name") or rank)
    name_font, name_lines, name_size, mode = _fit_rank_name(draw, name, CONTENT_WIDTH)
    if mode == "one":
        draw.text((LEFT, _RANK_BASELINE), name_lines[0], font=name_font, fill=NAVY, anchor="ls")
    else:
        line_gap = int(name_size * 0.96)
        first_baseline = _RANK_BASELINE - line_gap
        for i, line in enumerate(name_lines):
            draw.text((LEFT, first_baseline + i * line_gap), line, font=name_font, fill=NAVY, anchor="ls")

    # ---- progress ----------------------------------------------------------
    if next_info is None:
        label = "Highest rank reached"
        pct_text = "100%"
        fill_px = TRACK_WIDTH
    else:
        label = f"Progress to {next_info['name']}"
        if progress is None:
            pct_text = "0%"
            fill_px = 0
        else:
            pct_text = f"{int(round(progress * 100))}%"
            fill_px = progress_pixels(progress)

    draw.text((LEFT, _PROGRESS_LABEL_BASELINE + 1), label, font=_font(18, "semibold"), fill=NAVY_INK, anchor="ls")
    draw.text((RIGHT, _PERCENT_BASELINE), pct_text, font=_font(38, "bold"), fill=NAVY, anchor="rs")

    # Flat bar, square ends.
    draw.rectangle((LEFT, TRACK_Y, RIGHT - 1, TRACK_Y + TRACK_HEIGHT - 1), fill=TRACK)
    if fill_px > 0:
        fill_px = min(TRACK_WIDTH, fill_px)
        draw.rectangle((LEFT, TRACK_Y, LEFT + fill_px - 1, TRACK_Y + TRACK_HEIGHT - 1), fill=GOLD)

    # ---- 7-rank ladder line + footer ---------------------------------------
    _draw_ladder(draw, rank)
    _draw_tracked(draw, (LEFT, _FOOTER_BASELINE), "OPS ROOM", _font(13, "medium"), MUTED_SOFT, tracking=0.0)
    draw.text((RIGHT, _FOOTER_BASELINE), "opsroom.live", font=_font(13, "medium"), fill=MUTED_SOFT, anchor="rs")

    return base.convert("RGB")


def render_rank_card(profile: dict[str, Any], logo_path: Path | str | None = None) -> bytes:
    """Return the card as PNG bytes."""
    image = render_rank_card_image(profile, logo_path)
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
