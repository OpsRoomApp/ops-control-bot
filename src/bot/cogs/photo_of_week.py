"""OPS CONTROL - Photo of the Week cog.

Channel: #photo-of-the-week (PHOTO_CHANNEL_ID).
Role: Photographer of the Week (PHOTOGRAPHER_ROLE_ID), temporary.

Flow (times in config.timezone, default UTC):
  * Members post their own screenshot in the channel. One entry per member
    per week (week = Monday 00:00 to Sunday 23:59). If a member posts a
    second shot in the same week, the first is kept and the bot asks them in
    one line to delete the extra.
  * Monday: the bot posts one vote message for the week that just ended
    (image + member name per entry, one reaction per entry). If there are no
    entries, the vote is skipped quietly.
  * Sunday 23:59 (a week later): voting closes. The entry with the most
    votes wins. The winner is announced with credit, gets the temporary
    Photographer of the Week role, and is added at the top of one pinned
    winners message that the bot keeps updating.
  * The role lasts one week: it is removed at the next Sunday close (or moved
    to the new winner).
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.cogs.photo_of_week")

NUMBER_EMOJIS = [f"{i}\ufe0f\u20e3" for i in range(1, 11)]  # 1️⃣ .. 🔟
ENTRIES_PER_VOTE_MESSAGE = 10
WINNERS_SHOWN = 20
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


# ---------------------------------------------------------------------------
# Pure helpers (unit tested without Discord)
# ---------------------------------------------------------------------------


def local_tz():
    try:
        return ZoneInfo(config.timezone or "UTC")
    except Exception:
        return timezone.utc


def monday_of(moment: datetime) -> date:
    """Return the Monday date of the week that contains moment."""
    return (moment - timedelta(days=moment.weekday())).date()


def week_key_for(moment: datetime) -> str:
    """Week key = ISO date of that week's Monday."""
    return monday_of(moment).isoformat()


def previous_week_key(moment: datetime) -> str:
    return (monday_of(moment) - timedelta(days=7)).isoformat()


def close_at_for(week_start: str, tz=None) -> datetime:
    """Voting for week_start opens the next Monday and closes 13 days later,
    Sunday 23:59 local time (the Sunday after the voting week)."""
    tz = tz or local_tz()
    day = date.fromisoformat(week_start) + timedelta(days=13)
    return datetime.combine(day, time(23, 59), tzinfo=tz)


def extract_image_url(message) -> str | None:
    """Return the URL of the first image attachment in the message, if any."""
    for attachment in getattr(message, "attachments", []) or []:
        content_type = (getattr(attachment, "content_type", "") or "").lower()
        url = str(getattr(attachment, "url", "") or "")
        path = url.split("?", 1)[0].lower()
        if content_type.startswith("image/") or path.endswith(IMAGE_EXTENSIONS):
            return url
    return None


def pick_winner(entries: list[dict], votes: dict[int, int]) -> tuple[dict | None, int]:
    """Pick the entry with the most votes. Tie-break: earliest entry (lowest id).

    entries: list of {"id", ...}; votes: {entry_id: count}. Returns (entry, count)
    or (None, 0) when nobody voted.
    """
    best = None
    best_votes = 0
    for entry in sorted(entries, key=lambda e: int(e["id"])):
        count = int(votes.get(int(entry["id"]), 0))
        if count > best_votes:
            best = entry
            best_votes = count
    return best, best_votes


def build_winners_description(rows: list) -> str:
    """Build the pinned winners post text, newest winner at the top."""
    lines: list[str] = []
    for row in rows:
        votes = int(row["votes"] or 0)
        vote_word = "vote" if votes == 1 else "votes"
        line = (
            f"**Week of {row['week_start']}** - {row['username']} "
            f"({votes} {vote_word})"
        )
        if row["image_url"]:
            line += f" - [photo]({row['image_url']})"
        lines.append(line)
    return "\n".join(lines)[:4096] or "No winners yet."


def vote_components(entries: list[dict]) -> list[str]:
    """Return the reaction emoji for each entry, in order."""
    return [NUMBER_EMOJIS[i % len(NUMBER_EMOJIS)] for i in range(len(entries))]


# ---------------------------------------------------------------------------
# Cog
# ---------------------------------------------------------------------------


class PhotoOfWeekCog(commands.Cog):
    """Photo of the week contest: entries, Monday vote, Sunday winner."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._task: tasks.Loop | None = None

    async def cog_load(self) -> None:
        if not config.photo_channel_id:
            logger.info("PHOTO_CHANNEL_ID not set - photo of the week disabled")
            return
        interval = max(30, int(config.photo_poll_seconds))
        self._task = tasks.loop(seconds=interval)(self._tick)
        self._task.start()
        logger.info("Photo of the week started: channel=%s poll=%ss", config.photo_channel_id, interval)

    async def cog_unload(self) -> None:
        if self._task:
            self._task.cancel()

    async def _tick(self) -> None:
        try:
            now = datetime.now(local_tz())
            await self.open_previous_week(now)
            await self.close_due_votes(now)
        except Exception:
            logger.exception("Photo of the week tick failed")

    # -- Entries ------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        try:
            if message.author.bot:
                return
            if not config.photo_channel_id or message.channel.id != int(config.photo_channel_id):
                return
            image_url = extract_image_url(message)
            if not image_url:
                return
            week = week_key_for(datetime.now(local_tz()))
            db = await get_db()
            cursor = await db.execute(
                """
                INSERT OR IGNORE INTO photo_entries
                    (week_start, user_id, username, message_id, channel_id, image_url, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    week,
                    message.author.id,
                    getattr(message.author, "display_name", None) or message.author.name,
                    message.id,
                    message.channel.id,
                    image_url,
                    utc_now_iso(),
                ),
            )
            await db.commit()
            if cursor.rowcount == 0:
                # Keep the first entry; ask for the extra shot to be deleted.
                try:
                    await message.reply(
                        f"{message.author.mention} You already entered this week. "
                        "Please delete this extra shot.",
                        mention_author=False,
                    )
                except Exception:
                    logger.exception("Could not ask member to delete an extra photo entry")
                return
            logger.info("Photo entry recorded: %s week %s", message.author.id, week)
        except Exception:
            logger.exception("Photo entry handling failed")

    # -- Monday vote --------------------------------------------------------

    async def open_previous_week(self, now: datetime | None = None) -> int:
        """Open the vote for last week's entries. Returns vote messages sent."""
        now = now or datetime.now(local_tz())
        week = previous_week_key(now)
        db = await get_db()
        cursor = await db.execute("SELECT 1 FROM photo_weeks WHERE week_start = ?", (week,))
        if await cursor.fetchone() is not None:
            return 0
        cursor = await db.execute(
            "SELECT id, user_id, username, image_url FROM photo_entries WHERE week_start = ? ORDER BY id",
            (week,),
        )
        entries = [dict(r) for r in await cursor.fetchall()]
        if not entries:
            # No entries: skip the vote quietly.
            await db.execute(
                "INSERT OR IGNORE INTO photo_weeks (week_start, status) VALUES (?, 'skipped')",
                (week,),
            )
            await db.commit()
            return 0
        sent = await self.post_vote(week, entries)
        if sent == 0:
            return 0
        await db.execute(
            "INSERT OR IGNORE INTO photo_weeks (week_start, status, opened_at) VALUES (?, 'voting', ?)",
            (week, utc_now_iso()),
        )
        await db.commit()
        logger.info("Photo vote opened for week %s (%s entries, %s message(s))", week, len(entries), sent)
        return sent

    async def post_vote(self, week: str, entries: list[dict]) -> int:
        channel = self.bot.get_channel(config.photo_channel_id)
        if channel is None:
            logger.warning("Photo channel %s not found", config.photo_channel_id)
            return 0
        db = await get_db()
        sent = 0
        for start in range(0, len(entries), ENTRIES_PER_VOTE_MESSAGE):
            chunk = entries[start:start + ENTRIES_PER_VOTE_MESSAGE]
            embeds = []
            for offset, entry in enumerate(chunk):
                number = start + offset + 1
                name = entry.get("username") or "member"
                embed = discord.Embed(
                    title=f"Entry {number} - {name}",
                    color=0xEC4899,
                )
                embed.set_image(url=entry["image_url"])
                embeds.append(embed)
            header = "**Photo of the Week** - vote for your favourite with the reactions below. Voting closes Sunday."
            if start > 0:
                header = f"**Photo of the Week** - entries {start + 1}-{start + len(chunk)}. Voting closes Sunday."
            message = await channel.send(content=header, embeds=embeds)
            row_entries = []
            emojis = vote_components(chunk)
            for entry, emoji in zip(chunk, emojis):
                try:
                    await message.add_reaction(emoji)
                except Exception:
                    logger.exception("Could not add vote reaction %s", emoji)
                row_entries.append(
                    {
                        "entry_id": int(entry["id"]),
                        "user_id": int(entry["user_id"]),
                        "username": entry.get("username") or "member",
                        "image_url": entry["image_url"],
                        "emoji": emoji,
                    }
                )
            await db.execute(
                "INSERT OR REPLACE INTO photo_vote_messages (message_id, week_start, entries) VALUES (?, ?, ?)",
                (message.id, week, json.dumps(row_entries)),
            )
            await db.commit()
            sent += 1
        return sent

    # -- Sunday close -------------------------------------------------------

    async def close_due_votes(self, now: datetime | None = None) -> list[str]:
        now = now or datetime.now(local_tz())
        db = await get_db()
        cursor = await db.execute("SELECT week_start FROM photo_weeks WHERE status = 'voting'")
        rows = await cursor.fetchall()
        closed: list[str] = []
        for row in rows:
            week = row["week_start"]
            if now < close_at_for(week):
                continue
            if await self.finish_vote(week, now):
                closed.append(week)
        return closed

    async def _tally(self, week: str) -> tuple[list[dict], dict[int, int]]:
        channel = self.bot.get_channel(config.photo_channel_id)
        db = await get_db()
        cursor = await db.execute(
            "SELECT message_id, entries FROM photo_vote_messages WHERE week_start = ?",
            (week,),
        )
        rows = await cursor.fetchall()
        all_entries: list[dict] = []
        votes: dict[int, int] = {}
        for row in rows:
            entries = json.loads(row["entries"])
            for entry in entries:
                entry["id"] = int(entry["entry_id"])
            all_entries.extend(entries)
            message = None
            if channel is not None:
                try:
                    message = await channel.fetch_message(int(row["message_id"]))
                except Exception:
                    logger.warning("Vote message %s not found", row["message_id"])
            for entry in entries:
                count = 0
                if message is not None:
                    reaction = next(
                        (r for r in message.reactions if str(r.emoji) == entry["emoji"]),
                        None,
                    )
                    if reaction is not None:
                        try:
                            async for user in reaction.users():
                                if not user.bot:
                                    count += 1
                        except Exception:
                            logger.exception("Could not read votes for %s", entry["emoji"])
                votes[int(entry["entry_id"])] = count
        return all_entries, votes

    async def finish_vote(self, week: str, now: datetime | None = None) -> bool:
        """Close voting for week: announce winner, update role and pinned post."""
        now = now or datetime.now(local_tz())
        channel = self.bot.get_channel(config.photo_channel_id)
        db = await get_db()
        entries, votes = await self._tally(week)
        winner, winner_votes = pick_winner(entries, votes)
        if channel is None:
            logger.warning("Photo channel %s not found; cannot announce winner", config.photo_channel_id)
            return False

        if winner is not None and winner_votes > 0:
            name = winner.get("username") or "member"
            vote_word = "vote" if winner_votes == 1 else "votes"
            embed = discord.Embed(
                title=f"Photo of the Week - {week}",
                description=f"Winner: **{name}** with **{winner_votes}** {vote_word}!",
                color=0xFACC15,
            )
            embed.set_image(url=winner["image_url"])
            try:
                await channel.send(content=f"<@{winner['user_id']}>", embed=embed)
            except Exception:
                logger.exception("Could not announce the photo winner")
            await self._crown(int(winner["user_id"]), now)
            await db.execute(
                "INSERT INTO photo_winners (week_start, user_id, username, image_url, votes, won_at) VALUES (?, ?, ?, ?, ?, ?)",
                (week, int(winner["user_id"]), name, winner["image_url"], winner_votes, utc_now_iso()),
            )
            await db.execute(
                "INSERT OR REPLACE INTO photo_settings (key, value) VALUES ('role_holder', ?)",
                (str(winner["user_id"]),),
            )
            await self._update_winners_post()
            await db.execute(
                "UPDATE photo_weeks SET status = 'closed', closed_at = ?, winner_id = ?, winner_name = ?, winner_votes = ? WHERE week_start = ?",
                (utc_now_iso(), int(winner["user_id"]), name, winner_votes, week),
            )
        else:
            try:
                await channel.send(f"Voting for the week of {week} is closed. No votes were cast, so there is no winner.")
            except Exception:
                logger.exception("Could not announce the photo vote result")
            await self._clear_role_holder()
            await db.execute(
                "UPDATE photo_weeks SET status = 'closed', closed_at = ?, winner_id = NULL, winner_name = NULL, winner_votes = 0 WHERE week_start = ?",
                (utc_now_iso(), week),
            )
        await db.commit()
        logger.info("Photo vote closed for week %s (winner=%s votes=%s)", week, winner.get("username") if winner else None, winner_votes)
        return True

    async def _guild(self):
        guild = self.bot.get_guild(config.guild_id)
        return guild

    async def _member(self, user_id: int):
        guild = await self._guild()
        if guild is None:
            return None, None
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = None
        return guild, member

    async def _clear_role_holder(self) -> None:
        if not config.photographer_role_id:
            return
        db = await get_db()
        cursor = await db.execute("SELECT value FROM photo_settings WHERE key = 'role_holder'")
        row = await cursor.fetchone()
        if not row or not row["value"]:
            return
        guild, member = await self._member(int(row["value"]))
        role = guild.get_role(int(config.photographer_role_id)) if guild else None
        if member is not None and role is not None and role in member.roles:
            try:
                await member.remove_roles(role, reason="Photographer of the Week: week ended")
            except Exception:
                logger.exception("Could not remove Photographer of the Week role from %s", member.id)
        await db.execute("DELETE FROM photo_settings WHERE key = 'role_holder'")
        await db.commit()

    async def _crown(self, user_id: int, now: datetime) -> None:
        if not config.photographer_role_id:
            return
        db = await get_db()
        cursor = await db.execute("SELECT value FROM photo_settings WHERE key = 'role_holder'")
        row = await cursor.fetchone()
        previous = int(row["value"]) if row and row["value"] else None
        if previous is not None and previous != user_id:
            guild, old_member = await self._member(previous)
            role = guild.get_role(int(config.photographer_role_id)) if guild else None
            if old_member is not None and role is not None and role in old_member.roles:
                try:
                    await old_member.remove_roles(role, reason="Photographer of the Week: new winner crowned")
                except Exception:
                    logger.exception("Could not remove old Photographer role from %s", previous)
        guild, member = await self._member(user_id)
        role = guild.get_role(int(config.photographer_role_id)) if guild else None
        if member is not None and role is not None and role not in member.roles:
            try:
                await member.add_roles(role, reason="Photographer of the Week winner")
            except Exception:
                logger.exception("Could not give Photographer of the Week role to %s", user_id)

    async def _update_winners_post(self) -> None:
        channel = self.bot.get_channel(config.photo_channel_id)
        if channel is None:
            return
        db = await get_db()
        cursor = await db.execute(
            "SELECT * FROM photo_winners ORDER BY id DESC LIMIT ?", (WINNERS_SHOWN,)
        )
        rows = await cursor.fetchall()
        embed = discord.Embed(
            title="Photo of the Week - Winners",
            description=build_winners_description(rows),
            color=0xFACC15,
        )
        embed.set_footer(text="Newest winner at the top. One photo per member each week.")
        cursor = await db.execute("SELECT value FROM photo_settings WHERE key = 'winners_message_id'")
        row = await cursor.fetchone()
        message = None
        if row and row["value"]:
            try:
                message = await channel.fetch_message(int(row["value"]))
            except Exception:
                message = None
        if message is not None:
            try:
                await message.edit(embed=embed)
                return
            except Exception:
                logger.exception("Could not edit pinned winners message")
        try:
            message = await channel.send(embed=embed)
            await message.pin()
        except Exception:
            logger.exception("Could not create pinned winners message")
            return
        await db.execute(
            "INSERT OR REPLACE INTO photo_settings (key, value) VALUES ('winners_message_id', ?)",
            (str(message.id),),
        )
        await db.commit()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PhotoOfWeekCog(bot))
    logger.info("Photo of the week cog loaded.")
