"""Member join/leave log tests.

Covers:
  * a join stores joined_at in SQLite and posts a quiet "Member Joined" embed
    (no mention, no ping) with display name, id, UTC time and account creation
  * a leave reads the join time from SQLite, so it survives a restart, and
    posts "Member Left" with the time in server
  * kick / ban are marked only with a matching audit log entry for that user
  * prune is marked only when the stored join is old enough for the prune
  * no audit entry -> "Left on their own"; audit error -> unknown, not plain
  * startup backfill stores current members and skips bots
  * another guild is ignored

Run:  cd ops-control-bot && python -m unittest tests.test_member_logs -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

_TMPDIR = tempfile.mkdtemp(prefix="ops_test_member_logs_")
os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")
os.environ["LOG_CHANNEL_ID"] = "555"
os.environ["DATABASE_PATH"] = os.path.join(_TMPDIR, "test.db")

import discord  # noqa: E402

from bot.cogs.member_logs import (  # noqa: E402
    AUDIT_UNAVAILABLE,
    PLAIN_LEAVE,
    MemberLogsCog,
)
from bot.database import close_db, get_db, init_db  # noqa: E402
from bot.services import discord_log  # noqa: E402

GUILD_ID = 1
LOG_CHANNEL_ID = 555
JOINED = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
CREATED = datetime(2024, 3, 5, 8, 30, tzinfo=timezone.utc)


class FakeAuditStream:
    def __init__(self, entries=None, error=None):
        self._entries = entries or []
        self._error = error

    def __aiter__(self):
        async def gen():
            if self._error is not None:
                raise self._error
            for entry in self._entries:
                yield entry

        return gen()


class FakeGuild:
    def __init__(self, members=None, audit_entries=None, audit_error=None):
        self.id = GUILD_ID
        self.members = members or []
        self.audit_entries = audit_entries or []
        self.audit_error = audit_error
        self.chunked = False

    def audit_logs(self, limit=25, after=None):
        return FakeAuditStream(self.audit_entries, self.audit_error)

    async def chunk(self):
        self.chunked = True


class FakeMember:
    def __init__(
        self,
        uid=101,
        name="sample_user",
        display_name="Sample Pilot",
        guild=None,
        joined_at=JOINED,
        created_at=CREATED,
        bot=False,
    ):
        self.id = uid
        self.name = name
        self.display_name = display_name
        self.guild = guild or FakeGuild()
        self.joined_at = joined_at
        self.created_at = created_at
        self.bot = bot

    def __str__(self):
        return self.display_name


def _audit_entry(action, created_at, target_id=None, actor_name="Mod Name", reason=None, extra=None):
    return SimpleNamespace(
        action=action,
        created_at=created_at,
        target_id=target_id,
        user=SimpleNamespace(display_name=actor_name, name=actor_name.lower()),
        reason=reason,
        extra=extra,
    )


class MemberLogsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        db = await get_db()
        await db.execute("DELETE FROM member_joins")
        await db.commit()
        discord_log._log_channel = None

        self.channel = mock.Mock(spec=discord.TextChannel)
        self.channel.id = LOG_CHANNEL_ID
        self.channel.name = "logs"
        self.channel.sent = []

        async def fake_send(content=None, *, embed=None, **kwargs):
            self.channel.sent.append({"content": content, "embed": embed, "kwargs": kwargs})
            return SimpleNamespace(id=9000 + len(self.channel.sent))

        self.channel.send = fake_send

        self.bot = mock.Mock()
        self.bot.get_channel = lambda cid: self.channel if cid == LOG_CHANNEL_ID else None
        self.cog = MemberLogsCog(self.bot)
        patcher = mock.patch("bot.cogs.member_logs.asyncio.sleep", new=mock.AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        await close_db()

    def _fields(self, embed):
        return {f.name: f.value for f in embed.fields}

    def _assert_quiet(self, sent):
        self.assertIsNone(sent["content"])
        self.assertEqual(sent["kwargs"].get("allowed_mentions"), None)
        embed = sent["embed"]
        text = (embed.title or "") + " " + " ".join(
            f"{f.name} {f.value}" for f in embed.fields
        )
        self.assertNotIn("<@", text)
        self.assertNotIn("@everyone", text)

    async def test_join_stores_time_and_posts_quiet_line(self):
        member = FakeMember()
        await self.cog.handle_join(member, JOINED)

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self._assert_quiet(sent)
        embed = sent["embed"]
        self.assertEqual(embed.title, "Member Joined")
        fields = self._fields(embed)
        self.assertEqual(fields["User"], "Sample Pilot (sample_user)")
        self.assertEqual(fields["User ID"], "101")
        self.assertEqual(fields["Joined"], "2026-12-20 10:00 UTC")
        self.assertEqual(fields["Account created"], "2024-03-05 08:30 UTC")

        db = await get_db()
        cur = await db.execute(
            "SELECT joined_at, left_at FROM member_joins WHERE guild_id=? AND user_id=?",
            (GUILD_ID, 101),
        )
        row = await cur.fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["joined_at"], JOINED.isoformat())
        self.assertIsNone(row["left_at"])

    async def test_leave_reads_join_from_db_after_restart(self):
        await self.cog.handle_join(FakeMember(), JOINED)
        # Simulate a restart: close and reopen the SQLite file.
        await close_db()
        await init_db()
        self.channel.sent.clear()

        left_at = JOINED + timedelta(days=3, hours=4, minutes=5)
        await self.cog.handle_leave(FakeMember(), left_at)

        self.assertEqual(len(self.channel.sent), 1)
        sent = self.channel.sent[0]
        self._assert_quiet(sent)
        embed = sent["embed"]
        self.assertEqual(embed.title, "Member Left")
        fields = self._fields(embed)
        self.assertEqual(fields["User"], "Sample Pilot (sample_user)")
        self.assertEqual(fields["User ID"], "101")
        self.assertEqual(fields["Left"], "2026-12-23 14:05 UTC")
        self.assertEqual(fields["Account created"], "2024-03-05 08:30 UTC")
        self.assertEqual(fields["Time in server"], "3 days 4 hours")
        self.assertEqual(fields["Type"], PLAIN_LEAVE)

        db = await get_db()
        cur = await db.execute(
            "SELECT left_at FROM member_joins WHERE guild_id=? AND user_id=?",
            (GUILD_ID, 101),
        )
        row = await cur.fetchone()
        self.assertEqual(row["left_at"], left_at.isoformat())

    async def test_kick_marked_from_audit_log(self):
        guild = FakeGuild(
            audit_entries=[
                _audit_entry(
                    discord.AuditLogAction.kick,
                    JOINED + timedelta(days=2),
                    target_id=101,
                    actor_name="Mod Name",
                    reason="spam",
                )
            ]
        )
        member = FakeMember(guild=guild)
        await self.cog.handle_join(member, JOINED)
        self.channel.sent.clear()
        left_at = JOINED + timedelta(days=2, seconds=3)
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Type"], "Kicked by Mod Name: spam")

    async def test_ban_marked_from_audit_log(self):
        left_at = JOINED + timedelta(days=5)
        guild = FakeGuild(
            audit_entries=[
                _audit_entry(
                    discord.AuditLogAction.ban,
                    left_at,
                    target_id=101,
                    actor_name="Admin One",
                )
            ]
        )
        member = FakeMember(guild=guild)
        await self.cog.handle_join(member, JOINED)
        self.channel.sent.clear()
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Type"], "Banned by Admin One")

    async def test_kick_for_other_user_is_plain_leave(self):
        left_at = JOINED + timedelta(days=1)
        guild = FakeGuild(
            audit_entries=[
                _audit_entry(discord.AuditLogAction.kick, left_at, target_id=999, reason="other")
            ]
        )
        member = FakeMember(guild=guild)
        await self.cog.handle_join(member, JOINED)
        self.channel.sent.clear()
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Type"], PLAIN_LEAVE)

    async def test_prune_marked_when_join_old_enough(self):
        left_at = JOINED + timedelta(days=30)
        guild = FakeGuild(
            audit_entries=[
                _audit_entry(
                    discord.AuditLogAction.member_prune,
                    left_at,
                    target_id=None,
                    extra=SimpleNamespace(delete_member_days="7"),
                )
            ]
        )
        member = FakeMember(guild=guild)
        await self.cog.handle_join(member, JOINED)
        self.channel.sent.clear()
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Type"], "Removed by member prune (7 days inactive)")

    async def test_prune_entry_ignored_when_join_too_new(self):
        left_at = JOINED + timedelta(days=2)
        guild = FakeGuild(
            audit_entries=[
                _audit_entry(
                    discord.AuditLogAction.member_prune,
                    left_at,
                    target_id=None,
                    extra=SimpleNamespace(delete_member_days="7"),
                )
            ]
        )
        member = FakeMember(guild=guild)
        await self.cog.handle_join(member, JOINED)
        self.channel.sent.clear()
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Type"], PLAIN_LEAVE)

    async def test_audit_error_is_unknown_not_plain_leave(self):
        left_at = JOINED + timedelta(days=1)
        guild = FakeGuild(audit_error=RuntimeError("audit unavailable"))
        member = FakeMember(guild=guild)
        await self.cog.handle_join(member, JOINED)
        self.channel.sent.clear()
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Type"], AUDIT_UNAVAILABLE)

    async def test_leave_without_join_record_uses_member_join_time(self):
        member = FakeMember(joined_at=JOINED)
        left_at = JOINED + timedelta(minutes=42)
        await self.cog.handle_leave(member, left_at)
        fields = self._fields(self.channel.sent[0]["embed"])
        self.assertEqual(fields["Time in server"], "42 minutes")
        self.assertEqual(fields["Type"], PLAIN_LEAVE)

    async def test_backfill_stores_members_and_skips_bots(self):
        older = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
        guild = FakeGuild(
            members=[
                FakeMember(uid=201, name="a", display_name="Alpha", joined_at=JOINED),
                FakeMember(uid=202, name="b", display_name="Bravo", joined_at=older),
                FakeMember(uid=203, name="botty", display_name="Botty", joined_at=JOINED, bot=True),
            ]
        )
        self.bot.get_guild = lambda gid: guild if gid == GUILD_ID else None
        stored = await self.cog.backfill_members()
        self.assertEqual(stored, 2)
        db = await get_db()
        cur = await db.execute("SELECT user_id, joined_at, left_at FROM member_joins ORDER BY user_id")
        rows = await cur.fetchall()
        self.assertEqual([r["user_id"] for r in rows], [201, 202])
        self.assertEqual(rows[0]["joined_at"], JOINED.isoformat())
        self.assertEqual(rows[1]["joined_at"], older.isoformat())
        self.assertIsNone(rows[0]["left_at"])

    async def test_other_guild_is_ignored(self):
        other = FakeGuild()
        other.id = 2
        member = FakeMember(guild=other)
        await self.cog.on_member_join(member)
        await self.cog.on_member_remove(member)
        self.assertEqual(len(self.channel.sent), 0)
        db = await get_db()
        cur = await db.execute("SELECT COUNT(*) AS n FROM member_joins")
        row = await cur.fetchone()
        self.assertEqual(row["n"], 0)


if __name__ == "__main__":
    unittest.main()
