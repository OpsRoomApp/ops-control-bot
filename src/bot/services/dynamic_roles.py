"""OPS CONTROL - Dynamic role service.

Roles the bot adds or removes by itself:

* Now Flying (NOW_FLYING_ROLE_ID) - added right after a takeoff post, removed
  right after the matching landing post.
* Butter (BUTTER_ROLE_ID) - achievement for a soft landing. Earned when the
  landing rate the desktop app reports is a real landing (negative fpm) and
  closer to zero than config.butter_max_fpm (default 100 fpm). Kept after it
  is earned; a moderator can remove it by hand.
* Streamer (STREAMER_ROLE_ID) - auto-added while a member's Discord presence
  shows they are streaming, removed again when the stream stops. Only roles
  the bot added itself are removed, so a Streamer role picked by hand in
  #choose-roles is left alone.

Every function is safe to call when a role id is not configured: it does
nothing and returns False / None. Failures are logged, never raised.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.services.dynamic_roles")

NOW_FLYING_REASON = "Now Flying: takeoff / landing"
BUTTER_REASON = "Butter: soft landing"


def butter_earned(rate: Any, max_fpm: int | None = None) -> bool:
    """Return True when the reported landing rate earns the Butter role.

    Real landings are negative fpm (see the leaderboard query). A landed
    aircraft touches down with a negative vertical speed, e.g. -85 fpm.
    "Under 100 fpm" means closer to zero than max_fpm: -100 < rate < 0.
    Missing, zero or positive values are junk and never earn the role.
    """
    try:
        value = float(rate)
    except (TypeError, ValueError):
        return False
    if value != value:  # NaN
        return False
    limit = float(config.butter_max_fpm if max_fpm is None else max_fpm)
    if limit <= 0:
        return False
    return -limit < value < 0


def is_streaming(activities: list[Any] | None) -> bool:
    """Return True if any activity in the list is a Discord stream."""
    for activity in activities or []:
        if isinstance(activity, discord.Streaming):
            return True
        if getattr(activity, "type", None) == discord.ActivityType.streaming:
            return True
    return False


def _main_guild(bot: Any) -> Any:
    guild = None
    try:
        guild = bot.get_guild(int(config.guild_id))
    except Exception:
        guild = None
    if guild is None:
        guilds = list(getattr(bot, "guilds", []) or [])
        guild = guilds[0] if guilds else None
    return guild


async def _resolve_member(bot: Any, discord_id: Any) -> tuple[Any, Any]:
    try:
        uid = int(discord_id)
    except (TypeError, ValueError):
        return None, None
    if uid <= 0:
        return None, None
    guild = _main_guild(bot)
    if guild is None:
        return None, None
    member = guild.get_member(uid)
    if member is None:
        try:
            member = await guild.fetch_member(uid)
        except Exception:
            member = None
    return guild, member


def _has_role(member: Any, role_id: int) -> bool:
    return any(int(getattr(r, "id", 0)) == int(role_id) for r in (getattr(member, "roles", []) or []))


async def grant_role(
    bot: Any,
    discord_id: Any,
    role_id: int,
    *,
    reason: str,
    track_auto: bool = False,
) -> bool:
    """Add a role to a member once. Returns True if the role was added."""
    if not role_id:
        return False
    guild, member = await _resolve_member(bot, discord_id)
    if guild is None or member is None:
        return False
    role = guild.get_role(int(role_id))
    if role is None:
        logger.warning("Role %s not found in guild", role_id)
        return False
    if _has_role(member, role.id):
        return False
    try:
        await member.add_roles(role, reason=reason)
    except Exception:
        logger.exception("Failed to add role %s (%s) to %s", role.id, role.name, getattr(member, "id", "?"))
        return False
    if track_auto:
        try:
            db = await get_db()
            await db.execute(
                "INSERT OR IGNORE INTO auto_roles (discord_id, role_id, added_at) VALUES (?, ?, ?)",
                (int(member.id), int(role.id), utc_now_iso()),
            )
            await db.commit()
        except Exception:
            logger.exception("Failed to record auto role %s for %s", role.id, getattr(member, "id", "?"))
    return True


async def revoke_role(
    bot: Any,
    discord_id: Any,
    role_id: int,
    *,
    reason: str,
    auto_only: bool = False,
) -> bool:
    """Remove a role from a member. Returns True if the role was removed."""
    if not role_id:
        return False
    guild, member = await _resolve_member(bot, discord_id)
    if guild is None or member is None:
        return False
    role = guild.get_role(int(role_id))
    if role is None or not _has_role(member, role.id):
        if auto_only:
            await _forget_auto_role(int(member.id), int(role_id))
        return False
    if auto_only and not await _is_auto_role(int(member.id), int(role_id)):
        return False
    try:
        await member.remove_roles(role, reason=reason)
    except Exception:
        logger.exception("Failed to remove role %s (%s) from %s", role.id, role.name, getattr(member, "id", "?"))
        return False
    if auto_only:
        await _forget_auto_role(int(member.id), int(role_id))
    return True


async def _is_auto_role(discord_id: int, role_id: int) -> bool:
    db = await get_db()
    cursor = await db.execute(
        "SELECT 1 FROM auto_roles WHERE discord_id = ? AND role_id = ?",
        (discord_id, role_id),
    )
    return await cursor.fetchone() is not None


async def _forget_auto_role(discord_id: int, role_id: int) -> None:
    db = await get_db()
    await db.execute(
        "DELETE FROM auto_roles WHERE discord_id = ? AND role_id = ?",
        (discord_id, role_id),
    )
    await db.commit()


async def apply_now_flying(bot: Any, discord_id: Any, flying: bool) -> bool:
    """Add (after takeoff) or remove (after landing) the Now Flying role."""
    if flying:
        return await grant_role(bot, discord_id, config.now_flying_role_id, reason=NOW_FLYING_REASON)
    return await revoke_role(bot, discord_id, config.now_flying_role_id, reason=NOW_FLYING_REASON)


async def apply_butter_if_earned(bot: Any, payload: dict[str, Any]) -> bool:
    """Grant the Butter role when a landing event reports a soft landing."""
    rate = payload.get("landing_rate_fpm")
    if not butter_earned(rate):
        return False
    discord_id = payload.get("discord_id")
    reason = f"{BUTTER_REASON} ({float(rate):.0f} fpm)"
    return await grant_role(bot, discord_id, config.butter_role_id, reason=reason)


async def set_streamer_role(member: Any, streaming: bool) -> str | None:
    """Add or remove the Streamer role based on presence.

    Returns "added", "removed" or None. A Streamer role that was not added by
    the bot is never removed.
    """
    role_id = config.streamer_role_id
    if not role_id or member is None:
        return None
    guild = getattr(member, "guild", None)
    role = guild.get_role(int(role_id)) if guild is not None else None
    if role is None:
        return None
    has_role = _has_role(member, role.id)
    if streaming:
        if has_role:
            return None
        try:
            await member.add_roles(role, reason="Streamer: Discord presence shows streaming")
        except Exception:
            logger.exception("Failed to add Streamer role to %s", getattr(member, "id", "?"))
            return None
        try:
            db = await get_db()
            await db.execute(
                "INSERT OR IGNORE INTO auto_roles (discord_id, role_id, added_at) VALUES (?, ?, ?)",
                (int(member.id), int(role.id), utc_now_iso()),
            )
            await db.commit()
        except Exception:
            logger.exception("Failed to record Streamer auto role for %s", getattr(member, "id", "?"))
        return "added"
    if not has_role:
        await _forget_auto_role(int(member.id), int(role.id))
        return None
    if not await _is_auto_role(int(member.id), int(role.id)):
        return None
    try:
        await member.remove_roles(role, reason="Streamer: stream ended")
    except Exception:
        logger.exception("Failed to remove Streamer role from %s", getattr(member, "id", "?"))
        return None
    await _forget_auto_role(int(member.id), int(role.id))
    return "removed"
