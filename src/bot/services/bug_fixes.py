"""OPS CONTROL - Bug fix closure on release.

When a release ships, every bug post in the #bugs forum that carries the
``Fixed`` tag gets one reply: "fixed in vX", pinging the reporter once.

The ``bug_fix_notices`` table has one row per bug (primary key ``bug_id``),
so a reporter is never pinged twice for the same bug, even across restarts
or several release sources. Failures are logged, never raised.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.services.bug_fixes")

FIXED_TAG_NAME = "Fixed"


def _bug_channel_id() -> int:
    return int(
        getattr(config, "bug_reports_channel_id", 0)
        or getattr(config, "bug_forum_channel_id", 0)
        or 0
    )


def _has_fixed_tag(thread: Any) -> bool:
    for tag in getattr(thread, "applied_tags", []) or []:
        if str(getattr(tag, "name", "")).strip().lower() == FIXED_TAG_NAME.lower():
            return True
    return False


async def _fixed_threads(channel: Any) -> list[Any]:
    """Active and archived public threads of the bug forum."""
    threads: list[Any] = []
    seen: set[int] = set()
    for thread in list(getattr(channel, "threads", []) or []):
        if int(getattr(thread, "id", 0)) not in seen:
            seen.add(int(thread.id))
            threads.append(thread)
    try:
        iterator = channel.archived_threads(limit=100, private=False)
        async for thread in iterator:
            tid = int(getattr(thread, "id", 0))
            if tid and tid not in seen:
                seen.add(tid)
                threads.append(thread)
    except Exception:
        logger.debug("Could not list archived bug threads", exc_info=True)
    return threads


async def notify_fixed_bugs(bot: Any, version: str) -> list[int]:
    """Reply once to each Fixed-tagged bug report for this release version.

    Returns the list of bug ids that were notified. Never raises.
    """
    clean_version = str(version or "").strip().lstrip("vV")
    if not clean_version:
        return []
    channel_id = _bug_channel_id()
    if not channel_id:
        return []
    guild = None
    try:
        guild = bot.get_guild(int(config.guild_id)) if config.guild_id else None
    except Exception:
        guild = None
    channel = None
    if guild is not None:
        channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = bot.get_channel(channel_id)
        except Exception:
            channel = None
    if not isinstance(channel, discord.ForumChannel):
        logger.warning("Bug fix closure: bug forum %s not found", channel_id)
        return []

    notified: list[int] = []
    try:
        db = await get_db()
        threads = await _fixed_threads(channel)
        for thread in threads:
            try:
                if not _has_fixed_tag(thread):
                    continue
                tid = int(getattr(thread, "id", 0))
                cursor = await db.execute(
                    "SELECT id, reporter_id, status FROM bugs WHERE thread_id = ? OR channel_id = ? ORDER BY id LIMIT 1",
                    (tid, tid),
                )
                row = await cursor.fetchone()
                if row is None:
                    continue
                bug_id = int(row["id"])
                check = await db.execute(
                    "SELECT 1 FROM bug_fix_notices WHERE bug_id = ?", (bug_id,)
                )
                if await check.fetchone() is not None:
                    continue

                # Claim first so a crash or a second release source cannot ping twice.
                await db.execute(
                    "INSERT OR IGNORE INTO bug_fix_notices (bug_id, thread_id, version, notified_at) VALUES (?, ?, ?, ?)",
                    (bug_id, tid, clean_version, utc_now_iso()),
                )
                await db.commit()

                if getattr(thread, "archived", False):
                    try:
                        await thread.edit(archived=False, reason="Bug fixed notice")
                    except Exception:
                        logger.debug("Could not unarchive bug thread %s", tid, exc_info=True)

                reporter_id = int(row["reporter_id"] or 0)
                content = f"Fixed in v{clean_version}."
                allowed = discord.AllowedMentions(everyone=False, roles=False, replied_user=False)
                if reporter_id:
                    content = f"<@{reporter_id}> {content}"
                    allowed = discord.AllowedMentions(
                        users=[discord.Object(id=reporter_id)],
                        roles=False,
                        everyone=False,
                        replied_user=False,
                    )
                try:
                    await thread.send(content=content, allowed_mentions=allowed)
                except Exception:
                    await db.execute("DELETE FROM bug_fix_notices WHERE bug_id = ?", (bug_id,))
                    await db.commit()
                    raise

                await db.execute(
                    "UPDATE bugs SET status = 'fixed', updated_at = ? WHERE id = ?",
                    (utc_now_iso(), bug_id),
                )
                await db.commit()
                notified.append(bug_id)
                logger.info("Bug #%s notified as fixed in v%s (thread %s)", bug_id, clean_version, tid)
            except Exception:
                logger.exception("Bug fix closure failed for thread %s", getattr(thread, "id", "?"))
    except Exception:
        logger.exception("Bug fix closure failed for v%s", clean_version)
    return notified
