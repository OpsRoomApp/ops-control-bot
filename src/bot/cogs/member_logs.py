"""OPS CONTROL - Member Join / Leave Logs Cog

Posts one quiet embed per member join and leave in the staff log channel
(LOG_CHANNEL_ID) through the existing discord_log.send_log service. No pings.

Join times are stored in the SQLite ``member_joins`` table on join and
backfilled from the guild member list on startup. A leave reads the join
time from that table, so it survives a bot restart.

Kick, ban and prune are marked only when the Discord audit log has a
matching entry around the event. When the audit log cannot be checked the
leave is marked unknown, never "left on their own".
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from bot.config import config
from bot.database import get_db
from bot.services.discord_log import (
    log_member_join,
    log_member_leave,
    format_utc,
)

logger = logging.getLogger("ops_control.cogs.member_logs")

PLAIN_LEAVE = "Left on their own"
AUDIT_UNAVAILABLE = "Unknown (audit log could not be checked)"
AUDIT_WINDOW = timedelta(seconds=20)
AUDIT_RETRY_SECONDS = 1.0

_UPSERT_JOIN = (
    "INSERT INTO member_joins (guild_id, user_id, display_name, joined_at, left_at) "
    "VALUES (?, ?, ?, ?, NULL) "
    "ON CONFLICT(guild_id, user_id) DO UPDATE SET "
    "display_name=excluded.display_name, joined_at=excluded.joined_at, left_at=NULL"
)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _parse_iso(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _member_name(member: discord.Member) -> str:
    return str(getattr(member, "display_name", None) or getattr(member, "name", "?"))


def _moderator_line(verb: str, entry: object) -> str:
    actor = getattr(entry, "user", None)
    who = None
    if actor is not None:
        who = getattr(actor, "display_name", None) or getattr(actor, "name", None)
    who = who or "unknown staff"
    reason = getattr(entry, "reason", None)
    return f"{verb} by {who}: {reason}" if reason else f"{verb} by {who}"


def _prune_days(entry: object) -> int | None:
    extra = getattr(entry, "extra", None)
    raw = getattr(extra, "delete_member_days", None) if extra is not None else None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


class MemberLogsCog(commands.Cog):
    """Join and leave logging for the OPS ROOM server only."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._backfill_done = False

    # ------------------------------------------------------------------
    # Startup backfill (joins already in the server)
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._backfill_done:
            return
        self._backfill_done = True
        try:
            await self.backfill_members()
        except Exception:
            logger.exception("Member join backfill failed")

    async def backfill_members(self) -> int:
        """Store the Discord join time of every current human member."""
        guild = self.bot.get_guild(config.guild_id)
        if guild is None:
            return 0
        members = list(getattr(guild, "members", []) or [])
        if not members:
            try:
                await guild.chunk()
            except Exception:
                logger.warning("Could not fetch the member list for backfill", exc_info=True)
            members = list(getattr(guild, "members", []) or [])
        rows: list[tuple[int, int, str, str]] = []
        for member in members:
            if getattr(member, "bot", False):
                continue
            joined = getattr(member, "joined_at", None)
            if joined is None:
                continue
            rows.append((guild.id, member.id, _member_name(member), _iso(joined)))
        if not rows:
            return 0
        db = await get_db()
        await db.executemany(_UPSERT_JOIN, rows)
        await db.commit()
        logger.info("Member join backfill: %s member(s) stored", len(rows))
        return len(rows)

    # ------------------------------------------------------------------
    # Join / leave listeners
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.guild.id != config.guild_id or getattr(member, "bot", False):
            return
        try:
            joined_at = getattr(member, "joined_at", None) or discord.utils.utcnow()
            await self.handle_join(member, joined_at)
        except Exception:
            logger.exception("Member join log failed for %s", member.name)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.guild.id != config.guild_id or getattr(member, "bot", False):
            return
        try:
            await self.handle_leave(member, discord.utils.utcnow())
        except Exception:
            logger.exception("Member leave log failed for %s", getattr(member, "name", "?"))

    async def handle_join(self, member: discord.Member, joined_at: datetime) -> None:
        db = await get_db()
        await db.execute(
            _UPSERT_JOIN,
            (member.guild.id, member.id, _member_name(member), _iso(joined_at)),
        )
        await db.commit()
        await log_member_join(self.bot, member, joined_at)

    async def handle_leave(self, member: discord.Member, left_at: datetime) -> None:
        db = await get_db()
        cursor = await db.execute(
            "SELECT joined_at FROM member_joins WHERE guild_id=? AND user_id=?",
            (member.guild.id, member.id),
        )
        row = await cursor.fetchone()
        joined_at = _parse_iso(row["joined_at"]) if row is not None else None
        if joined_at is None:
            # No stored join: use the guild join time Discord sends with the
            # member, or report unknown. Never guess.
            joined_at = getattr(member, "joined_at", None)
        await db.execute(
            "UPDATE member_joins SET left_at=? WHERE guild_id=? AND user_id=?",
            (_iso(left_at), member.guild.id, member.id),
        )
        await db.commit()

        leave_type = await self.classify_leave(member, left_at, joined_at)
        logger.info(
            "Member left: %s (ID: %s) | %s | joined %s",
            _member_name(member),
            member.id,
            leave_type,
            format_utc(joined_at),
        )
        await log_member_leave(
            self.bot,
            member,
            left_at=left_at,
            joined_at=joined_at,
            leave_type=leave_type,
        )

    # ------------------------------------------------------------------
    # Audit log check: kick / ban / prune
    # ------------------------------------------------------------------

    async def classify_leave(
        self, member: discord.Member, left_at: datetime, joined_at: datetime | None
    ) -> str:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                matched = await self._match_audit_entry(member, left_at, joined_at)
            except Exception as exc:
                last_error = exc
                matched = None
            else:
                last_error = None
                if matched is not None:
                    return matched
            if attempt == 0 and last_error is None:
                # The audit entry can land a moment after the leave event.
                await asyncio.sleep(AUDIT_RETRY_SECONDS)
            elif last_error is not None:
                break
        if last_error is not None:
            logger.warning("Audit log check failed for %s: %s", member.id, last_error)
            return AUDIT_UNAVAILABLE
        return PLAIN_LEAVE

    async def _match_audit_entry(
        self, member: discord.Member, left_at: datetime, joined_at: datetime | None
    ) -> str | None:
        guild = member.guild
        since = left_at - AUDIT_WINDOW
        async for entry in guild.audit_logs(limit=25, after=since):
            created = getattr(entry, "created_at", None)
            if created is not None and created < since:
                continue
            action = getattr(entry, "action", None)
            target_id = getattr(entry, "target_id", None)
            if action == discord.AuditLogAction.kick and target_id == member.id:
                return _moderator_line("Kicked", entry)
            if action == discord.AuditLogAction.ban and target_id == member.id:
                return _moderator_line("Banned", entry)
            if action == discord.AuditLogAction.member_prune:
                days = _prune_days(entry)
                if _prune_matches(entry, joined_at, days):
                    if days:
                        return f"Removed by member prune ({days} day{'s' if days != 1 else ''} inactive)"
                    return "Removed by member prune"
        return None


def _prune_matches(entry: object, joined_at: datetime | None, days: int | None) -> bool:
    """A prune entry has no target. Only match when the join is old enough."""
    if joined_at is None:
        return False
    created = getattr(entry, "created_at", None)
    if created is None:
        return False
    if joined_at.tzinfo is None:
        joined_at = joined_at.replace(tzinfo=timezone.utc)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return joined_at <= created - timedelta(days=int(days or 0))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MemberLogsCog(bot))
    logger.info("Member logs cog loaded.")
