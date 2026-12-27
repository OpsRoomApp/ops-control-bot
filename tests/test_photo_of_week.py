"""Photo of the week: entries, Monday vote, Sunday winner, pinned winners post."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

os.environ["DATABASE_PATH"] = os.path.join(tempfile.gettempdir(), "ops_control_photo_test.db")
os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")
os.environ["PHOTO_CHANNEL_ID"] = "999"
os.environ["PHOTOGRAPHER_ROLE_ID"] = "777"

from bot.cogs.photo_of_week import (  # noqa: E402
    NUMBER_EMOJIS,
    PhotoOfWeekCog,
    build_winners_description,
    close_at_for,
    extract_image_url,
    monday_of,
    pick_winner,
    previous_week_key,
    week_key_for,
)
from bot.database import close_db, get_db, init_db  # noqa: E402

CHANNEL_ID = 999
ROLE_ID = 777


class PureHelperTests(unittest.TestCase):
    def test_sunday_belongs_to_monday_week(self):
        sunday = datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(week_key_for(sunday), "2026-12-21")
        self.assertEqual(previous_week_key(sunday), "2026-12-14")
        self.assertEqual(monday_of(sunday).isoformat(), "2026-12-21")

    def test_vote_closes_sunday_2359_after_voting_week(self):
        close = close_at_for("2026-12-21", timezone.utc)
        self.assertEqual(close, datetime(2027, 1, 3, 23, 59, tzinfo=timezone.utc))

    def test_extract_image_url(self):
        png = SimpleNamespace(url="https://cdn.example/a.png", content_type="image/png")
        self.assertEqual(extract_image_url(SimpleNamespace(attachments=[png])), "https://cdn.example/a.png")
        txt = SimpleNamespace(url="https://cdn.example/a.txt", content_type="text/plain")
        self.assertIsNone(extract_image_url(SimpleNamespace(attachments=[txt])))
        self.assertIsNone(extract_image_url(SimpleNamespace(attachments=[])))

    def test_pick_winner_and_tie_break(self):
        entries = [{"id": 2}, {"id": 1}, {"id": 3}]
        self.assertEqual(pick_winner(entries, {1: 1, 2: 3, 3: 3})[0]["id"], 2)  # tie -> earliest id
        self.assertEqual(pick_winner(entries, {1: 0, 2: 0, 3: 0}), (None, 0))
        self.assertEqual(pick_winner([], {})[0], None)

    def test_winners_description_newest_first(self):
        rows = [
            {"week_start": "2026-12-28", "username": "Bob", "votes": 4, "image_url": "https://x/b.png"},
            {"week_start": "2026-12-21", "username": "Alice", "votes": 2, "image_url": "https://x/a.png"},
        ]
        text = build_winners_description(rows)
        self.assertLess(text.index("Bob"), text.index("Alice"))


class _Msg:
    def __init__(self, mid):
        self.id = mid
        self.reactions = []
        self.add_reaction = mock.AsyncMock()
        self.pin = mock.AsyncMock()
        self.edit = mock.AsyncMock()
        self.reply = mock.AsyncMock()
        self.delete = mock.AsyncMock()


class _Reaction:
    def __init__(self, emoji, users):
        self.emoji = emoji
        self._users = users

    def users(self):
        async def gen():
            for user in self._users:
                yield user
        return gen()


class _Member:
    def __init__(self, uid, name, roles=None):
        self.id = uid
        self.display_name = name
        self.name = name.lower()
        self.mention = f"<@{uid}>"
        self.roles = list(roles or [])
        self.added = []
        self.removed = []

    async def add_roles(self, *roles, reason=None):
        for role in roles:
            if role not in self.roles:
                self.roles.append(role)
            self.added.append(role.id)

    async def remove_roles(self, *roles, reason=None):
        for role in roles:
            self.roles = [r for r in self.roles if r.id != role.id]
            self.removed.append(role.id)


class _Role:
    def __init__(self, rid):
        self.id = rid
        self.name = "Photographer of the Week"


class _Guild:
    def __init__(self, members):
        self.id = 1
        self.role = _Role(ROLE_ID)
        self._members = {m.id: m for m in members}
        self.members = list(members)

    def get_member(self, uid):
        return self._members.get(int(uid))

    async def fetch_member(self, uid):
        return self._members[int(uid)]

    def get_role(self, rid):
        return self.role if int(rid) == ROLE_ID else None


class _Channel:
    def __init__(self):
        self.id = CHANNEL_ID
        self.sent = []
        self._next = 5000
        self.messages = {}
        self.send = mock.AsyncMock(side_effect=self._send)

    async def _send(self, *args, **kwargs):
        self._next += 1
        msg = _Msg(self._next)
        msg.content = kwargs.get("content") or (args[0] if args else None)
        msg.embeds = kwargs.get("embeds") or ([kwargs["embed"]] if "embed" in kwargs else [])
        self.sent.append(msg)
        self.messages[msg.id] = msg
        return msg

    async def fetch_message(self, mid):
        return self.messages[int(mid)]


class _Bot:
    def __init__(self, guild, channel):
        self.guild = guild
        self.channel = channel

    def get_channel(self, cid):
        return self.channel if int(cid) == CHANNEL_ID else None

    def get_guild(self, gid):
        return self.guild if int(gid) == 1 else None


class PhotoCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        await self._clear()

    async def asyncTearDown(self):
        await close_db()

    async def _clear(self):
        db = await get_db()
        for table in ("photo_entries", "photo_vote_messages", "photo_weeks", "photo_winners", "photo_settings"):
            await db.execute(f"DELETE FROM {table}")
        await db.commit()

    def _cog(self, members):
        self.alice = next((m for m in members if m.id == 801), None)
        self.bob = next((m for m in members if m.id == 802), None)
        self.guild = _Guild(members)
        self.channel = _Channel()
        self.bot = _Bot(self.guild, self.channel)
        return PhotoOfWeekCog(self.bot)

    async def _add_entry(self, week, user_id, username, url="https://cdn/a.png"):
        db = await get_db()
        await db.execute(
            "INSERT INTO photo_entries (week_start, user_id, username, message_id, channel_id, image_url, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (week, user_id, username, user_id * 10, CHANNEL_ID, url, "2026-12-21T10:00:00+00:00"),
        )
        await db.commit()

    # -- Entries ------------------------------------------------------------

    async def test_one_entry_per_member_and_extra_is_asked_to_delete(self):
        cog = self._cog([])
        author = SimpleNamespace(id=801, display_name="Alice", name="alice", bot=False, mention="<@801>")
        image = SimpleNamespace(url="https://cdn/a.png", content_type="image/png")
        first = SimpleNamespace(id=1001, author=author, channel=SimpleNamespace(id=CHANNEL_ID),
                                attachments=[image], reply=mock.AsyncMock())
        second = SimpleNamespace(id=1002, author=author, channel=SimpleNamespace(id=CHANNEL_ID),
                                 attachments=[image], reply=mock.AsyncMock())
        text_only = SimpleNamespace(id=1003, author=author, channel=SimpleNamespace(id=CHANNEL_ID),
                                    attachments=[], reply=mock.AsyncMock())

        await cog.on_message(first)
        first.reply.assert_not_awaited()
        await cog.on_message(second)
        second.reply.assert_awaited_once()
        line = second.reply.await_args.args[0]
        self.assertIn("already entered this week", line)
        self.assertIn("delete this extra shot", line)
        await cog.on_message(text_only)
        text_only.reply.assert_not_awaited()

        db = await get_db()
        cur = await db.execute("SELECT COUNT(*) AS n, MIN(message_id) AS m FROM photo_entries")
        row = await cur.fetchone()
        self.assertEqual(row["n"], 1)
        self.assertEqual(row["m"], 1001)  # first shot kept

    async def test_bot_messages_are_ignored(self):
        cog = self._cog([])
        author = SimpleNamespace(id=999, display_name="Bot", name="bot", bot=True, mention="<@999>")
        image = SimpleNamespace(url="https://cdn/a.png", content_type="image/png")
        msg = SimpleNamespace(id=1, author=author, channel=SimpleNamespace(id=CHANNEL_ID), attachments=[image])
        await cog.on_message(msg)
        db = await get_db()
        cur = await db.execute("SELECT COUNT(*) AS n FROM photo_entries")
        self.assertEqual((await cur.fetchone())["n"], 0)

    # -- Monday vote --------------------------------------------------------

    async def test_monday_vote_skips_quietly_with_no_entries(self):
        cog = self._cog([])
        sent = await cog.open_previous_week(datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc))
        self.assertEqual(sent, 0)
        self.channel.send.assert_not_awaited()
        db = await get_db()
        cur = await db.execute("SELECT status FROM photo_weeks WHERE week_start='2026-12-21'")
        self.assertEqual((await cur.fetchone())["status"], "skipped")

    async def test_monday_vote_posts_entries_with_one_reaction_each(self):
        await self._add_entry("2026-12-21", 801, "Alice", "https://cdn/a.png")
        await self._add_entry("2026-12-21", 802, "Bob", "https://cdn/b.png")
        cog = self._cog([])
        now = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
        self.assertEqual(await cog.open_previous_week(now), 1)
        self.assertEqual(await cog.open_previous_week(now), 0)  # no duplicate on the next tick
        self.channel.send.assert_awaited_once()
        msg = self.channel.sent[0]
        self.assertEqual(len(msg.embeds), 2)
        self.assertIn("Alice", msg.embeds[0].title)
        self.assertIn("Bob", msg.embeds[1].title)
        self.assertEqual(msg.embeds[0].image.url, "https://cdn/a.png")
        self.assertEqual(msg.embeds[1].image.url, "https://cdn/b.png")
        self.assertIn("Voting closes Sunday", msg.content)
        self.assertEqual(
            [c.args[0] for c in msg.add_reaction.await_args_list],
            [NUMBER_EMOJIS[0], NUMBER_EMOJIS[1]],
        )
        db = await get_db()
        cur = await db.execute("SELECT status FROM photo_weeks WHERE week_start='2026-12-21'")
        self.assertEqual((await cur.fetchone())["status"], "voting")

    async def test_more_than_ten_entries_split_over_messages(self):
        for i in range(12):
            await self._add_entry("2027-01-04", 800 + i, f"User{i}")
        cog = self._cog([])
        sent = await cog.open_previous_week(datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc))
        self.assertEqual(sent, 2)
        self.assertEqual(len(self.channel.sent[0].embeds), 10)
        self.assertEqual(len(self.channel.sent[1].embeds), 2)

    # -- Sunday close -------------------------------------------------------

    async def _insert_vote(self, week, message_id, entries):
        db = await get_db()
        await db.execute(
            "INSERT OR REPLACE INTO photo_vote_messages (message_id, week_start, entries) VALUES (?,?,?)",
            (message_id, week, json.dumps(entries)),
        )
        await db.execute(
            "INSERT OR REPLACE INTO photo_weeks (week_start, status, opened_at) VALUES (?, 'voting', ?)",
            (week, "2026-12-28T09:00:00+00:00"),
        )
        await db.commit()

    async def test_sunday_winner_gets_role_announcement_and_pinned_post(self):
        await self._add_entry("2026-12-21", 801, "Alice", "https://cdn/a.png")
        await self._add_entry("2026-12-21", 802, "Bob", "https://cdn/b.png")
        await self._insert_vote("2026-12-21", 4001, [
            {"entry_id": 1, "user_id": 801, "username": "Alice", "image_url": "https://cdn/a.png", "emoji": NUMBER_EMOJIS[0]},
            {"entry_id": 2, "user_id": 802, "username": "Bob", "image_url": "https://cdn/b.png", "emoji": NUMBER_EMOJIS[1]},
        ])
        alice = _Member(801, "Alice")
        bob = _Member(802, "Bob")
        cog = self._cog([alice, bob])
        # Bob holds the role from last week; Alice gets 2 votes, Bob 1 (plus a bot vote ignored).
        vote_msg = _Msg(4001)
        vote_msg.reactions = [
            _Reaction(NUMBER_EMOJIS[0], [SimpleNamespace(id=1, bot=False), SimpleNamespace(id=2, bot=False)]),
            _Reaction(NUMBER_EMOJIS[1], [SimpleNamespace(id=3, bot=False), SimpleNamespace(id=4, bot=True)]),
        ]
        self.channel.messages[4001] = vote_msg
        bob.roles.append(self.guild.role)
        db = await get_db()
        await db.execute("INSERT OR REPLACE INTO photo_settings (key, value) VALUES ('role_holder', '802')")
        await db.commit()

        self.assertTrue(await cog.finish_vote("2026-12-21", datetime(2027, 1, 3, 23, 59, tzinfo=timezone.utc)))

        # Announcement with credit for Alice.
        announce = self.channel.sent[0]
        self.assertEqual(announce.content, "<@801>")
        self.assertIn("Alice", announce.embeds[0].description)
        self.assertIn("**2** votes", announce.embeds[0].description)
        # Role: Alice has it, Bob lost it.
        self.assertIn(self.guild.role, alice.roles)
        self.assertNotIn(self.guild.role, bob.roles)
        # Pinned winners post created and pinned, Alice at the top.
        pinned = self.channel.sent[1]
        pinned.pin.assert_awaited_once()
        self.assertIn("Winners", pinned.embeds[0].title)
        self.assertIn("Alice", pinned.embeds[0].description)
        cur = await db.execute("SELECT status, winner_id, winner_name, winner_votes FROM photo_weeks WHERE week_start='2026-12-21'")
        row = await cur.fetchone()
        self.assertEqual((row["status"], row["winner_id"], row["winner_name"], row["winner_votes"]), ("closed", 801, "Alice", 2))

    async def test_next_winner_edits_pinned_post_newest_first_and_moves_role(self):
        await self._add_entry("2026-12-28", 802, "Bob", "https://cdn/b.png")
        await self._insert_vote("2026-12-28", 4002, [
            {"entry_id": 3, "user_id": 802, "username": "Bob", "image_url": "https://cdn/b.png", "emoji": NUMBER_EMOJIS[0]},
        ])
        alice = _Member(801, "Alice")
        bob = _Member(802, "Bob")
        cog = self._cog([alice, bob])
        db = await get_db()
        await db.execute(
            "INSERT INTO photo_winners (week_start, user_id, username, image_url, votes, won_at) VALUES (?,?,?,?,?,?)",
            ("2026-12-21", 801, "Alice", "https://cdn/a.png", 2, "2027-01-03T23:59:00+00:00"),
        )
        await db.execute("INSERT OR REPLACE INTO photo_settings (key, value) VALUES ('role_holder', '801')")
        await db.commit()
        alice.roles.append(self.guild.role)

        pinned = _Msg(5050)
        self.channel.messages[5050] = pinned
        await db.execute("INSERT OR REPLACE INTO photo_settings (key, value) VALUES ('winners_message_id', '5050')")
        await db.commit()
        vote_msg = _Msg(4002)
        vote_msg.reactions = [_Reaction(NUMBER_EMOJIS[0], [SimpleNamespace(id=1, bot=False)])]
        self.channel.messages[4002] = vote_msg

        self.assertTrue(await cog.finish_vote("2026-12-28", datetime(2027, 1, 10, 23, 59, tzinfo=timezone.utc)))

        pinned.edit.assert_awaited_once()
        desc = pinned.edit.await_args.kwargs["embed"].description
        self.assertLess(desc.index("Bob"), desc.index("Alice"))  # newest at the top
        self.assertNotIn(self.guild.role, alice.roles)
        self.assertIn(self.guild.role, bob.roles)
        # No new pinned message: sent only the announcement.
        self.assertEqual(len(self.channel.sent), 1)

    async def test_no_votes_means_no_winner_and_role_is_cleared(self):
        await self._add_entry("2026-12-21", 801, "Alice", "https://cdn/a.png")
        await self._insert_vote("2026-12-21", 4003, [
            {"entry_id": 1, "user_id": 801, "username": "Alice", "image_url": "https://cdn/a.png", "emoji": NUMBER_EMOJIS[0]},
        ])
        alice = _Member(801, "Alice")
        cog = self._cog([alice])
        alice.roles.append(self.guild.role)
        db = await get_db()
        await db.execute("INSERT OR REPLACE INTO photo_settings (key, value) VALUES ('role_holder', '801')")
        await db.commit()
        vote_msg = _Msg(4003)
        vote_msg.reactions = [_Reaction(NUMBER_EMOJIS[0], [SimpleNamespace(id=5, bot=True)])]
        self.channel.messages[4003] = vote_msg

        self.assertTrue(await cog.finish_vote("2026-12-21", datetime(2027, 1, 3, 23, 59, tzinfo=timezone.utc)))

        self.assertIn("No votes were cast", self.channel.sent[0].content)
        self.assertNotIn(self.guild.role, alice.roles)
        cur = await db.execute("SELECT winner_id, winner_name FROM photo_weeks WHERE week_start='2026-12-21'")
        row = await cur.fetchone()
        self.assertIsNone(row["winner_id"])
        cur = await db.execute("SELECT COUNT(*) AS n FROM photo_winners")
        self.assertEqual((await cur.fetchone())["n"], 0)

    async def test_close_only_runs_when_due(self):
        await self._add_entry("2026-12-21", 801, "Alice", "https://cdn/a.png")
        await self._insert_vote("2026-12-21", 4004, [
            {"entry_id": 1, "user_id": 801, "username": "Alice", "image_url": "https://cdn/a.png", "emoji": NUMBER_EMOJIS[0]},
        ])
        cog = self._cog([_Member(801, "Alice")])
        self.channel.messages[4004] = _Msg(4004)
        # Sunday of the voting week, before 23:59: still open.
        self.assertEqual(await cog.close_due_votes(datetime(2027, 1, 3, 12, 0, tzinfo=timezone.utc)), [])
        self.assertEqual(await cog.close_due_votes(datetime(2027, 1, 4, 0, 1, tzinfo=timezone.utc)), ["2026-12-21"])


if __name__ == "__main__":
    unittest.main()
