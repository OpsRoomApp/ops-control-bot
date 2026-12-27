"""OPS CONTROL - Community flight milestones (one post per round number).

The count comes from the bot's own ``flight_logs`` table (one row per flight
the desktop app logged with a landing). The thresholds are round numbers
(1000, 5000, 10000 by default). Each threshold is posted at most once in the
general channel; the ``community_milestones`` table records it.

Honest data rule: if the logged flight count is below the first threshold,
nothing is posted. The count is never inflated or faked.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import discord

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.services.milestones")


def thresholds() -> list[int]:
    """Round flight-count thresholds from config, sorted ascending."""
    out: list[int] = []
    for chunk in str(getattr(config, "milestone_thresholds", "") or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            value = int(chunk)
        except ValueError:
            continue
        if value > 0:
            out.append(value)
    return sorted(set(out)) or [1000, 5000, 10000]


async def count_logged_flights() -> int:
    """Number of flights in the bot's own flight_logs table."""
    db = await get_db()
    cursor = await db.execute("SELECT COUNT(*) AS n FROM flight_logs")
    row = await cursor.fetchone()
    return int(row["n"] or 0) if row else 0


def milestone_text(threshold: int) -> str:
    return (
        f"OPS ROOM community milestone: {threshold:,} flights logged. "
        "Thank you to every pilot flying with OPS ROOM."
    )


async def check_community_milestones(bot: Any) -> dict[str, Any]:
    """Post the highest newly reached milestone once. Never raises."""
    result: dict[str, Any] = {"count": 0, "post": None, "already": [], "below": []}
    try:
        count = await count_logged_flights()
        result["count"] = count
        tiers = thresholds()

        db = await get_db()
        cursor = await db.execute("SELECT threshold FROM community_milestones")
        posted = {int(r["threshold"]) for r in await cursor.fetchall()}

        crossed = [t for t in tiers if count >= t and t not in posted]
        pending_below = [t for t in tiers if count < t]
        result["below"] = pending_below
        if not crossed:
            result["already"] = sorted(t for t in tiers if t in posted)
            return result

        channel_id = int(config.milestone_channel_id or 0)
        channel = bot.get_channel(channel_id) if channel_id else None
        if channel is None:
            try:
                guild = bot.get_guild(int(config.guild_id)) if config.guild_id else None
            except Exception:
                guild = None
            if guild is not None and channel_id:
                channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            logger.warning("Milestone channel %s not found; no milestone post", channel_id)
            return result

        highest = max(crossed)
        now = utc_now_iso()
        try:
            msg = await channel.send(
                content=milestone_text(highest),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            logger.exception("Could not post community milestone %s", highest)
            return result

        for tier in crossed:
            await db.execute(
                "INSERT OR IGNORE INTO community_milestones (threshold, posted_at, message_id, flight_count) "
                "VALUES (?, ?, ?, ?)",
                (tier, now, int(getattr(msg, "id", 0) or 0) if tier == highest else None, count),
            )
        await db.commit()
        result["post"] = {"threshold": highest, "message_id": int(getattr(msg, "id", 0) or 0), "count": count}
        logger.info("Community milestone posted: %s flights in #%s", highest, getattr(channel, "name", channel.id))
    except Exception:
        logger.exception("Community milestone check failed")
    return result


def next_threshold_info(count: int, tiers: list[int] | None = None) -> dict[str, Any]:
    """Small helper for tests/reporting: how far the count is from the next tier."""
    tiers = tiers or thresholds()
    upcoming = [t for t in tiers if count < t]
    return {
        "count": count,
        "next": upcoming[0] if upcoming else None,
        "remaining": (upcoming[0] - count) if upcoming else 0,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
