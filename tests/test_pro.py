"""OPS ROOM Pro Discord access tests.

Covers the real role add/remove paths:
  * /pro redeem verifies a key through the admin-api and adds the Pro role
  * repeat redeem is idempotent (no duplicate add_roles call)
  * refunded / already-claimed / test-mode replies add no role
  * the Pro role is created only when the bot has Manage Roles; otherwise
    the owner instruction names the role and the permission
  * pending_actions 'pro_role' remove (refund / chargeback) removes the role
    through the dispatcher; add grants it; repeats are completed no-ops
  * the Pro-only channel is created with @everyone denied and Pro allowed
  * /pro status reflects the admin-api Pro state
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

_TMPDIR = tempfile.mkdtemp(prefix="ops_test_pro_")
os.environ["DISCORD_TOKEN"] = "test-token"
os.environ["GUILD_ID"] = "1"
os.environ["OWNER_USER_ID"] = "2"
os.environ["ARRIVALS_CHANNEL_ID"] = "3"
os.environ["PENDING_ACTION_MAX_ATTEMPTS"] = "3"
os.environ["PENDING_ACTION_POLL_SECONDS"] = "2"
os.environ["DATABASE_PATH"] = os.path.join(_TMPDIR, "test.db")
os.environ["ADMIN_API_TOKEN"] = "bot-test-token"

from bot.cogs.pro import ProCog  # noqa: E402
from bot.database import close_db, get_db, init_db  # noqa: E402
from bot.services import pending_actions as pa  # noqa: E402
from bot.services import pro as pro_service  # noqa: E402


def _cfg(**over):
    base = dict(
        guild_id=1,
        admin_api_base_url="https://admin.example.test",
        admin_api_token="bot-test-token",
        pro_role_id=0,
        pro_role_name="Pro",
        pro_channel_id=0,
        pro_channel_name="pro",
        pending_action_max_attempts=3,
        pending_action_poll_seconds=2,
    )
    base.update(over)
    return mock.Mock(**base)


class FakeRole:
    def __init__(self, rid: int, name: str):
        self.id = rid
        self.name = name


class FakePermissions:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class FakeOverwrite:
    def __init__(self, **kw):
        self.view_channel = kw.get("view_channel")
        self.send_messages = kw.get("send_messages")
        self.read_message_history = kw.get("read_message_history")


class FakeMember:
    def __init__(self, uid: int, roles=None):
        self.id = uid
        self.name = f"user{uid}"
        self.display_name = f"user{uid}"
        self.roles = list(roles or [])
        self.added: list = []
        self.removed: list = []

    async def add_roles(self, role, reason=None):
        self.added.append((role, reason))
        if role not in self.roles:
            self.roles.append(role)

    async def remove_roles(self, role, reason=None):
        self.removed.append((role, reason))
        if role in self.roles:
            self.roles.remove(role)


class FakeChannel:
    def __init__(self, cid: int, name: str, overwrites=None):
        self.id = cid
        self.name = name
        self.overwrites = dict(overwrites or {})
        self.permission_calls: list = []
        self.messages: list = []

    async def send(self, content=None, **kw):
        self.messages.append(content)
        return mock.Mock(id=9000 + len(self.messages))

    async def set_permissions(self, target, **kwargs):
        self.permission_calls.append((target, kwargs))
        self.overwrites[target] = FakeOverwrite(**kwargs)


class FakeGuild:
    def __init__(self, *, manage_roles=False, manage_channels=False):
        self.id = 1
        self.roles: list = []
        self.members: dict[int, FakeMember] = {}
        self.text_channels: list = []
        self.default_role = FakeRole(10, "@everyone")
        self.me = mock.Mock()
        self.me.guild_permissions = FakePermissions(
            manage_roles=manage_roles, manage_channels=manage_channels
        )
        self.created_roles: list = []
        self.created_channels: list = []
        self._next_role_id = 900

    def get_role(self, role_id: int):
        for role in self.roles:
            if role.id == role_id:
                return role
        return None

    def get_member(self, uid: int):
        return self.members.get(uid)

    async def fetch_member(self, uid: int):
        member = self.members.get(uid)
        if member is None:
            raise ValueError("not found")
        return member

    def get_channel(self, cid: int):
        for ch in self.text_channels:
            if ch.id == cid:
                return ch
        return None

    async def create_role(self, *, name, colour=None, hoist=False, mentionable=False, reason=None):
        self._next_role_id += 1
        role = FakeRole(self._next_role_id, name)
        role.colour = colour
        role.hoist = hoist
        role.mentionable = mentionable
        self.roles.append(role)
        self.created_roles.append(role)
        return role

    async def create_text_channel(self, name, *, overwrites=None, reason=None):
        channel = FakeChannel(800 + len(self.created_channels) + 1, name, overwrites)
        self.text_channels.append(channel)
        self.created_channels.append(channel)
        return channel


class FakeBot:
    def __init__(self, guild=None):
        self.guild = guild or FakeGuild()
        self.channels: dict[int, object] = {}

    def get_guild(self, gid: int):
        return self.guild if gid == 1 else None

    def get_channel(self, cid: int):
        return self.channels.get(cid) or self.guild.get_channel(cid)


class FakeResponse:
    def __init__(self):
        self.deferred = None
        self.messages: list = []

    async def defer(self, ephemeral=False):
        self.deferred = {"ephemeral": ephemeral}


class FakeFollowup:
    def __init__(self):
        self.messages: list = []

    async def send(self, content=None, *, ephemeral=False, **kw):
        self.messages.append({"content": content, "ephemeral": ephemeral})


class FakeInteraction:
    def __init__(self, uid: int, guild: FakeGuild, member: FakeMember | None = None):
        self.user = member or FakeMember(uid)
        self.guild = guild
        self.response = FakeResponse()
        self.followup = FakeFollowup()


KEY = "OR-ABCD-EFGH-JKLM-NPQR"
OTHER_KEY = "OR-ZXCV-BNML-KJHG-FDSA"


class ProRedeemTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cfg = _cfg()
        self.patches = [
            mock.patch.object(pro_service, "config", self.cfg),
            mock.patch("bot.cogs.pro.config", self.cfg),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def _cog(self, guild):
        bot = FakeBot(guild)
        return bot, ProCog(bot)

    async def test_redeem_adds_pro_role_once(self):
        guild = FakeGuild(manage_roles=True)
        role = FakeRole(500, "Pro")
        guild.roles.append(role)
        member = FakeMember(42)
        guild.members[42] = member
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild, member)

        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": True, "granted": True})
        ) as api:
            await cog.handle_redeem(inter, KEY.lower())

        api.assert_awaited_once_with(42, KEY)
        self.assertIn(role, member.roles)
        self.assertEqual(len(member.added), 1)
        self.assertTrue(inter.response.deferred["ephemeral"])
        self.assertTrue(inter.followup.messages[-1]["ephemeral"])
        self.assertIn("Pro is active", inter.followup.messages[-1]["content"])
        self.assertNotIn(KEY, inter.followup.messages[-1]["content"])

        # Second redeem of the same key: no duplicate add_roles.
        inter2 = FakeInteraction(42, guild, member)
        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": True, "granted": True, "already": True})
        ):
            await cog.handle_redeem(inter2, KEY)
        self.assertEqual(len(member.added), 1)
        self.assertEqual(sum(1 for r in member.roles if r is role), 1)

    async def test_redeem_rejections_add_no_role(self):
        guild = FakeGuild(manage_roles=True)
        role = FakeRole(500, "Pro")
        guild.roles.append(role)
        member = FakeMember(42)
        guild.members[42] = member
        bot, cog = self._cog(guild)
        cases = {
            "revoked": "refunded or charged back",
            "already_claimed": "already linked",
            "test_mode": "not a completed live purchase",
            "not_paid": "not a completed live purchase",
            "not_found": "not found",
            "not_fulfilled": "not paid yet",
            "verify_unavailable": "Could not verify",
        }
        for error, expected in cases.items():
            inter = FakeInteraction(42, guild, member)
            with mock.patch.object(
                pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": False, "error": error})
            ):
                await cog.handle_redeem(inter, KEY)
            self.assertEqual(member.roles, [], error)
            self.assertEqual(member.added, [], error)
            self.assertIn(expected, inter.followup.messages[-1]["content"], error)

    async def test_redeem_accepts_seven_group_key(self):
        guild = FakeGuild(manage_roles=True)
        member = FakeMember(42)
        guild.members[42] = member
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild, member)
        new_key = "OR-CKAG-A7KA-ZQZQ-CZMX-1R77-BA93-9NV8"
        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": True, "already": False})
        ) as api:
            await cog.handle_redeem(inter, new_key.lower())
        api.assert_awaited_once()
        self.assertEqual(api.await_args.args[1], new_key)
        self.assertNotIn("does not look like", inter.followup.messages[-1]["content"])

    async def test_redeem_bad_key_shape_never_calls_server(self):
        guild = FakeGuild()
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild)
        with mock.patch.object(pro_service, "redeem_key", mock.AsyncMock()) as api:
            await cog.handle_redeem(inter, "not-a-key")
        api.assert_not_awaited()
        self.assertIn("does not look like", inter.followup.messages[-1]["content"])

    async def test_redeem_creates_role_when_bot_has_manage_roles(self):
        guild = FakeGuild(manage_roles=True)
        member = FakeMember(42)
        guild.members[42] = member
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild, member)
        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": True, "granted": True})
        ):
            await cog.handle_redeem(inter, KEY)
        self.assertEqual(len(guild.created_roles), 1)
        created = guild.created_roles[0]
        self.assertEqual(created.name, "Pro")
        self.assertTrue(created.hoist)
        self.assertTrue(created.mentionable)
        self.assertIn(created, member.roles)

    async def test_redeem_without_manage_roles_tells_owner_exactly_what_to_create(self):
        guild = FakeGuild(manage_roles=False)
        member = FakeMember(42)
        guild.members[42] = member
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild, member)
        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": True, "granted": True})
        ):
            await cog.handle_redeem(inter, KEY)
        self.assertEqual(guild.created_roles, [])
        self.assertEqual(member.roles, [])
        self.assertIn("linked to your account", inter.followup.messages[-1]["content"])

        with self.assertRaises(pro_service.ProRoleSetupError) as ctx:
            await pro_service.apply_pro_role(bot, 42, True)
        text = str(ctx.exception)
        self.assertIn('"Pro"', text)
        self.assertIn("Manage Roles", text)

    async def test_redeem_api_failure_adds_no_role(self):
        guild = FakeGuild(manage_roles=True)
        guild.roles.append(FakeRole(500, "Pro"))
        member = FakeMember(42)
        guild.members[42] = member
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild, member)
        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(side_effect=pro_service.ProApiError("down"))
        ):
            await cog.handle_redeem(inter, KEY)
        self.assertEqual(member.roles, [])
        self.assertIn("Could not reach", inter.followup.messages[-1]["content"])

    async def test_redeem_member_not_in_guild(self):
        guild = FakeGuild(manage_roles=True)
        guild.roles.append(FakeRole(500, "Pro"))
        bot, cog = self._cog(guild)
        inter = FakeInteraction(42, guild)  # not in guild.members
        with mock.patch.object(
            pro_service, "redeem_key", mock.AsyncMock(return_value={"ok": True, "granted": True})
        ):
            await cog.handle_redeem(inter, KEY)
        self.assertIn("Join the Discord server", inter.followup.messages[-1]["content"])

    async def test_status_replies_pro_and_not_pro(self):
        guild = FakeGuild()
        role = FakeRole(500, "Pro")
        guild.roles.append(role)
        member = FakeMember(42, roles=[role])
        guild.members[42] = member
        bot, cog = self._cog(guild)

        inter = FakeInteraction(42, guild, member)
        with mock.patch.object(
            pro_service, "fetch_status", mock.AsyncMock(return_value={"ok": True, "pro": True, "since": 1750000000})
        ):
            await cog.handle_status(inter)
        text = inter.followup.messages[-1]["content"]
        self.assertIn("You are Pro since", text)
        self.assertIn("You have the Pro role", text)
        self.assertTrue(inter.followup.messages[-1]["ephemeral"])

        plain = FakeMember(43)
        guild.members[43] = plain
        inter2 = FakeInteraction(43, guild, plain)
        with mock.patch.object(
            pro_service, "fetch_status", mock.AsyncMock(return_value={"ok": True, "pro": False})
        ):
            await cog.handle_status(inter2)
        text2 = inter2.followup.messages[-1]["content"]
        self.assertIn("You are not Pro", text2)
        self.assertIn("https://opsroom.live/pro", text2)

        inter3 = FakeInteraction(43, guild, plain)
        with mock.patch.object(
            pro_service, "fetch_status", mock.AsyncMock(side_effect=pro_service.ProApiError("down"))
        ):
            await cog.handle_status(inter3)
        self.assertIn("unavailable", inter3.followup.messages[-1]["content"])

    async def test_pro_channel_created_with_pro_only_overwrites(self):
        guild = FakeGuild(manage_roles=True, manage_channels=True)
        role = FakeRole(500, "Pro")
        guild.roles.append(role)
        bot, _ = self._cog(guild)
        channel = await pro_service.ensure_pro_channel(bot)
        self.assertIsNotNone(channel)
        self.assertEqual(channel.name, "pro")
        self.assertFalse(channel.overwrites[guild.default_role].view_channel)
        self.assertTrue(channel.overwrites[role].view_channel)
        self.assertTrue(channel.overwrites[role].send_messages)

    async def test_pro_channel_not_created_without_permission(self):
        guild = FakeGuild(manage_roles=True, manage_channels=False)
        guild.roles.append(FakeRole(500, "Pro"))
        bot, _ = self._cog(guild)
        with self.assertLogs("ops_control.services.pro", level="WARNING") as logs:
            channel = await pro_service.ensure_pro_channel(bot)
        self.assertIsNone(channel)
        self.assertEqual(guild.created_channels, [])
        self.assertIn("pro", "\n".join(logs.output))

    async def test_existing_pro_channel_overwrites_are_fixed(self):
        guild = FakeGuild(manage_channels=True)
        role = FakeRole(500, "Pro")
        guild.roles.append(role)
        channel = FakeChannel(77, "pro", overwrites={})  # anyone can see it
        guild.text_channels.append(channel)
        bot, _ = self._cog(guild)
        same = await pro_service.ensure_pro_channel(bot)
        self.assertIs(same, channel)
        self.assertFalse(channel.overwrites[guild.default_role].view_channel)
        self.assertTrue(channel.overwrites[role].view_channel)
        self.assertEqual(guild.created_channels, [])


class ProPendingActionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cfg = _cfg()
        self.patch = mock.patch.object(pro_service, "config", self.cfg)
        self.patch.start()
        db = await get_db()
        await init_db()
        await db.execute("DELETE FROM pending_actions")
        await db.execute("DELETE FROM sqlite_sequence WHERE name = 'pending_actions'")
        await db.commit()
        self.guild = FakeGuild(manage_roles=True)
        self.role = FakeRole(500, "Pro")
        self.guild.roles.append(self.role)
        self.member = FakeMember(42)
        self.guild.members[42] = self.member
        self.bot = FakeBot(self.guild)

    async def asyncTearDown(self):
        await close_db()
        self.patch.stop()

    async def _insert(self, payload: dict) -> int:
        db = await get_db()
        cur = await db.execute(
            "INSERT INTO pending_actions (action_type, payload_json, status, created_at) VALUES ('pro_role', ?, 'pending', ?)",
            (json.dumps(payload), "2026-01-01T00:00:00"),
        )
        await db.commit()
        return cur.lastrowid

    async def _row(self, action_id: int):
        db = await get_db()
        cur = await db.execute(
            "SELECT status, result_json, error FROM pending_actions WHERE id = ?", (action_id,)
        )
        return await cur.fetchone()

    async def test_refund_remove_action_removes_pro_role(self):
        self.member.roles = [self.role]  # buyer holds Pro
        aid = await self._insert({"discord_id": 42, "action": "remove", "reason": "refunded"})
        count = await pa.process_pending_actions(self.bot)
        self.assertEqual(count, 1)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        self.assertNotIn(self.role, self.member.roles)
        self.assertEqual(len(self.member.removed), 1)
        self.assertEqual(self.member.removed[0][0], self.role)
        self.assertTrue(json.loads(row["result_json"])["changed"])

        # A repeated remove is a completed no-op, not a retry loop.
        aid2 = await self._insert({"discord_id": 42, "action": "remove"})
        await pa.process_pending_actions(self.bot)
        row2 = await self._row(aid2)
        self.assertEqual(row2["status"], "completed")
        self.assertFalse(json.loads(row2["result_json"])["changed"])
        self.assertEqual(len(self.member.removed), 1)

    async def test_add_action_adds_pro_role(self):
        aid = await self._insert({"discord_id": 42, "action": "add", "reason": "dispute won"})
        await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        self.assertIn(self.role, self.member.roles)
        self.assertEqual(len(self.member.added), 1)

    async def test_remove_for_member_who_left_is_completed_skip(self):
        self.guild.members.pop(42)
        aid = await self._insert({"discord_id": 42, "action": "remove"})
        await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(json.loads(row["result_json"])["skipped"], "not_in_guild")

    async def test_remove_fails_visibly_when_role_cannot_be_managed(self):
        self.member.roles = [self.role]
        self.guild.me.guild_permissions.manage_roles = False

        # Simulate discord.Forbidden from remove_roles.
        import discord

        async def forbidden(role, reason=None):
            raise discord.Forbidden(mock.Mock(status=403), "Missing Permissions")

        self.member.remove_roles = forbidden
        aid = await self._insert({"discord_id": 42, "action": "remove"})
        for _ in range(3):
            await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "failed")
        self.assertIn("Pro", row["error"])
        self.assertIn("Manage Roles", row["error"])
        self.assertIn(self.role, self.member.roles)


class ProStartupListenerTests(unittest.IsolatedAsyncioTestCase):
    """The startup setup must be a registered Cog listener, or it never runs."""

    async def test_on_ready_is_registered_and_runs_role_and_channel_setup(self):
        names = [name for name, _ in ProCog.__cog_listeners__]
        self.assertIn("on_ready", names)

        guild = FakeGuild(manage_roles=False, manage_channels=False)
        bot = FakeBot(guild)
        cog = ProCog(bot)
        with mock.patch.object(pro_service, "config", _cfg()), self.assertLogs(
            "ops_control.cogs.pro", level="WARNING"
        ) as logs:
            await cog.on_ready()
        joined = "\n".join(logs.output)
        self.assertIn("Pro role not ready", joined)
        self.assertIn("Pro", joined)
        self.assertIn("Manage Roles", joined)
        # second ready event is a no-op
        await cog.on_ready()


class ProMessageTests(unittest.IsolatedAsyncioTestCase):
    """Pro channel welcome once, and one short career rank-up line."""

    async def asyncSetUp(self):
        self.cfg = _cfg(
            pro_channel_id=77,
            career_ladder_channel_id=88,
            career_ladder_channel_name="career-ladder",
            airline_logo_dir="",
        )
        self.patch = mock.patch.object(pro_service, "config", self.cfg)
        self.patch.start()
        self._old_interval = pro_service.PRO_POST_MIN_INTERVAL_SECONDS
        pro_service.PRO_POST_MIN_INTERVAL_SECONDS = 0
        pro_service._post_lock = None
        pro_service._last_post_at = 0.0
        db = await get_db()
        await init_db()
        await db.execute("DELETE FROM pending_actions")
        await db.execute("DELETE FROM sqlite_sequence WHERE name = 'pending_actions'")
        await db.execute("DROP TABLE IF EXISTS pro_welcomes")
        await db.execute("DROP TABLE IF EXISTS career_public")
        await db.commit()
        self.guild = FakeGuild(manage_roles=True)
        self.role = FakeRole(500, "Pro")
        self.guild.roles.append(self.role)
        self.member = FakeMember(42)
        self.guild.members[42] = self.member
        self.channel = FakeChannel(77, "pro")
        self.guild.text_channels.append(self.channel)
        self.career_channel = FakeChannel(88, "career-ladder")
        self.guild.text_channels.append(self.career_channel)
        self.bot = FakeBot(self.guild)

    async def asyncTearDown(self):
        await close_db()
        pro_service.PRO_POST_MIN_INTERVAL_SECONDS = self._old_interval
        pro_service._post_lock = None
        pro_service._last_post_at = 0.0
        self.patch.stop()

    async def _insert(self, payload: dict) -> int:
        action_type = (
            "career_rank"
            if any(k in payload for k in ("from_rank", "to_rank", "profiles"))
            else "pro_role"
        )
        db = await get_db()
        cur = await db.execute(
            "INSERT INTO pending_actions (action_type, payload_json, status, created_at) VALUES (?, ?, 'pending', ?)",
            (action_type, json.dumps(payload), "2026-01-01T00:00:00"),
        )
        await db.commit()
        return cur.lastrowid

    async def _row(self, action_id: int):
        db = await get_db()
        cur = await db.execute(
            "SELECT status, result_json, error FROM pending_actions WHERE id = ?", (action_id,)
        )
        return await cur.fetchone()

    async def test_pro_welcome_posts_once_when_role_granted(self):
        aid = await self._insert({"discord_id": 42, "action": "add"})
        await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(self.channel.messages, ["Welcome to Pro, <@42>."])

        # A repeated add is a no-op and must not post a second welcome.
        aid2 = await self._insert({"discord_id": 42, "action": "add"})
        await pa.process_pending_actions(self.bot)
        row2 = await self._row(aid2)
        self.assertEqual(row2["status"], "completed")
        self.assertEqual(self.channel.messages, ["Welcome to Pro, <@42>."])

        # Removing and granting again also does not double the welcome.
        await self._insert({"discord_id": 42, "action": "remove"})
        await pa.process_pending_actions(self.bot)
        await self._insert({"discord_id": 42, "action": "add"})
        await pa.process_pending_actions(self.bot)
        self.assertEqual(self.channel.messages, ["Welcome to Pro, <@42>."])

    async def test_career_rank_up_posts_in_career_ladder_not_pro(self):
        aid = await self._insert({
            "discord_id": 42, "from_rank": "cadet", "to_rank": "first_officer",
            "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.62,
        })
        await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        # Pro channel: no rank-up post. Career ladder: the approved two lines.
        self.assertEqual(self.channel.messages, [])
        self.assertEqual(
            self.career_channel.messages,
            [
                "<@42> just made First Officer at Lufthansa.\n"
                "Second Officer is behind you. Senior First Officer is next, so keep logging your flights in OPS ROOM."
            ],
        )

        aid2 = await self._insert({
            "discord_id": 42, "from_rank": "first_officer", "to_rank": "captain",
            "airline": "Lufthansa", "airline_code": "DLH", "progress": 0.1,
        })
        await pa.process_pending_actions(self.bot)
        row2 = await self._row(aid2)
        self.assertEqual(row2["status"], "completed")
        self.assertEqual(len(self.career_channel.messages), 2)
        self.assertEqual(
            self.career_channel.messages[-1],
            "<@42> just made Captain at Lufthansa.\n"
            "Senior First Officer is behind you. Training Captain is next, so keep logging your flights in OPS ROOM.",
        )

    async def test_career_rank_lower_profile_is_completed_without_posting(self):
        await self._insert({
            "discord_id": 42, "to_rank": "captain", "airline": "Lufthansa", "airline_code": "DLH",
        })
        await pa.process_pending_actions(self.bot)
        self.assertEqual(len(self.career_channel.messages), 1)
        aid = await self._insert({
            "discord_id": 42,
            "profiles": [{"rank_id": "cadet", "airline": "British Airways", "airline_code": "BAW"}],
        })
        await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(len(self.career_channel.messages), 1)
        self.assertEqual(self.channel.messages, [])

    async def test_career_rank_unknown_rank_fails_without_posting(self):
        aid = await self._insert(
            {"discord_id": 42, "to_rank": "wizard", "airline": "Lufthansa"}
        )
        for _ in range(3):
            await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "failed")
        self.assertIn("no known career rank", row["error"])
        self.assertEqual(self.career_channel.messages, [])
        self.assertEqual(self.channel.messages, [])

    async def test_pro_channel_posts_are_spaced_out_in_a_burst(self):
        pro_service.PRO_POST_MIN_INTERVAL_SECONDS = 0.05
        pro_service._post_lock = None
        pro_service._last_post_at = 0.0
        started = __import__("time").monotonic()
        for i in range(3):
            await pro_service._pro_send(self.channel, f"msg {i}")
        elapsed = __import__("time").monotonic() - started
        self.assertEqual(self.channel.messages, ["msg 0", "msg 1", "msg 2"])
        self.assertGreaterEqual(elapsed, 0.09)

    async def test_missing_pro_channel_skips_welcome_but_keeps_role(self):
        self.guild.text_channels = []
        aid = await self._insert({"discord_id": 42, "action": "add"})
        await pa.process_pending_actions(self.bot)
        row = await self._row(aid)
        self.assertEqual(row["status"], "completed")
        self.assertIn(self.role, self.member.roles)
        self.assertEqual(self.channel.messages, [])


if __name__ == "__main__":
    unittest.main()
