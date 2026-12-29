"""Private-thread tickets: thread names, close-to-archive, stale auto-close."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

os.environ["DATABASE_PATH"] = os.path.join(tempfile.gettempdir(), "ops_control_round2_threads_test.db")
os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")

import discord  # noqa: E402

from bot.cogs import ticket_system  # noqa: E402
from bot.cogs.ticket_system import TicketActionView, close_stale_tickets  # noqa: E402
from bot.database import close_db, get_db, init_db, run_migrations  # noqa: E402
from bot.services.ticket_transcript import ticket_thread_name  # noqa: E402


class ThreadNameTests(unittest.TestCase):
    def test_member_and_short_subject(self):
        self.assertEqual(
            ticket_thread_name(42, "ExzoNom", "Black Box crash on load"),
            "ticket-42-exzonom-black-box-crash-on-load",
        )

    def test_no_subject(self):
        self.assertEqual(ticket_thread_name(7, "John Doe", ""), "ticket-7-john-doe")

    def test_subject_without_usable_chars(self):
        self.assertEqual(ticket_thread_name(8, "alice", "!!!"), "ticket-8-alice")

    def test_empty_username_falls_back_to_id(self):
        self.assertEqual(ticket_thread_name(9, "", "help me", 12345), "ticket-9-12345-help-me")

    def test_length_capped_at_100(self):
        name = ticket_thread_name(10, "a" * 80, "b" * 80)
        self.assertLessEqual(len(name), 100)
        self.assertTrue(name.startswith("ticket-10-"))


class _ThreadMock:
    """Small thread test double that passes isinstance checks where needed."""

    @staticmethod
    def make(thread_id: int = 500):
        thread = mock.Mock(spec=discord.Thread)
        thread.id = thread_id
        thread.name = "ticket-7-user101-cannot-connect"
        thread.archived = False
        thread.delete = mock.AsyncMock()
        thread.edit = mock.AsyncMock()
        thread.send = mock.AsyncMock()
        thread.history = mock.MagicMock()
        thread.guild = mock.Mock()
        thread.guild.id = 1
        thread.guild.get_member.return_value = None
        return thread


class ThreadCloseViewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        await run_migrations()
        db = await get_db()
        await db.execute("DELETE FROM tickets")
        await db.execute("DELETE FROM logs")
        await db.execute(
            "INSERT INTO tickets (id, user_id, username, category, priority, subject, description, status,"
            " created_at, updated_at, channel_id, is_thread) VALUES (?,?,?,?,?,?,?,?,?,?,?,1)",
            (7, 101, "user101", "support", "Normal", "Cannot connect", "desc", "open",
             "2026-01-01 10:00:00", "2026-01-01 10:00:00", 500),
        )
        await db.commit()

    async def asyncTearDown(self):
        await close_db()

    def _interaction(self, channel):
        closer = mock.Mock(spec=discord.Member)
        closer.id = 5
        closer.name = "mod"
        closer.display_name = "Moderator"
        closer.mention = "<@5>"
        closer.roles = []
        closer.guild_permissions = mock.Mock(administrator=True)
        interaction = mock.Mock()
        interaction.channel_id = channel.id
        interaction.channel = channel
        interaction.user = closer
        interaction.guild = channel.guild
        interaction.guild_id = 1
        interaction.client = mock.Mock()
        interaction.followup = mock.Mock()
        interaction.followup.send = mock.AsyncMock()
        return interaction

    async def test_thread_ticket_closes_locks_and_archives(self):
        thread = _ThreadMock.make()
        view = TicketActionView(ticket_num=7)
        interaction = self._interaction(thread)
        with mock.patch("bot.cogs.ticket_system.close_ticket_with_transcript",
                        new=mock.AsyncMock(return_value={"transcript_status": "delivered"})) as close_mock, \
             mock.patch("bot.cogs.ticket_system.log_ticket_closed", new=mock.AsyncMock()), \
             mock.patch("bot.cogs.ticket_system._disable_ticket_controls", new=mock.AsyncMock()):
            await view._close_with_reason(interaction, "Solved")

        close_mock.assert_awaited_once()
        thread.edit.assert_awaited_once()
        kwargs = thread.edit.await_args.kwargs
        self.assertTrue(kwargs.get("locked"))
        self.assertTrue(kwargs.get("archived"))
        thread.delete.assert_not_awaited()

    async def test_thread_ticket_kept_when_transcript_fails(self):
        thread = _ThreadMock.make()
        view = TicketActionView(ticket_num=7)
        interaction = self._interaction(thread)
        with mock.patch("bot.cogs.ticket_system.close_ticket_with_transcript",
                        new=mock.AsyncMock(return_value={"transcript_status": "failed", "error": "x"})), \
             mock.patch("bot.cogs.ticket_system.log_ticket_closed", new=mock.AsyncMock()), \
             mock.patch("bot.cogs.ticket_system._disable_ticket_controls", new=mock.AsyncMock()):
            await view._close_with_reason(interaction, "Solved")

        thread.edit.assert_not_awaited()
        thread.delete.assert_not_awaited()
        self.assertIn("preserved", interaction.followup.send.call_args_list[-1].args[0])


class TicketThreadPermissionTests(unittest.IsolatedAsyncioTestCase):
    """Members must be able to send and attach files in their private ticket thread."""

    async def asyncSetUp(self):
        await init_db()
        await run_migrations()
        self.patch_cfg = mock.patch.object(ticket_system, "config", mock.Mock(
            ticket_panel_channel_id=0,
            verify_member_role_id=1532769094011588850,
            owner_user_id=2,
            support_dispatch_role_id=0,
            moderator_role_id=0,
            ops_control_role_id=0,
        ))
        self.patch_cfg.start()

    async def asyncTearDown(self):
        self.patch_cfg.stop()
        await close_db()

    def _build(self):
        guild = mock.Mock()
        guild.id = 1
        guild.me = mock.Mock(id=999)
        guild.me.id = 999
        member_role = mock.Mock()
        member_role.id = 1532769094011588850
        guild.get_role = lambda rid: member_role if rid == 1532769094011588850 else None
        guild.members = []
        parent = mock.Mock(spec=discord.TextChannel)
        parent.id = 1522225886282121447
        parent.name = "submit-ticket"
        thread = mock.Mock(spec=discord.Thread)
        thread.id = 501
        thread.name = "ticket-8-creator-help"
        thread.add_user = mock.AsyncMock()
        thread.set_permissions = mock.AsyncMock()
        parent.create_thread = mock.AsyncMock(return_value=thread)
        creator = mock.Mock(spec=discord.Member)
        creator.id = 4242
        creator.bot = False
        interaction = mock.Mock()
        interaction.guild = guild
        interaction.channel = parent
        interaction.user = creator
        return interaction, parent, thread, creator, member_role

    async def test_new_thread_lets_creator_send_and_attach(self):
        interaction, parent, thread, creator, member_role = self._build()
        created = await ticket_system._create_ticket_thread(interaction, 8, "creator", "Help")
        self.assertIs(thread, created)
        parent.create_thread.assert_awaited_once()
        kwargs = parent.create_thread.await_args.kwargs
        self.assertEqual(discord.ChannelType.private_thread, kwargs["type"])
        thread.add_user.assert_any_await(creator)
        # Creator overwrite: view + send + attach + embed + react + history, on the thread only.
        by_target = {call.args[0]: call.kwargs for call in thread.set_permissions.await_args_list}
        self.assertIn(creator, by_target)
        creator_perms = by_target[creator]
        self.assertTrue(creator_perms["send_messages"])
        self.assertTrue(creator_perms["attach_files"])
        self.assertTrue(creator_perms["embed_links"])
        self.assertTrue(creator_perms["view_channel"])
        # Member role overwrite: send + attach, so any member added to the thread can write.
        self.assertIn(member_role, by_target)
        member_perms = by_target[member_role]
        self.assertTrue(member_perms["send_messages"])
        self.assertTrue(member_perms["attach_files"])
        self.assertNotIn("view_channel", member_perms)
        # The parent panel channel is never edited.
        parent.edit.assert_not_called()
        parent.set_permissions.assert_not_called()

    async def test_thread_permission_failure_still_returns_thread(self):
        interaction, parent, thread, creator, _ = self._build()
        thread.set_permissions = mock.AsyncMock(side_effect=discord.Forbidden(mock.Mock(status=403), "no"))
        created = await ticket_system._create_ticket_thread(interaction, 9, "creator", "Help")
        self.assertIs(thread, created)

    async def test_thread_overwrite_uses_http_when_set_permissions_missing(self):
        # discord.py 2.7.1 Thread has no set_permissions. The fallback must use
        # the channel permission overwrite endpoint on the thread id only.
        interaction, parent, thread, creator, member_role = self._build()
        del thread.set_permissions
        http = mock.Mock()
        http.edit_channel_permissions = mock.AsyncMock()
        thread._state = mock.Mock()
        thread._state.http = http
        created = await ticket_system._create_ticket_thread(interaction, 10, "creator", "Help")
        self.assertIs(thread, created)
        calls = http.edit_channel_permissions.await_args_list
        self.assertEqual(len(calls), 2)
        targets = {call.args[1]: call for call in calls}
        self.assertIn(creator.id, targets)
        self.assertIn(member_role.id, targets)
        creator_call = targets[creator.id]
        self.assertEqual(creator_call.args[0], thread.id)
        self.assertEqual(creator_call.args[4], 1)  # member overwrite
        self.assertEqual(targets[member_role.id].args[4], 0)  # role overwrite
        allow = discord.Permissions(creator_call.args[2])
        self.assertTrue(allow.send_messages)
        self.assertTrue(allow.attach_files)
        parent.edit.assert_not_called()
        parent.set_permissions.assert_not_called()


class StaleTicketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        await run_migrations()
        db = await get_db()
        await db.execute("DELETE FROM tickets")
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=8)).isoformat()
        fresh = (now - timedelta(days=2)).isoformat()
        for tid, uid, ch, last, is_thread in (
            (21, 301, 601, old, 1),    # stale thread -> auto-close
            (22, 302, 602, fresh, 1),  # thread with recent reply -> keep
            (23, 303, 603, old, 0),    # legacy channel row -> untouched
        ):
            await db.execute(
                "INSERT INTO tickets (id, user_id, username, category, priority, subject, description, status,"
                " created_at, updated_at, channel_id, is_thread, last_activity_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, uid, f"user{uid}", "support", "Normal", "Stale test", "desc", "open",
                 old, old, ch, is_thread, last),
            )
        await db.commit()

        self.stale_thread = _ThreadMock.make(601)
        self.fresh_thread = _ThreadMock.make(602)
        self.legacy_channel = mock.Mock(spec=discord.TextChannel)
        self.legacy_channel.id = 603
        self.bot = mock.Mock()
        self.bot.user = mock.Mock(id=999)
        self.bot.user.name = "OPS CONTROL"
        self.bot.user.display_name = "OPS CONTROL"
        self.bot.user.mention = "<@999>"
        channels = {601: self.stale_thread, 602: self.fresh_thread, 603: self.legacy_channel}
        self.bot.get_channel = lambda cid: channels.get(cid)

    async def asyncTearDown(self):
        await close_db()

    async def _run(self, transcript_result):
        with mock.patch.object(ticket_system, "close_ticket_with_transcript",
                               new=mock.AsyncMock(return_value=transcript_result)) as close_mock, \
             mock.patch.object(ticket_system, "log_event", new=mock.AsyncMock()):
            closed = await close_stale_tickets(self.bot, stale_days=7)
        return closed, close_mock

    async def test_stale_thread_gets_friendly_line_then_transcript_and_archive(self):
        closed, close_mock = await self._run({"transcript_status": "delivered"})
        self.assertEqual(closed, [21])
        # Friendly line posted once in the stale thread before the transcript.
        self.stale_thread.send.assert_awaited_once()
        line = self.stale_thread.send.await_args.args[0]
        self.assertIn("no reply for 7 days", line)
        close_mock.assert_awaited_once()
        _, kwargs = close_mock.await_args
        self.assertEqual(kwargs["ticket_id"], 21)
        self.assertEqual(kwargs["close_reason"], "Closed automatically after 7 days with no reply")
        self.assertTrue(self.stale_thread.edit.await_args.kwargs.get("locked"))
        self.assertTrue(self.stale_thread.edit.await_args.kwargs.get("archived"))
        # Fresh thread and legacy channel untouched.
        self.fresh_thread.send.assert_not_awaited()
        self.fresh_thread.edit.assert_not_awaited()
        self.legacy_channel.delete.assert_not_awaited()

    async def test_failed_transcript_keeps_the_thread(self):
        closed, _ = await self._run({"transcript_status": "failed", "error": "archive down"})
        self.assertEqual(closed, [])
        self.stale_thread.edit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
