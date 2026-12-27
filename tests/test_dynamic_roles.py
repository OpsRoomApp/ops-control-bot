"""Dynamic roles: Now Flying, Butter, Streamer and the flight-event hooks."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

os.environ["DATABASE_PATH"] = os.path.join(tempfile.gettempdir(), "ops_control_dynroles_test.db")
os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")

import discord  # noqa: E402

from bot.database import close_db, get_db, init_db  # noqa: E402
from bot.services import community as community_service  # noqa: E402
from bot.services import dynamic_roles as dr  # noqa: E402

NOW_FLYING = 9001
BUTTER = 9002
STREAMER = 9003


class _Role:
    def __init__(self, rid, name):
        self.id = rid
        self.name = name


class _Member:
    def __init__(self, uid, roles):
        self.id = uid
        self.roles = list(roles)
        self.added = []
        self.removed = []
        self.guild = None
        self.bot = False

    async def add_roles(self, *roles, reason=None):
        for role in roles:
            if role not in self.roles:
                self.roles.append(role)
            self.added.append((role.id, reason))

    async def remove_roles(self, *roles, reason=None):
        for role in roles:
            self.roles = [r for r in self.roles if r.id != role.id]
            self.removed.append((role.id, reason))


class _Guild:
    def __init__(self, members, roles):
        self.id = 1
        self._members = {m.id: m for m in members}
        self._roles = {r.id: r for r in roles}
        for member in members:
            member.guild = self
        self.members = list(members)

    def get_member(self, uid):
        return self._members.get(int(uid))

    async def fetch_member(self, uid):
        member = self._members.get(int(uid))
        if member is None:
            raise discord.NotFound(mock.Mock(status=404), "not found")
        return member

    def get_role(self, rid):
        return self._roles.get(int(rid))


class _Bot:
    def __init__(self, guild):
        self._guild = guild
        self.guilds = [guild]

    def get_guild(self, gid):
        return self._guild if int(gid) == self._guild.id else None


_CONFIG = SimpleNamespace(
    guild_id=1,
    now_flying_role_id=NOW_FLYING,
    butter_role_id=BUTTER,
    butter_max_fpm=100,
    streamer_role_id=STREAMER,
    community_enabled=True,
    flights_channel_id=555,
)


class ButterRuleTests(unittest.TestCase):
    def test_soft_real_landing_earns_butter(self):
        self.assertTrue(dr.butter_earned(-85))
        self.assertTrue(dr.butter_earned(-1))
        self.assertTrue(dr.butter_earned(-99.4))

    def test_hard_or_invalid_landing_does_not(self):
        self.assertFalse(dr.butter_earned(-100))
        self.assertFalse(dr.butter_earned(-450))
        self.assertFalse(dr.butter_earned(0))
        self.assertFalse(dr.butter_earned(25))
        self.assertFalse(dr.butter_earned(None))
        self.assertFalse(dr.butter_earned("bad"))
        self.assertFalse(dr.butter_earned(float("nan")))

    def test_threshold_is_configurable(self):
        self.assertTrue(dr.butter_earned(-60, max_fpm=80))
        self.assertFalse(dr.butter_earned(-90, max_fpm=80))


class StreamActivityTests(unittest.TestCase):
    def test_streaming_activity_detected(self):
        self.assertTrue(dr.is_streaming([discord.Streaming(name="Flight", url="https://twitch.tv/x")]))

    def test_other_activities_are_not_streaming(self):
        self.assertFalse(dr.is_streaming([discord.Game(name="MSFS")]))
        self.assertFalse(dr.is_streaming([]))
        self.assertFalse(dr.is_streaming(None))


class NowFlyingAndButterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        self.addAsyncCleanup(close_db)
        db = await get_db()
        await db.execute("DELETE FROM auto_roles")
        await db.commit()
        self.role_nf = _Role(NOW_FLYING, "Now Flying")
        self.role_butter = _Role(BUTTER, "Butter")
        self.role_streamer = _Role(STREAMER, "Streamer")
        self.member = _Member(501, [])
        self.guild = _Guild([self.member], [self.role_nf, self.role_butter, self.role_streamer])
        self.bot = _Bot(self.guild)
        self.patcher = mock.patch.object(dr, "config", _CONFIG)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def test_now_flying_added_once_after_takeoff_and_removed_after_landing(self):
        self.assertTrue(await dr.apply_now_flying(self.bot, 501, True))
        self.assertIn(self.role_nf, self.member.roles)
        # Second call must not add it again.
        self.assertFalse(await dr.apply_now_flying(self.bot, 501, True))
        self.assertEqual(len(self.member.added), 1)
        self.assertTrue(await dr.apply_now_flying(self.bot, 501, False))
        self.assertNotIn(self.role_nf, self.member.roles)
        self.assertEqual(len(self.member.removed), 1)

    async def test_unknown_member_is_ignored(self):
        self.assertFalse(await dr.apply_now_flying(self.bot, 0, True))
        self.assertFalse(await dr.apply_now_flying(self.bot, 999999, True))

    async def test_butter_assigned_for_soft_landing_and_kept(self):
        self.assertTrue(await dr.apply_butter_if_earned(self.bot, {"discord_id": 501, "landing_rate_fpm": -72}))
        self.assertIn(self.role_butter, self.member.roles)
        # Kept: a second landing does not remove it.
        await dr.apply_butter_if_earned(self.bot, {"discord_id": 501, "landing_rate_fpm": -260})
        self.assertIn(self.role_butter, self.member.roles)
        # And no duplicate add.
        self.assertEqual(len(self.member.added), 1)

    async def test_butter_not_assigned_for_hard_landing_or_missing_rate(self):
        self.assertFalse(await dr.apply_butter_if_earned(self.bot, {"discord_id": 501, "landing_rate_fpm": -180}))
        self.assertFalse(await dr.apply_butter_if_earned(self.bot, {"discord_id": 501}))
        self.assertNotIn(self.role_butter, self.member.roles)


class StreamerPresenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        self.addAsyncCleanup(close_db)
        db = await get_db()
        await db.execute("DELETE FROM auto_roles")
        await db.commit()
        self.role_streamer = _Role(STREAMER, "Streamer")
        self.member = _Member(601, [])
        self.guild = _Guild([self.member], [self.role_streamer])
        self.patcher = mock.patch.object(dr, "config", _CONFIG)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def test_streamer_added_while_streaming_and_removed_when_stopped(self):
        self.assertEqual(await dr.set_streamer_role(self.member, True), "added")
        self.assertIn(self.role_streamer, self.member.roles)
        # Already has it while still streaming: no duplicate add.
        self.assertIsNone(await dr.set_streamer_role(self.member, True))
        self.assertEqual(len(self.member.added), 1)
        self.assertEqual(await dr.set_streamer_role(self.member, False), "removed")
        self.assertNotIn(self.role_streamer, self.member.roles)

    async def test_manual_streamer_role_is_not_removed(self):
        self.member.roles.append(self.role_streamer)  # picked in #choose-roles
        self.assertIsNone(await dr.set_streamer_role(self.member, False))
        self.assertIn(self.role_streamer, self.member.roles)
        self.assertEqual(self.member.removed, [])


class FlightEventHookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await init_db()
        self.addAsyncCleanup(close_db)
        db = await get_db()
        await db.execute("DELETE FROM community_flights")
        await db.execute("DELETE FROM flight_logs")
        await db.commit()
        self.bot = mock.Mock()
        self.channel = mock.Mock()
        self.channel.id = 555
        self.channel.send = mock.AsyncMock()

    async def _dispatch(self, event_type, **extra):
        payload = {
            "event_type": event_type,
            "flight_id": f"f-{event_type}",
            "discord_id": 701,
            "callsign": "OPS1",
            "origin": "EGLL",
            "destination": "EHAM",
            **extra,
        }
        with mock.patch.object(community_service, "config", _CONFIG), \
             mock.patch.object(community_service, "_already_posted", new=mock.AsyncMock(return_value=False)), \
             mock.patch.object(community_service, "_record_event", new=mock.AsyncMock()), \
             mock.patch.object(community_service, "_mirror_flight_log", new=mock.AsyncMock(return_value=1)), \
             mock.patch.object(community_service, "_send_pirep_dm", new=mock.AsyncMock()), \
             mock.patch.object(community_service, "_send_milestone_ping", new=mock.AsyncMock()), \
             mock.patch.object(community_service, "resolve_text_channel", new=mock.AsyncMock(return_value=self.channel)), \
             mock.patch.object(community_service, "apply_now_flying", new=mock.AsyncMock()) as nf, \
             mock.patch.object(community_service, "apply_butter_if_earned", new=mock.AsyncMock()) as butter:
            result = await community_service.dispatch_flight_event(self.bot, payload)
        return result, nf, butter

    async def test_takeoff_adds_now_flying(self):
        result, nf, butter = await self._dispatch("takeoff")
        self.assertTrue(result["ok"])
        nf.assert_awaited_once_with(self.bot, 701, True)
        butter.assert_not_awaited()

    async def test_landing_removes_now_flying_and_checks_butter(self):
        result, nf, butter = await self._dispatch("landing", landing_rate_fpm=-65)
        self.assertTrue(result["ok"])
        nf.assert_awaited_once_with(self.bot, 701, False)
        butter.assert_awaited_once()
        self.assertEqual(butter.await_args.args[1]["landing_rate_fpm"], -65)


if __name__ == "__main__":
    unittest.main()
