"""OPS ROOM career ladder: rank ladder, highest-rank selection, post text, logos.

Rank ids and stripe counts match the OPS ROOM app career ladder
(CareerService.Ranks, round 0.84.0):

    cadet -> second_officer -> first_officer -> senior_first_officer
          -> captain -> training_captain -> check_captain

A member can hold several career profiles (one per airline). The public
rank is the HIGHEST rank across all profiles. A new Cadet profile never
lowers it. The airline shown is the airline where that rank was earned.
"""

from __future__ import annotations

import csv
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from bot.config import config

RANK_LADDER: tuple[dict[str, Any], ...] = (
    {"id": "cadet", "name": "Cadet", "stripes": 1, "training_mark": False},
    {"id": "second_officer", "name": "Second Officer", "stripes": 2, "training_mark": False},
    {"id": "first_officer", "name": "First Officer", "stripes": 3, "training_mark": False},
    {"id": "senior_first_officer", "name": "Senior First Officer", "stripes": 3, "training_mark": False},
    {"id": "captain", "name": "Captain", "stripes": 4, "training_mark": False},
    {"id": "training_captain", "name": "Training Captain", "stripes": 4, "training_mark": True},
    {"id": "check_captain", "name": "Check Captain", "stripes": 4, "training_mark": True},
)
RANK_IDS: tuple[str, ...] = tuple(rank["id"] for rank in RANK_LADDER)
_RANK_INDEX: dict[str, int] = {rank["id"]: i for i, rank in enumerate(RANK_LADDER)}

# Older app / older admin-api spellings mapped onto the ladder.
RANK_ALIASES: dict[str, str] = {
    "cadet_first_officer": "cadet",
    "senior_captain": "captain",
    "fleet_captain": "check_captain",
    "sfo": "senior_first_officer",
    "so": "second_officer",
    "fo": "first_officer",
}

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _assets_dir() -> Path:
    value = str(os.environ.get("ASSETS_DIR") or "").strip()
    return Path(value) if value else _REPO_ROOT / "assets"


def normalise_rank(value: Any) -> str:
    """Return a ladder rank id, or "" when the value is not a known rank."""
    raw = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    if not raw:
        return ""
    raw = RANK_ALIASES.get(raw, raw)
    return raw if raw in _RANK_INDEX else ""


def rank_index(value: Any) -> int:
    """Ladder position (0 = Cadet, 6 = Check Captain); -1 when unknown."""
    rank = normalise_rank(value)
    return _RANK_INDEX.get(rank, -1)


def rank_info(value: Any) -> dict[str, Any] | None:
    rank = normalise_rank(value)
    if not rank:
        return None
    return dict(RANK_LADDER[_RANK_INDEX[rank]])


def rank_name(value: Any) -> str:
    info = rank_info(value)
    return str(info["name"]) if info else ""


def previous_rank(value: Any) -> dict[str, Any] | None:
    index = rank_index(value)
    if index <= 0:
        return None
    return dict(RANK_LADDER[index - 1])


def next_rank(value: Any) -> dict[str, Any] | None:
    index = rank_index(value)
    if index < 0 or index >= len(RANK_LADDER) - 1:
        return None
    return dict(RANK_LADDER[index + 1])


# --------------------------------------------------------------------------- airline names


@lru_cache(maxsize=1)
def _airline_names() -> dict[str, str]:
    """ICAO code -> airline name from the bot's bundled airlines.csv."""
    names: dict[str, str] = {}
    path = _REPO_ROOT / "src" / "db" / "airlines.csv"
    try:
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                code = str(row.get("ICAO") or "").strip().upper()
                name = str(row.get("Name") or "").strip()
                if code and name and len(code) <= 4:
                    names.setdefault(code, name)
    except OSError:
        pass
    return names


def airline_name_for_code(code: Any) -> str:
    raw = str(code or "").strip().upper()
    if not raw:
        return ""
    return _airline_names().get(raw, "")


def _clean_airline_code(value: Any) -> str:
    raw = str(value or "").strip().upper()
    if not raw or len(raw) > 4:
        return ""
    return raw if raw.isalnum() else ""


def _clean_progress(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return max(0.0, min(1.0, number))


def normalise_profile(raw: Any) -> dict[str, Any] | None:
    """Turn one career profile payload into a small dict, or None if not usable.

    Accepted rank keys: rank_id, rank, to_rank, new_rank_id, contract_rank.
    Progress: ``progress`` (0..1) or ``percent`` (0..100). Never invented:
    missing or invalid progress stays None.
    """
    if not isinstance(raw, dict):
        return None
    rank = normalise_rank(
        raw.get("rank_id") or raw.get("rank") or raw.get("to_rank")
        or raw.get("new_rank_id") or raw.get("contract_rank")
    )
    if not rank:
        return None
    code = _clean_airline_code(raw.get("airline_code") or raw.get("airline_icao"))
    airline = str(raw.get("airline") or raw.get("airline_name") or "").strip()
    if not airline and code:
        airline = airline_name_for_code(code)
    progress = _clean_progress(raw.get("progress"))
    if progress is None and raw.get("percent") is not None:
        percent = _clean_progress(raw.get("percent"))
        if percent is not None:
            try:
                number = float(raw.get("percent"))
            except (TypeError, ValueError):
                number = None
            if number is not None and number == number:
                progress = max(0.0, min(1.0, number / 100.0))
    return {
        "profile_id": str(raw.get("profile_id") or "").strip(),
        "rank_id": rank,
        "airline": airline,
        "airline_code": code,
        "progress": progress,
    }


def select_highest_profile(profiles: Iterable[Any]) -> dict[str, Any] | None:
    """Return the profile with the highest rank on the ladder.

    Ties on rank go to the profile with the higher real progress value, then
    the first one listed. A Cadet profile never wins over a higher rank.
    """
    best: dict[str, Any] | None = None
    best_key: tuple[int, float] | None = None
    for raw in profiles or []:
        profile = normalise_profile(raw)
        if profile is None:
            continue
        key = (_RANK_INDEX[profile["rank_id"]], profile["progress"] if profile["progress"] is not None else -1.0)
        if best_key is None or key > best_key:
            best, best_key = profile, key
    return best


# --------------------------------------------------------------------------- post text


def build_rank_message(mention: str, profile: dict[str, Any]) -> str:
    """Two-line rank-up post. Only the member is mentioned.

    Example:
        <@id> just made First Officer at Lufthansa.
        Second Officer is behind you. Senior First Officer is next, so keep logging your flights in OPS ROOM.
    """
    rank = normalise_rank(profile.get("rank_id"))
    if not rank:
        raise ValueError("Unknown career rank")
    name = rank_name(rank)
    airline = str(profile.get("airline") or "").strip()
    first = f"{mention} just made {name}" + (f" at {airline}." if airline else ".")
    prev_rank = previous_rank(rank)
    next_rank_info = next_rank(rank)
    if next_rank_info is not None:
        second = ""
        if prev_rank is not None:
            second += f"{prev_rank['name']} is behind you. "
        second += f"{next_rank_info['name']} is next, so keep logging your flights in OPS ROOM."
    else:
        second = f"{prev_rank['name']} is behind you. " if prev_rank is not None else ""
        second += "You have reached the top rank, so keep logging your flights in OPS ROOM."
    return f"{first}\n{second}"


# --------------------------------------------------------------------------- airline logos


def logo_dir() -> Path:
    """Folder with the app's airline logo catalog (ICAO code.png)."""
    configured = str(getattr(config, "airline_logo_dir", "") or "").strip()
    if configured:
        return Path(configured)
    return _assets_dir() / "airline-logos"


def find_airline_logo(airline_code: Any, directory: Path | str | None = None) -> Path | None:
    """Return the real logo file for an ICAO code, or None. Never draws a logo."""
    code = _clean_airline_code(airline_code)
    if not code:
        return None
    base = Path(directory) if directory else logo_dir()
    for suffix in (".png", ".webp", ".jpg", ".jpeg"):
        candidate = base / f"{code}{suffix}"
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            return None
    return None
