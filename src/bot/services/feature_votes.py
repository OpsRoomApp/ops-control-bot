"""OPS CONTROL - Feature request voting, Planned list and status flow.

Every new post in the feedback forum gets one bot reaction (👍) on its starter
message. Votes are counted in ``feature_requests`` / ``feature_votes``. When
a request reaches ``config.feature_planned_votes`` (default 10) votes it is
added once to the short Planned list the bot keeps edited in the
``planned-features`` text channel, and the Planned tag is applied.

Staff move a request to Shipped or Rejected with ``/feature status``. On
Shipped the bot replies once in the original post, pings the voters once, and
marks it Shipped. The ``shipped_pinged`` flag on the row makes the ping
impossible to repeat.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.services.feature_votes")

VOTE_EMOJI = "👍"
PLANNED_TAG = "Planned"
SHIPPED_TAG = "Shipped"
REJECTED_TAG = "Rejected"
STATUS_TAGS = {PLANNED_TAG.lower(), SHIPPED_TAG.lower(), REJECTED_TAG.lower(), "not planned", "implemented"}
STATUS_LABELS = {"shipped": "Shipped", "rejected": "Rejected"}


def _feedback_forum_id() -> int:
    return int(config.feedback_forum_channel_id or 0)


def _threshold() -> int:
    try:
        value = int(config.feature_planned_votes)
    except (TypeError, ValueError):
        value = 10
    return value if value > 0 else 10


def _thread_parent_id(thread: Any) -> int:
    parent = getattr(thread, "parent_id", None)
    if parent is None:
        parent = getattr(getattr(thread, "parent", None), "id", 0)
    try:
        return int(parent or 0)
    except (TypeError, ValueError):
        return 0


def is_feedback_thread(channel: Any) -> bool:
    if not isinstance(channel, discord.Thread):
        return False
    return _thread_parent_id(channel) == _feedback_forum_id()


async def _starter_message(thread: Any) -> Any | None:
    msg = getattr(thread, "starter_message", None)
    if msg is not None:
        return msg
    fetch = getattr(thread, "fetch_message", None)
    if fetch is None:
        return None
    try:
        return await fetch(int(thread.id))
    except Exception:
        return None


async def ensure_feature_row(thread: Any, *, title: str | None = None, author_id: int | None = None) -> None:
    """Create the feature_requests row if it is missing (idempotent)."""
    db = await get_db()
    await db.execute(
        """
        INSERT OR IGNORE INTO feature_requests
            (thread_id, message_id, title, author_id, status, votes, created_at)
        VALUES (?, ?, ?, ?, 'open', 0, ?)
        """,
        (
            int(thread.id),
            int(thread.id),
            (title or getattr(thread, "name", "") or "Feature request")[:200],
            author_id if author_id is not None else getattr(thread, "owner_id", None),
            utc_now_iso(),
        ),
    )
    await db.commit()


async def register_feature_request(
    thread: Any,
    *,
    title: str | None = None,
    author_id: int | None = None,
) -> bool:
    """Add the vote reaction to a new feedback forum post (idempotent)."""
    try:
        if not is_feedback_thread(thread):
            return False
        await ensure_feature_row(thread, title=title, author_id=author_id)
        msg = await _starter_message(thread)
        if msg is None:
            return False
        # Only add our reaction once (check existing reactions if available).
        already = False
        for reaction in getattr(msg, "reactions", []) or []:
            if str(getattr(reaction, "emoji", "")) == VOTE_EMOJI:
                try:
                    users = [u async for u in reaction.users()]
                    bot_user = getattr(getattr(thread, "_state", None), "user", None)
                    bot_id = getattr(bot_user, "id", None)
                    if bot_id is not None and any(int(getattr(u, "id", 0)) == int(bot_id) for u in users):
                        already = True
                        break
                except Exception:
                    already = True
                    break
        if not already:
            add_reaction = getattr(msg, "add_reaction", None)
            if add_reaction is not None:
                try:
                    await add_reaction(VOTE_EMOJI)
                except discord.HTTPException:
                    # Already added by a parallel on_thread_create call.
                    pass
        return True
    except Exception:
        logger.exception("Failed to register feature request %s", getattr(thread, "id", "?"))
        return False


async def _apply_tag(thread: Any, tag_name: str) -> bool:
    """Apply one status tag on the thread, removing the other status tags."""
    parent = getattr(thread, "parent", None)
    if parent is None:
        get_channel = getattr(thread, "guild", None)
        get_channel = getattr(get_channel, "get_channel", None)
        if callable(get_channel):
            parent = get_channel(_feedback_forum_id())
    available = list(getattr(parent, "available_tags", []) or [])
    target = None
    keep = []
    for tag in available:
        name = str(getattr(tag, "name", ""))
        if name.strip().lower() == tag_name.strip().lower():
            target = tag
        elif name.strip().lower() not in STATUS_TAGS:
            keep.append(tag)
    if target is None:
        return False
    desired = keep + [target]
    edit = getattr(thread, "edit", None)
    if edit is None:
        return False
    try:
        await edit(applied_tags=desired, reason=f"Feature status: {tag_name}")
        return True
    except Exception:
        logger.exception("Could not apply tag %s to thread %s", tag_name, getattr(thread, "id", "?"))
        return False


async def _planned_channel(bot: Any) -> Any | None:
    channel = None
    channel_id = int(config.planned_features_channel_id or 0)
    if channel_id:
        channel = bot.get_channel(channel_id)
    if channel is None:
        guild = None
        try:
            guild = bot.get_guild(int(config.guild_id)) if config.guild_id else None
        except Exception:
            guild = None
        if guild is not None:
            for ch in getattr(guild, "text_channels", []) or []:
                if str(getattr(ch, "name", "")).strip().lower() == str(config.planned_features_channel_name).strip().lower():
                    channel = ch
                    break
    if not isinstance(channel, discord.TextChannel):
        return None
    return channel


async def _get_setting(db: Any, key: str) -> str | None:
    cursor = await db.execute("SELECT value FROM feature_settings WHERE key = ?", (key,))
    row = await cursor.fetchone()
    return str(row["value"]) if row and row["value"] is not None else None


async def _set_setting(db: Any, key: str, value: str) -> None:
    await db.execute(
        "INSERT INTO feature_settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    await db.commit()


async def planned_list_text(db: Any) -> str:
    cursor = await db.execute(
        "SELECT thread_id, title, votes FROM feature_requests "
        "WHERE status = 'planned' ORDER BY planned_at ASC, thread_id ASC"
    )
    rows = await cursor.fetchall()
    lines = ["**Planned features** — requests with 10 or more votes.", ""]
    if not rows:
        lines.append("No planned feature requests right now.")
    else:
        for row in rows:
            title = str(row["title"] or "Feature request")
            if len(title) > 90:
                title = title[:89].rstrip() + "…"
            lines.append(f"- <#{int(row['thread_id'])}> — {title} ({int(row['votes'] or 0)} votes)")
        lines.append("")
        lines.append("The bot keeps this list updated. Staff move a request with `/feature status`.")
    return "\n".join(lines)[:2000]


async def update_planned_list(bot: Any) -> bool:
    """Create (once) or edit the short Planned list message."""
    try:
        db = await get_db()
        cursor = await db.execute("SELECT COUNT(*) AS n FROM feature_requests WHERE status = 'planned'")
        count_row = await cursor.fetchone()
        planned_count = int(count_row["n"] or 0) if count_row else 0
        existing_id = await _get_setting(db, "planned_list_message_id")
        if planned_count == 0 and not existing_id:
            # Nothing planned yet: do not post an empty list.
            return False

        channel = await _planned_channel(bot)
        if channel is None:
            return False
        text = await planned_list_text(db)

        msg = None
        if existing_id:
            try:
                msg = await channel.fetch_message(int(existing_id))
            except Exception:
                msg = None
        if msg is None:
            # Look for an earlier bot list message before creating a second one.
            try:
                async for old in channel.history(limit=50):
                    if (
                        getattr(getattr(old, "author", None), "id", None) == getattr(getattr(bot, "user", None), "id", None)
                        and str(getattr(old, "content", "")).startswith("**Planned features**")
                    ):
                        msg = old
                        break
            except Exception:
                msg = None

        if msg is not None:
            await msg.edit(content=text)
            await _set_setting(db, "planned_list_message_id", str(msg.id))
            await _set_setting(db, "planned_list_channel_id", str(channel.id))
            return True

        sent = await channel.send(text)
        await _set_setting(db, "planned_list_message_id", str(sent.id))
        await _set_setting(db, "planned_list_channel_id", str(channel.id))
        try:
            await sent.pin()
        except Exception:
            pass
        logger.info("Planned feature list posted in #%s", getattr(channel, "name", channel.id))
        return True
    except Exception:
        logger.exception("Failed to update the Planned list")
        return False


async def recount_votes(bot: Any, thread: Any) -> int:
    """Recount 👍 votes on the starter message and react to the threshold.

    Stores the voters in feature_votes (for the one-time Shipped ping). When
    the request reaches 10+ votes for the first time it becomes Planned, gets
    the Planned tag, and joins the Planned list once.
    """
    if not is_feedback_thread(thread):
        return 0
    await ensure_feature_row(thread)
    msg = await _starter_message(thread)
    if msg is None:
        return 0

    bot_id = getattr(getattr(bot, "user", None), "id", None)
    voters: dict[int, None] = {}
    for reaction in getattr(msg, "reactions", []) or []:
        if str(getattr(reaction, "emoji", "")) != VOTE_EMOJI:
            continue
        try:
            users = [u async for u in reaction.users()]
        except Exception:
            continue
        for user in users:
            uid = int(getattr(user, "id", 0) or 0)
            if not uid or uid == bot_id or getattr(user, "bot", False):
                continue
            voters[uid] = None

    tid = int(thread.id)
    db = await get_db()
    await db.execute("DELETE FROM feature_votes WHERE thread_id = ?", (tid,))
    now = utc_now_iso()
    for uid in voters:
        await db.execute(
            "INSERT OR IGNORE INTO feature_votes (thread_id, user_id, voted_at) VALUES (?, ?, ?)",
            (tid, uid, now),
        )
    count = len(voters)
    await db.execute(
        "UPDATE feature_requests SET votes = ?, updated_at = ? WHERE thread_id = ?",
        (count, now, tid),
    )
    await db.commit()

    cursor = await db.execute(
        "SELECT status, planned_at, threshold_noted FROM feature_requests WHERE thread_id = ?",
        (tid,),
    )
    row = await cursor.fetchone()
    if row is None:
        return count
    status = str(row["status"] or "open")
    if count >= _threshold() and status == "open" and not row["planned_at"]:
        claimed = await db.execute(
            "UPDATE feature_requests SET status = 'planned', planned_at = ?, threshold_noted = 1, updated_at = ? "
            "WHERE thread_id = ? AND status = 'open' AND planned_at IS NULL",
            (now, now, tid),
        )
        await db.commit()
        if int(claimed.rowcount or 0) > 0:
            await _apply_tag(thread, PLANNED_TAG)
            if not row["threshold_noted"]:
                try:
                    await thread.send(
                        f"This request reached {_threshold()} votes and was added to the Planned list."
                    )
                except Exception:
                    logger.debug("Could not post threshold note in %s", tid, exc_info=True)
        await update_planned_list(bot)
    elif status == "planned":
        # Keep the vote count shown on the Planned list current.
        await update_planned_list(bot)
    return count


async def _voter_ids(thread_id: int) -> list[int]:
    db = await get_db()
    cursor = await db.execute(
        "SELECT user_id FROM feature_votes WHERE thread_id = ? ORDER BY user_id", (thread_id,)
    )
    return [int(r["user_id"]) for r in await cursor.fetchall()]


async def set_status(bot: Any, thread: Any, status: str, note: str | None = None) -> dict[str, Any]:
    """Move a request to Shipped or Rejected (staff command path)."""
    status = str(status or "").strip().lower()
    if status not in STATUS_LABELS:
        raise ValueError("status must be Shipped or Rejected")
    if not is_feedback_thread(thread):
        raise ValueError("That post is not in the feedback forum")
    await ensure_feature_row(thread)
    tid = int(thread.id)
    db = await get_db()
    now = utc_now_iso()
    await db.execute(
        "UPDATE feature_requests SET status = ?, updated_at = ? WHERE thread_id = ?",
        (status, now, tid),
    )
    await db.commit()

    label = STATUS_LABELS[status]
    tagged = await _apply_tag(thread, label)
    note_text = f" {note.strip()}" if note and note.strip() else ""
    result: dict[str, Any] = {"thread_id": tid, "status": status, "tagged": tagged, "pinged": 0}

    if status == "shipped":
        cursor = await db.execute(
            "SELECT shipped_pinged FROM feature_requests WHERE thread_id = ?", (tid,)
        )
        row = await cursor.fetchone()
        already_pinged = bool(row and int(row["shipped_pinged"] or 0))
        result["already_pinged"] = already_pinged
        if not already_pinged:
            # Claim before sending so the voters can never be pinged twice.
            await db.execute(
                "UPDATE feature_requests SET shipped_pinged = 1, updated_at = ? WHERE thread_id = ?",
                (now, tid),
            )
            await db.commit()
            voters = await _voter_ids(tid)
            allowed = discord.AllowedMentions(everyone=False, roles=False, replied_user=False)
            content = "Shipped in OPS ROOM." + (f" Note: {note}" if note else "")
            if voters:
                content = " ".join(f"<@{uid}>" for uid in voters) + " " + content
                allowed = discord.AllowedMentions(
                    users=[discord.Object(id=uid) for uid in voters],
                    roles=False,
                    everyone=False,
                    replied_user=False,
                )
            if getattr(thread, "archived", False):
                try:
                    await thread.edit(archived=False, reason="Feature shipped")
                except Exception:
                    pass
            try:
                await thread.send(content=content[:2000], allowed_mentions=allowed)
                result["pinged"] = len(voters)
            except Exception:
                logger.exception("Could not post Shipped reply in thread %s", tid)

    await update_planned_list(bot)
    return result
