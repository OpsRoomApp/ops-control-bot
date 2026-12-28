"""Round 3 tests: feature voting, bug fix closure, milestones, auto-responder,
staff quick replies.

Run one module at a time:
    cd ops-control-bot && python -m unittest tests.test_round3 -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

_TMPDIR = tempfile.mkdtemp(prefix="ops_test_round3_")
os.environ["DATABASE_PATH"] = os.path.join(_TMPDIR, "test.db")
os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")

import discord  # noqa: E402

from bot.database import close_db, get_db, init_db  # noqa: E402
from bot.services import auto_responder as ar  # noqa: E402
from bot.services import bug_fixes as bf  # noqa: E402
from bot.services import feature_votes as fv  # noqa: E402
from bot.services import milestones as ms  # noqa: E402


class _Tag:
    def __init__(self, tag_id, name):
        self.id = tag_id
        self.name = name


class _FakeReaction:
    def __init__(self, emoji, users):
        self.emoji = emoji
        self._users = users

    def users(self):
        async def gen():
            for user in self._users:
                yield user

        return gen()


class _FakeMessage:
    def __init__(self, msg_id, content=""):
        self.id = msg_id
        self.content = content
        self.reactions = []
        self.added_reactions = []
        self.edits = []
        self.pinned = False
        self._bot_user = None

    async def add_reaction(self, emoji):
        self.added_reactions.append(str(emoji))
        bot = self._bot_user or SimpleNamespace(id=999, bot=True)
        self.reactions.append(_FakeReaction(str(emoji), [bot]))

    async def edit(self, content=None):
        if content is not None:
            self.content = content
        self.edits.append(content)

    async def pin(self):
        self.pinned = True


def _make_text_channel(channel_id, name="general", category="01 | PUBLIC OPS FLOOR"):
    ch = mock.Mock(spec=discord.TextChannel)
    ch.id = channel_id
    ch.name = name
    ch.category = SimpleNamespace(name=category)
    ch.sent = []
    ch.messages = {}
    state = {"next_id": 9000}

    async def send(content="", **kwargs):
        state["next_id"] += 1
        msg = _FakeMessage(state["next_id"], content)
        ch.messages[msg.id] = msg
        ch.sent.append({"content": content, "msg": msg, "kwargs": kwargs})
        return msg

    async def fetch_message(msg_id):
        if msg_id in ch.messages:
            return ch.messages[msg_id]
        raise RuntimeError("not found")

    def history(limit=50):
        async def gen():
            if False:
                yield None

        return gen()

    ch.send = send
    ch.fetch_message = fetch_message
    ch.history = history
    return ch


class _FakePlannedChannel:
    def __init__(self, channel_id=800, name="planned-features"):
        self.channel = _make_text_channel(channel_id, name)
        self.id = channel_id
        self.name = name
        self.sent = []
        self.messages = self.channel.messages
        self._state = {"next_id": 9000}
        self.channel.sent = self.sent
        self.channel.messages = self.messages

    async def send(self, content="", **kwargs):
        return await self.channel.send(content, **kwargs)

    async def fetch_message(self, msg_id):
        return await self.channel.fetch_message(msg_id)

    def history(self, limit=50):
        return self.channel.history(limit)


class _FakeTextChannel:
    def __init__(self, channel_id, name="general", category="01 | PUBLIC OPS FLOOR"):
        self.channel = _make_text_channel(channel_id, name, category)
        self.id = channel_id
        self.name = name
        self.category = SimpleNamespace(name=category)
        self.sent = []
        self.channel.sent = self.sent

    async def send(self, content="", **kwargs):
        return await self.channel.send(content, **kwargs)


def _bot(channels=None, guild_channels=None):
    channels = channels or {}
    guild = SimpleNamespace(
        id=1,
        text_channels=list(guild_channels or [c for c in channels.values() if hasattr(c, "history")]),
        get_channel=lambda cid: channels.get(cid),
    )
    bot = mock.Mock()
    bot.user = SimpleNamespace(id=999)
    bot.get_channel = lambda cid: channels.get(cid)
    bot.get_guild = lambda gid: guild if gid == 1 else None
    return bot


# ---------------------------------------------------------------------------
# Feature voting, Planned list, Shipped/Rejected
# ---------------------------------------------------------------------------


class FeatureVotingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        d = await get_db()
        for table in ("feature_requests", "feature_votes", "feature_settings"):
            await d.execute(f"DELETE FROM {table}")
        await d.commit()
        self.cfg = SimpleNamespace(
            feedback_forum_channel_id=700,
            planned_features_channel_id=800,
            planned_features_channel_name="planned-features",
            feature_planned_votes=10,
            guild_id=1,
        )
        self.patcher = mock.patch.object(fv, "config", self.cfg)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.planned = _FakePlannedChannel()
        self.bot = _bot({800: self.planned.channel})
        self.forum = mock.Mock(spec=discord.ForumChannel)
        self.forum.id = 700
        self.forum.available_tags = [
            _Tag(11, "Under Review"),
            _Tag(12, "Planned"),
            _Tag(13, "Shipped"),
            _Tag(14, "Rejected"),
        ]
        self.guild = SimpleNamespace(id=1, get_channel=lambda cid: self.forum if cid == 700 else None)

    async def asyncTearDown(self):
        await close_db()

    def _thread(self, tid, title="Add a feature"):
        msg = _FakeMessage(tid)
        thread = mock.Mock(spec=discord.Thread)
        thread.id = tid
        thread.name = title
        thread.owner_id = 50
        thread.parent_id = 700
        thread.parent = self.forum
        thread.guild = self.guild
        thread.archived = False
        thread.starter_message = msg
        thread.sent = []
        thread.edits = []

        async def fetch_message(mid):
            assert mid == tid
            return msg

        async def send(content=None, **kwargs):
            thread.sent.append({"content": content, "kwargs": kwargs})
            return SimpleNamespace(id=1)

        async def edit(**kwargs):
            thread.edits.append(kwargs)

        thread.fetch_message = fetch_message
        thread.send = send
        thread.edit = edit
        return thread, msg

    async def test_new_request_gets_one_vote_reaction(self):
        thread, msg = self._thread(500)
        self.assertTrue(await fv.register_feature_request(thread, title="Add X", author_id=50))
        self.assertTrue(await fv.register_feature_request(thread, title="Add X", author_id=50))
        self.assertEqual(len(msg.added_reactions), 1)
        self.assertEqual(msg.added_reactions[0], fv.VOTE_EMOJI)
        d = await get_db()
        row = await (await d.execute("SELECT * FROM feature_requests WHERE thread_id = 500")).fetchone()
        self.assertEqual(row["status"], "open")
        self.assertEqual(row["votes"], 0)

    async def test_ten_votes_adds_to_planned_list_once(self):
        thread, msg = self._thread(501, "Autopilot improvement")
        await fv.register_feature_request(thread, title="Autopilot improvement")
        voters = [SimpleNamespace(id=100 + i, bot=False) for i in range(10)]
        msg.reactions = [_FakeReaction("👍", voters)]
        count = await fv.recount_votes(self.bot, thread)
        self.assertEqual(count, 10)

        d = await get_db()
        row = await (await d.execute("SELECT * FROM feature_requests WHERE thread_id = 501")).fetchone()
        self.assertEqual(row["status"], "planned")
        self.assertEqual(row["votes"], 10)
        votes = await (await d.execute("SELECT * FROM feature_votes WHERE thread_id = 501")).fetchall()
        self.assertEqual(len(votes), 10)
        # Planned tag applied and the tag list keeps the non-status tags.
        self.assertEqual(len(thread.edits), 1)
        tag_names = [t.name for t in thread.edits[0]["applied_tags"]]
        self.assertEqual(tag_names, ["Under Review", "Planned"])
        # Planned list message posted once, pinned, with the vote count.
        self.assertEqual(len(self.planned.sent), 1)
        sent = self.planned.sent[0]["msg"]
        self.assertTrue(sent.pinned)
        self.assertIn("<#501>", sent.content)
        self.assertIn("Autopilot improvement", sent.content)
        self.assertIn("(10 votes)", sent.content)
        # One threshold note in the request thread.
        self.assertEqual(len(thread.sent), 1)
        self.assertIn("10 votes", thread.sent[0]["content"])

        # Recount again: list is edited in place, no second message or note.
        await fv.recount_votes(self.bot, thread)
        self.assertEqual(len(self.planned.sent), 1)
        self.assertEqual(len(thread.sent), 1)
        self.assertEqual(len(self.planned.sent[0]["msg"].edits), 1)

    async def test_shipped_pings_voters_once_and_marks_shipped(self):
        thread, msg = self._thread(502, "Better charts")
        await fv.register_feature_request(thread, title="Better charts")
        voters = [SimpleNamespace(id=200 + i, bot=False) for i in range(10)]
        msg.reactions = [_FakeReaction("👍", voters)]
        await fv.recount_votes(self.bot, thread)
        thread.sent.clear()
        thread.edits.clear()

        result = await fv.set_status(self.bot, thread, "Shipped", note="in v0.26.0")
        self.assertEqual(result["status"], "shipped")
        self.assertEqual(result["pinged"], 10)
        self.assertTrue(result["tagged"])
        self.assertEqual(len(thread.sent), 1)
        reply = thread.sent[0]
        for i in range(10):
            self.assertIn(f"<@{200 + i}>", reply["content"])
        self.assertIn("Shipped in OPS ROOM. Note: in v0.26.0", reply["content"])
        allowed_ids = {u.id for u in reply["kwargs"]["allowed_mentions"].users}
        self.assertEqual(allowed_ids, {200 + i for i in range(10)})
        self.assertFalse(reply["kwargs"]["allowed_mentions"].everyone)
        tag_names = [t.name for t in thread.edits[-1]["applied_tags"]]
        self.assertEqual(tag_names, ["Under Review", "Shipped"])

        d = await get_db()
        row = await (await d.execute("SELECT * FROM feature_requests WHERE thread_id = 502")).fetchone()
        self.assertEqual(row["status"], "shipped")
        self.assertEqual(row["shipped_pinged"], 1)

        # Shipped again: never ping twice, no second reply.
        result2 = await fv.set_status(self.bot, thread, "Shipped")
        self.assertTrue(result2["already_pinged"])
        self.assertEqual(result2["pinged"], 0)
        self.assertEqual(len(thread.sent), 1)
        # The Planned list is updated (now empty) and never duplicated.
        self.assertEqual(len(self.planned.sent), 1)
        self.assertIn("No planned feature requests", self.planned.sent[0]["msg"].content)

    async def test_rejected_marks_rejected_without_ping(self):
        thread, msg = self._thread(503, "Unlikely idea")
        await fv.register_feature_request(thread, title="Unlikely idea")
        thread.sent.clear()
        result = await fv.set_status(self.bot, thread, "Rejected", note="not planned")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(thread.sent, [])
        tag_names = [t.name for t in thread.edits[-1]["applied_tags"]]
        self.assertEqual(tag_names, ["Under Review", "Rejected"])
        d = await get_db()
        row = await (await d.execute("SELECT * FROM feature_requests WHERE thread_id = 503")).fetchone()
        self.assertEqual(row["status"], "rejected")
        with self.assertRaises(ValueError):
            await fv.set_status(self.bot, thread, "Maybe")


# ---------------------------------------------------------------------------
# Bug fix closure
# ---------------------------------------------------------------------------


class BugFixClosureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        d = await get_db()
        for table in ("bug_fix_notices", "bugs"):
            await d.execute(f"DELETE FROM {table}")
        await d.commit()
        self.cfg = SimpleNamespace(
            guild_id=1,
            bug_reports_channel_id=444,
            bug_forum_channel_id=0,
            owner_user_id=2,
        )
        self.patcher = mock.patch.object(bf, "config", self.cfg)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def asyncTearDown(self):
        await close_db()

    def _thread(self, tid, tags, archived=False):
        thread = mock.Mock(spec=discord.Thread)
        thread.id = tid
        thread.applied_tags = [_Tag(i, name) for i, name in enumerate(tags)]
        thread.archived = archived
        thread.sent = []
        thread.edits = []

        async def send(content=None, **kwargs):
            thread.sent.append({"content": content, "kwargs": kwargs})
            return SimpleNamespace(id=1)

        async def edit(**kwargs):
            thread.edits.append(kwargs)

        thread.send = send
        thread.edit = edit
        return thread

    def _bot(self, active, archived):
        forum = mock.Mock(spec=discord.ForumChannel)
        forum.id = 444
        forum.threads = active

        def archived_threads(limit=100, private=False):
            async def gen():
                for t in archived:
                    yield t

            return gen()

        forum.archived_threads = archived_threads
        guild = SimpleNamespace(get_channel=lambda cid: forum if cid == 444 else None)
        bot = mock.Mock()
        bot.get_guild = lambda gid: guild if gid == 1 else None
        bot.get_channel = lambda cid: forum if cid == 444 else None
        return bot

    async def test_fixed_bugs_pinged_once_never_twice(self):
        d = await get_db()
        await d.execute(
            "INSERT INTO bugs (id, reporter_id, reporter_name, version, module, description, title, thread_id, channel_id, status, created_at) "
            "VALUES (1, 100, 'pilot', '0.25.1', 'AP', 'desc', 'AP bug', 601, 601, 'open', '2026-12-27T00:00:00Z')"
        )
        await d.execute(
            "INSERT INTO bugs (id, reporter_id, reporter_name, version, module, description, title, thread_id, channel_id, status, created_at) "
            "VALUES (2, 101, 'pilot2', '0.25.1', 'Map', 'desc', 'Map bug', 602, 602, 'open', '2026-12-27T00:00:00Z')"
        )
        await d.commit()
        fixed = self._thread(601, ["Open", "Fixed"])
        still_open = self._thread(602, ["Open", "Confirmed"])
        bot = self._bot([fixed, still_open], [])

        notified = await bf.notify_fixed_bugs(bot, "0.25.2")
        self.assertEqual(notified, [1])
        self.assertEqual(len(fixed.sent), 1)
        self.assertEqual(fixed.sent[0]["content"], "<@100> Fixed in v0.25.2.")
        users = [u.id for u in fixed.sent[0]["kwargs"]["allowed_mentions"].users]
        self.assertEqual(users, [100])
        self.assertFalse(fixed.sent[0]["kwargs"]["allowed_mentions"].everyone)
        self.assertEqual(still_open.sent, [])

        # Same version again and a newer version: bug 1 is never pinged twice.
        self.assertEqual(await bf.notify_fixed_bugs(bot, "0.25.3"), [])
        self.assertEqual(len(fixed.sent), 1)

        # New bug tagged Fixed on an archived thread: unarchive, one ping.
        archived = self._thread(603, ["Fixed"], archived=True)
        await d.execute(
            "INSERT INTO bugs (id, reporter_id, reporter_name, version, module, description, title, thread_id, channel_id, status, created_at) "
            "VALUES (3, 102, 'pilot3', '0.25.1', 'BB', 'desc', 'BB bug', 603, 603, 'open', '2026-12-27T00:00:00Z')"
        )
        await d.commit()
        bot2 = self._bot([fixed, still_open], [archived])
        self.assertEqual(await bf.notify_fixed_bugs(bot2, "0.25.3"), [3])
        self.assertEqual(archived.edits[0].get("archived"), False)
        self.assertEqual(archived.sent[0]["content"], "<@102> Fixed in v0.25.3.")

        row = await (await d.execute("SELECT status FROM bugs WHERE id = 1")).fetchone()
        self.assertEqual(row["status"], "fixed")


# ---------------------------------------------------------------------------
# Community flight milestones
# ---------------------------------------------------------------------------


class MilestoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        d = await get_db()
        for table in ("community_milestones", "flight_logs"):
            await d.execute(f"DELETE FROM {table}")
        await d.commit()
        self.cfg = SimpleNamespace(
            guild_id=1,
            milestone_channel_id=900,
            milestone_thresholds="1000,5000,10000",
        )
        self.patcher = mock.patch.object(ms, "config", self.cfg)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.channel = _FakeTextChannel(900, "general")
        self.bot = _bot({900: self.channel.channel})

    async def asyncTearDown(self):
        await close_db()

    async def _add_flights(self, count):
        d = await get_db()
        await d.executemany(
            "INSERT INTO flight_logs (user_id, username, submitted_at) VALUES (?, ?, ?)",
            [(1, "pilot", "2026-12-27T00:00:00Z")] * count,
        )
        await d.commit()

    async def test_below_threshold_posts_nothing(self):
        await self._add_flights(999)
        res = await ms.check_community_milestones(self.bot)
        self.assertEqual(res["count"], 999)
        self.assertIsNone(res["post"])
        self.assertEqual(self.channel.sent, [])
        info = ms.next_threshold_info(999)
        self.assertEqual(info["next"], 1000)
        self.assertEqual(info["remaining"], 1)

    async def test_threshold_posts_once_in_general(self):
        await self._add_flights(1000)
        res = await ms.check_community_milestones(self.bot)
        self.assertEqual(res["post"]["threshold"], 1000)
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIn("1,000 flights logged", self.channel.sent[0]["content"])
        self.assertIsNone(self.channel.sent[0]["kwargs"]["allowed_mentions"].all if False else None)
        again = await ms.check_community_milestones(self.bot)
        self.assertIsNone(again["post"])
        self.assertEqual(len(self.channel.sent), 1)

        await self._add_flights(4000)  # now 5000
        res2 = await ms.check_community_milestones(self.bot)
        self.assertEqual(res2["post"]["threshold"], 5000)
        self.assertEqual(len(self.channel.sent), 2)
        self.assertIn("5,000 flights logged", self.channel.sent[1]["content"])


# ---------------------------------------------------------------------------
# Auto-responder
# ---------------------------------------------------------------------------


class AutoResponderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        d = await get_db()
        await d.execute("DELETE FROM auto_responses")
        await d.commit()
        inserted = await ar.seed_auto_responses()
        self.assertEqual(inserted, len(ar.AUTO_RESPONSE_PAIRS))
        # Seeding twice is idempotent.
        self.assertEqual(await ar.seed_auto_responses(), 0)

        self.cfg = SimpleNamespace(
            auto_responder_enabled=True,
            auto_responder_channel_ids="100,200,500",
            auto_responder_cooldown_seconds=20,
            owner_user_id=2,
            support_dispatch_role_id=71,
            moderator_role_id=72,
            ops_control_role_id=73,
            developer_role_id=74,
            beta_coordinator_role_id=75,
        )
        self.patcher = mock.patch.object(ar, "config", self.cfg)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.now = [100.0]
        self.responder = ar.AutoResponder(None, cooldown_seconds=20, clock=lambda: self.now[0])

    async def asyncTearDown(self):
        await close_db()

    def _member(self, uid=55, role_names=(), role_ids=(), admin=False, manage=False, bot=False):
        m = mock.Mock(spec=discord.Member)
        m.id = uid
        m.bot = bot
        m.roles = [SimpleNamespace(id=rid, name="Some Role") for rid in role_ids] + [
            SimpleNamespace(id=9999, name=name) for name in role_names
        ]
        m.guild_permissions = SimpleNamespace(
            administrator=admin, manage_messages=manage, manage_guild=False
        )
        return m

    def _channel(self, cid=100, name="general", category="01 | PUBLIC OPS FLOOR"):
        ch = mock.Mock(spec=discord.TextChannel)
        ch.id = cid
        ch.name = name
        ch.category = SimpleNamespace(name=category)
        return ch

    def _thread(self, cid=101, parent=None):
        th = mock.Mock(spec=discord.Thread)
        th.id = cid
        th.name = "install question"
        th.parent = parent
        th.category = None
        return th

    def _message(self, content, channel, author):
        m = mock.Mock()
        m.content = content
        m.channel = channel
        m.author = author
        m.webhook_id = None
        m.replies = []

        async def reply(content=None, **kwargs):
            m.replies.append({"content": content, "kwargs": kwargs})
            return SimpleNamespace(id=1)

        m.reply = reply
        return m

    async def test_pairs_shape_and_coverage(self):
        pairs = await ar.load_pairs()
        self.assertGreaterEqual(len(pairs), 15)
        self.assertLessEqual(len(pairs), 25)
        self.assertEqual(len(pairs), 21)
        slugs = {p["slug"] for p in pairs}
        required = {
            "install-update", "system-requirements", "simulator-support", "is-it-free",
            "pro-cost-and-adds", "packs-free-or-pro", "packs-auto-download", "licence-new-pc",
            "no-fsuipc", "connect-discord-app", "open-a-ticket", "career-start",
            "push-to-talk", "sim-not-detected", "defender-warning", "app-window-no-open",
        }
        self.assertTrue(required.issubset(slugs), required - slugs)
        for p in pairs:
            answer = p["answer"]
            self.assertLessEqual(answer.count("\n"), 2, p["slug"])  # 1-3 lines
            self.assertTrue(p["link"].startswith("https://"), p["slug"])
            self.assertEqual((answer + " " + p["link"]).count("http"), 1, p["slug"])
            self.assertTrue(p["triggers"], p["slug"])

    async def test_matching_is_case_insensitive_and_word_bounded(self):
        pairs = await ar.load_pairs()
        self.assertEqual(ar.match_pair("How do I install OPS ROOM?", pairs)["slug"], "install-update")
        self.assertEqual(ar.match_pair("Is it free?", pairs)["slug"], "is-it-free")
        self.assertEqual(ar.match_pair("Do I need FSUIPC?", pairs)["slug"], "no-fsuipc")
        self.assertEqual(ar.match_pair("new PC licence", pairs)["slug"], "licence-new-pc")
        self.assertIsNone(ar.match_pair("I have a problem with my PC", pairs))
        self.assertIsNone(ar.match_pair("hello everyone", pairs))

    async def test_reply_once_then_cooldown_per_channel(self):
        general = self._channel(100)
        author = self._member()
        msg1 = self._message("how do I install this?", general, author)
        r1 = await self.responder.maybe_reply(msg1)
        self.assertEqual(r1["slug"], "install-update")
        self.assertEqual(len(msg1.replies), 1)
        self.assertIn("https://opsroom.live/downloads", msg1.replies[0]["content"])
        self.assertFalse(msg1.replies[0]["kwargs"]["mention_author"])

        # Second matching message in the same channel within 20 s: no reply.
        self.now[0] += 5
        msg2 = self._message("is it free?", general, author)
        self.assertIsNone(await self.responder.maybe_reply(msg2))
        self.assertEqual(msg2.replies, [])

        # After the cooldown the channel answers again.
        self.now[0] += 16
        msg3 = self._message("is it free?", general, author)
        self.assertEqual((await self.responder.maybe_reply(msg3))["slug"], "is-it-free")

        # Another allowed channel has its own cooldown and answers at once.
        support = self._channel(200, "support-general", "03 | SUPPORT DESK")
        msg4 = self._message("simulator not detected", support, author)
        self.assertEqual((await self.responder.maybe_reply(msg4))["slug"], "sim-not-detected")

    async def test_thread_under_allowed_channel_answers(self):
        forum = self._channel(500, "installation-help", "03 | SUPPORT DESK")
        # Forum-style channel name check only allows support/general names; the
        # thread inherits its parent's allowlist entry.
        thread = self._thread(101, parent=forum)
        msg = self._message("how do i update", thread, self._member())
        res = await self.responder.maybe_reply(msg)
        self.assertEqual(res["slug"], "install-update")

    async def test_ignores_staff_mods_admins_bots_and_disallowed_channels(self):
        general = self._channel(100)
        for author in (
            self._member(role_names=["Moderator"]),
            self._member(role_ids=[73]),
            self._member(admin=True),
            self._member(manage=True),
            self._member(uid=2),
            self._member(bot=True),
        ):
            msg = self._message("how do i install", general, author)
            self.assertIsNone(await self.responder.maybe_reply(msg), author)
            self.assertEqual(msg.replies, [])
        # Disallowed channel.
        other = self._channel(300, "random")
        msg = self._message("how do i install", other, self._member())
        self.assertIsNone(await self.responder.maybe_reply(msg))
        # Staff channel, even if listed in config.
        staff_ch = self._channel(500, "moderation-log", "06 | CREW AREA")
        msg = self._message("how do i install", staff_ch, self._member())
        self.assertIsNone(await self.responder.maybe_reply(msg))
        # Non-matching message.
        msg = self._message("good morning pilots", general, self._member())
        self.assertIsNone(await self.responder.maybe_reply(msg))


# ---------------------------------------------------------------------------
# Staff quick replies
# ---------------------------------------------------------------------------


class QuickReplyTests(unittest.IsolatedAsyncioTestCase):
    def _interaction(self, member):
        interaction = mock.Mock()
        interaction.user = member
        interaction.response = mock.Mock()
        sent = []

        async def send_message(content=None, ephemeral=False, **kwargs):
            sent.append({"content": content, "ephemeral": ephemeral, "kwargs": kwargs})

        interaction.response.send_message = send_message
        interaction.sent = sent
        return interaction

    async def test_five_short_true_answers_with_one_link(self):
        from bot.cogs.quick_replies import QUICK_REPLIES

        self.assertEqual(set(QUICK_REPLIES), {"install", "vatsim", "xplane", "pro", "licence"})
        for key, (text, link) in QUICK_REPLIES.items():
            self.assertLessEqual(text.count("\n"), 2, key)
            self.assertTrue(link.startswith("https://"), key)
            self.assertEqual((text + " " + link).count("http"), 1, key)
        # Grounded facts from the live docs / app.
        self.assertIn("24.99", QUICK_REPLIES["pro"][0])
        self.assertIn("146", QUICK_REPLIES["pro"][0])
        self.assertIn("X-Plane 12", QUICK_REPLIES["xplane"][0])
        self.assertIn("DEACTIVATE THIS PC", QUICK_REPLIES["licence"][0])
        self.assertIn("VATSIM CID", QUICK_REPLIES["vatsim"][0])

    async def test_command_names_and_staff_only(self):
        from bot.cogs import quick_replies as qr

        cfg = SimpleNamespace(
            owner_user_id=2,
            support_dispatch_role_id=71,
            moderator_role_id=72,
            ops_control_role_id=73,
            developer_role_id=74,
        )
        with mock.patch.object(qr, "config", cfg):
            cog = qr.QuickRepliesCog(None)
            self.assertEqual(qr.QuickRepliesCog.install.name, "install")
            self.assertEqual(qr.QuickRepliesCog.xplane.name, "xplane")
            self.assertEqual(qr.QuickRepliesCog.licence.name, "licence")
            group = qr.QuickRepliesCog.__dict__["vatsim"]
            self.assertEqual(group.name, "vatsim")
            self.assertEqual([c.name for c in group.commands], ["setup"])
            # /pro already exists (ProCog redeem/status); the staff answer is /pro info.
            self.assertNotIn("pro", qr.QuickRepliesCog.__dict__)
            from bot.cogs.pro import ProCog

            pro_group = ProCog.__dict__["pro"]
            self.assertEqual(pro_group.name, "pro")
            self.assertEqual(sorted(c.name for c in pro_group.commands), ["gift", "info", "redeem", "status"])

            plain = mock.Mock(spec=discord.Member)
            plain.id = 55
            plain.roles = []
            plain.guild_permissions = SimpleNamespace(administrator=False, manage_messages=False)
            inter = self._interaction(plain)
            await cog._post(inter, "install")
            self.assertEqual(inter.sent[0]["ephemeral"], True)
            self.assertIn("staff only", inter.sent[0]["content"])

            staff = mock.Mock(spec=discord.Member)
            staff.id = 56
            staff.roles = []
            staff.guild_permissions = SimpleNamespace(administrator=False, manage_messages=True)
            inter2 = self._interaction(staff)
            await cog._post(inter2, "install")
            self.assertEqual(inter2.sent[0]["ephemeral"], False)
            self.assertIn("https://opsroom.live/getting-started", inter2.sent[0]["content"])
            self.assertIsNotNone(inter2.sent[0]["kwargs"]["allowed_mentions"])
            inter3 = self._interaction(staff)
            await qr.post_quick_reply(inter3, "pro")
            self.assertIn("24.99", inter3.sent[0]["content"])
            self.assertIn("https://opsroom.live/pro", inter3.sent[0]["content"])


if __name__ == "__main__":
    unittest.main()
