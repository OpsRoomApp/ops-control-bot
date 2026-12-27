"""Bug report notification routing tests (round 3).

The bug channel is a public forum (#bugs): a new report must open a public
thread there with the Open tag, mentioning the reporter, owner and developer
role. A text channel is still supported as a plain message fallback.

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


class _Tag:
    def __init__(self, tag_id, name):
        self.id = tag_id
        self.name = name


def _channel(spec, channel_id, tags=None):
    ch = mock.Mock(spec=spec)
    ch.id = channel_id
    ch.sent = []
    ch.threads = []
    ch.available_tags = list(tags or [])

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
        self.open_tag = _Tag(91, "Open")
        self.forum = _channel(
            discord.ForumChannel,
            FORUM_ID,
            tags=[self.open_tag, _Tag(92, "Confirmed"), _Tag(93, "Fixed"), _Tag(94, "Duplicate")],
        )
        self.text = _channel(discord.TextChannel, TEXT_ID)
        ts.BUG_REPORTS_CHANNEL = FORUM_ID
        cfg = mock.Mock(owner_user_id=2, bug_forum_channel_id=FORUM_ID, developer_role_id=77)
        patcher = mock.patch.object(ts, "config", new=cfg)
        patcher.start()
        self.addCleanup(patcher.stop)
        dev_patcher = mock.patch.object(ts, "DEVELOPER_ROLE", new=77)
        dev_patcher.start()
        self.addCleanup(dev_patcher.stop)

    async def test_forum_bug_channel_creates_public_thread_with_open_tag(self):
        guild = FakeGuild([self.forum])
        thread_id = await ts._notify_bug_report(
            guild,
            ticket_num=7,
            bug_db_id=11,
            reporter_mention="<@100>",
            reporter_id=100,
            title="Autopilot turns off",
            description="On approach",
            version="0.25.1",
            module="Flight Planner",
            steps="Load a flight and engage AP",
        )
        self.assertEqual(thread_id, 2)
        self.assertEqual(len(self.forum.sent), 0)
        self.assertEqual(len(self.forum.threads), 1)
        thread = self.forum.threads[0]
        self.assertEqual(thread["name"], "Bug #7: Autopilot turns off")
        self.assertEqual(thread["embed"].title, "New Bug Report")
        self.assertIsInstance(thread["view"], ts.EscalateToSupportView)
        # Forum post is public and carries the Open tag.
        self.assertEqual(thread["applied_tags"], [self.open_tag])
        content = thread["content"]
        self.assertIn("<@100>", content)
        self.assertIn("<@2>", content)
        self.assertIn("<@&77>", content)
        allowed_users = [u.id for u in thread["allowed_mentions"].users]
        self.assertIn(100, allowed_users)
        self.assertIn(2, allowed_users)
        self.assertFalse(thread["allowed_mentions"].everyone)
        field_names = [f.name for f in thread["embed"].fields]
        self.assertEqual(
            field_names,
            ["Reporter", "Bug ID", "Ticket", "Title", "Description", "Steps to Reproduce", "Version", "Module"],
        )

    async def test_forum_without_open_tag_still_posts(self):
        self.forum.available_tags = []
        thread_id = await ts._notify_bug_report(
            FakeGuild([self.forum]),
            ticket_num=17,
            bug_db_id=21,
            reporter_mention="<@100>",
            title="No tag yet",
            description="x",
            version="0.25.1",
            module="M",
        )
        self.assertEqual(thread_id, 2)
        self.assertNotIn("applied_tags", self.forum.threads[0])

    async def test_text_bug_channel_still_posts_message(self):
        ts.BUG_REPORTS_CHANNEL = TEXT_ID
        guild = FakeGuild([self.text])
        msg_id = await ts._notify_bug_report(
            guild,
            ticket_num=8,
            bug_db_id=12,
            reporter_mention="<@100>",
            title="Crash on load",
            description="Startup",
            version="0.25.1",
            module="Black Box",
        )
        self.assertEqual(msg_id, 1)
        self.assertEqual(len(self.text.sent), 1)
        self.assertEqual(self.text.sent[0]["embed"].title, "New Bug Report")

    async def test_missing_channel_returns_none(self):
        result = await ts._notify_bug_report(
            FakeGuild([]),
            ticket_num=9,
            bug_db_id=13,
            reporter_mention="<@100>",
            title="x",
            description="y",
            version="0.25.1",
            module="z",
        )
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
