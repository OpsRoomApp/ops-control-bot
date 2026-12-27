"""Bug report notification routing tests.

The bug channel is a forum (#bugs): a new report must open a thread there.
A text channel is still supported as a plain message.

Run:  cd ops-control-bot && python -m unittest tests.test_bug_notify -v
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")
os.environ["BUG_REPORTS_CHANNEL_ID"] = "444"
os.environ["BUG_FORUM_CHANNEL_ID"] = "555"

import discord  # noqa: E402

from bot.cogs import ticket_system as ts  # noqa: E402

FORUM_ID = 444
TEXT_ID = 555


def _channel(spec, channel_id):
    ch = mock.Mock(spec=spec)
    ch.id = channel_id
    ch.sent = []
    ch.threads = []

    async def send(**kwargs):
        ch.sent.append(kwargs)
        return mock.Mock(id=1)

    async def create_thread(**kwargs):
        ch.threads.append(kwargs)
        return mock.Mock(id=2)

    ch.send = send
    ch.create_thread = create_thread
    return ch


class FakeGuild:
    def __init__(self, channels):
        self.id = 1
        self._channels = {c.id: c for c in channels}

    def get_channel(self, cid):
        return self._channels.get(cid)


class BugNotifyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.forum = _channel(discord.ForumChannel, FORUM_ID)
        self.text = _channel(discord.TextChannel, TEXT_ID)
        ts.BUG_REPORTS_CHANNEL = FORUM_ID
        cfg = mock.Mock(owner_user_id=2, bug_forum_channel_id=FORUM_ID)
        patcher = mock.patch.object(ts, "config", new=cfg)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_forum_bug_channel_creates_thread(self):
        guild = FakeGuild([self.forum])
        ok = await ts._notify_bug_report(
            guild,
            ticket_num=7,
            bug_db_id=11,
            reporter_mention="<@100>",
            title="Autopilot turns off",
            description="On approach",
            version="0.25.1",
            module="Flight Planner",
        )
        self.assertTrue(ok)
        self.assertEqual(len(self.forum.sent), 0)
        self.assertEqual(len(self.forum.threads), 1)
        thread = self.forum.threads[0]
        self.assertEqual(thread["name"], "Bug #7: Autopilot turns off")
        self.assertEqual(thread["embed"].title, "New Bug Report")
        self.assertIsInstance(thread["view"], ts.EscalateToSupportView)
        field_names = [f.name for f in thread["embed"].fields]
        self.assertEqual(
            field_names,
            ["Reporter", "Bug ID", "Ticket", "Title", "Description", "Version", "Module"],
        )

    async def test_text_bug_channel_still_posts_message(self):
        ts.BUG_REPORTS_CHANNEL = TEXT_ID
        guild = FakeGuild([self.text])
        ok = await ts._notify_bug_report(
            guild,
            ticket_num=8,
            bug_db_id=12,
            reporter_mention="<@100>",
            title="Crash on load",
            description="Startup",
            version="0.25.1",
            module="Black Box",
        )
        self.assertTrue(ok)
        self.assertEqual(len(self.text.sent), 1)
        self.assertEqual(self.text.sent[0]["embed"].title, "New Bug Report")

    async def test_missing_channel_returns_false(self):
        ok = await ts._notify_bug_report(
            FakeGuild([]),
            ticket_num=9,
            bug_db_id=13,
            reporter_mention="<@100>",
            title="x",
            description="y",
            version="0.25.1",
            module="z",
        )
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
