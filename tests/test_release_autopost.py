"""Tests for the release auto-post (update.json / GitHub -> announcement channel).

Run:  cd ops-control-bot && python -m unittest tests.test_release_autopost -v
"""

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

_TMPDIR = tempfile.mkdtemp(prefix="ops_test_release_autopost_")
os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ.setdefault("GUILD_ID", "1")
os.environ.setdefault("OWNER_USER_ID", "2")
os.environ.setdefault("ARRIVALS_CHANNEL_ID", "3")
os.environ["DATABASE_PATH"] = os.path.join(_TMPDIR, "test.db")

import discord  # noqa: E402

from bot.database import close_db, get_db, init_db  # noqa: E402
from bot.services import release_autopost as ra  # noqa: E402
from bot.services.github_release import ReleaseInfo  # noqa: E402

ANNOUNCE_ID = 111
PRO_CHANNEL_ID = 222
PRO_ROLE_ID = 333
GUILD_ID = 1


def _channel(channel_id: int, name: str):
    ch = mock.Mock(spec=discord.TextChannel)
    ch.id = channel_id
    ch.name = name
    ch.sent = []

    async def fake_send(embed=None, content=None, **kwargs):
        if getattr(ch, "fail_next", False):
            ch.fail_next = False
            raise RuntimeError("discord down")
        ch.sent.append({"embed": embed, "content": content, "view": kwargs.get("view")})
        msg = mock.Mock()
        msg.id = 9000 + len(ch.sent)
        return msg

    ch.send = fake_send
    ch.fail_next = False
    return ch


class _Role:
    def __init__(self, role_id: int, name: str):
        self.id = role_id
        self.name = name


class FakeGuild:
    def __init__(self, roles=None, text_channels=None):
        self.id = GUILD_ID
        self.roles = roles or []
        self.text_channels = text_channels or []

    def get_role(self, role_id: int):
        for r in self.roles:
            if r.id == role_id:
                return r
        return None


class FakeBot:
    def __init__(self, channels):
        self.channels = channels
        self.guild = FakeGuild()

    def get_channel(self, channel_id: int):
        return self.channels.get(channel_id)

    def get_guild(self, guild_id: int):
        return self.guild if guild_id == GUILD_ID else None


def _manifest(version: str, notes: str = "") -> dict:
    return {
        "latest_version": version,
        "version": version,
        "notes": notes or f"# OPS ROOM v{version}\n\n- change in {version}",
        "download_url": f"https://opsroom.live/downloads/OPS_ROOM_v{version}.zip",
    }


def _gh(version: str, body: str = "") -> ReleaseInfo:
    return ReleaseInfo(
        version=version,
        tag=f"v{version}",
        published_at="2026-12-27T00:00:00Z",
        url=f"https://github.com/OpsRoomApp/ops-room-releases/releases/tag/{version}",
        body=body or f"- GitHub notes for {version}",
        prerelease=False,
        draft=False,
    )


class ReleaseAutopostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        d = await get_db()
        await init_db()
        await d.execute("DELETE FROM release_autopost")
        await d.commit()
        self.announce = _channel(ANNOUNCE_ID, "announcements")
        self.pro_channel = _channel(PRO_CHANNEL_ID, "pro")
        self.bot = FakeBot({ANNOUNCE_ID: self.announce, PRO_CHANNEL_ID: self.pro_channel})
        self.cfg = SimpleNamespace(
            discord_announcement_channel=ANNOUNCE_ID,
            guild_id=GUILD_ID,
            pro_role_id=0,
            pro_role_name="Pro",
            pro_channel_id=0,
            pro_channel_name="pro",
        )
        self._cfg_patch = mock.patch.object(ra, "config", self.cfg)
        self._cfg_patch.start()

    async def asyncTearDown(self):
        self._cfg_patch.stop()
        await close_db()

    async def _run(self, manifest=None, gh=None, public=None, *, manifest_exc=None, public_exc=None):
        async def m():
            if manifest_exc:
                raise manifest_exc
            return manifest

        async def g(*_a, **_k):
            return gh

        async def p():
            if public_exc:
                raise public_exc
            return public or {"releases": []}

        with mock.patch.object(ra, "fetch_opsroom_releases_manifest", m), \
                mock.patch.object(ra, "check_latest_release", g), \
                mock.patch.object(ra, "fetch_opsroom_public_releases", p):
            return await ra.check_and_announce(self.bot)

    async def _posted_versions(self):
        d = await get_db()
        cur = await d.execute("SELECT version, message_id FROM release_autopost ORDER BY posted_at")
        return [tuple(r) for r in await cur.fetchall()]

    async def test_first_run_records_baseline_without_posting(self):
        res = await self._run(_manifest("0.25.1"))
        self.assertFalse(res["posted"])
        self.assertEqual(res["baseline"], "0.25.1")
        self.assertEqual(self.announce.sent, [])
        self.assertEqual([v for v, _ in await self._posted_versions()], ["0.25.1"])

    async def test_new_version_posts_once_with_changelog_and_link(self):
        await self._run(_manifest("0.25.1"))
        res = await self._run(_manifest("0.25.2", notes="# OPS ROOM v0.25.2\n\n## Fixes\n\n- Tablet map freeze fixed"))
        self.assertTrue(res["posted"])
        self.assertEqual(res["version"], "0.25.2")
        self.assertEqual(len(self.announce.sent), 1)
        embed = self.announce.sent[0]["embed"]
        self.assertIn("0.25.2", embed.title)
        self.assertIn("Tablet map freeze fixed", embed.description)
        fields = {f.name: f.value for f in embed.fields}
        self.assertEqual(fields["Version"], "0.25.2")
        self.assertIn("opsroom.live/downloads", fields["Download"])
        # Round 3: exactly one link button to the download/update page.
        view = self.announce.sent[0]["view"]
        self.assertIsNotNone(view)
        self.assertEqual(len(view.children), 1)
        button = view.children[0]
        self.assertEqual(button.url, ra.DOWNLOADS_URL)
        self.assertEqual(button.style, discord.ButtonStyle.link)
        self.assertEqual(ra.DOWNLOADS_URL, "https://opsroom.live/downloads")
        rows = await self._posted_versions()
        self.assertEqual([v for v, _ in rows], ["0.25.1", "0.25.2"])
        self.assertEqual(rows[-1][1], 9001)

    async def test_same_version_after_restart_is_not_reposted(self):
        await self._run(_manifest("0.25.1"))
        await self._run(_manifest("0.25.2"))
        # Simulate a restart: fresh bot/channel objects, same SQLite database.
        fresh_channel = _channel(ANNOUNCE_ID, "announcements")
        bot2 = FakeBot({ANNOUNCE_ID: fresh_channel})
        async def m():
            return _manifest("0.25.2")
        async def g(*_a, **_k):
            return None
        async def p():
            return {"releases": []}
        with mock.patch.object(ra, "fetch_opsroom_releases_manifest", m), \
                mock.patch.object(ra, "check_latest_release", g), \
                mock.patch.object(ra, "fetch_opsroom_public_releases", p):
            res = await ra.check_and_announce(bot2)
        self.assertFalse(res["posted"])
        self.assertEqual(res["skipped"], "already_posted")
        self.assertEqual(fresh_channel.sent, [])
        self.assertEqual(len(self.announce.sent), 1)

    async def test_github_only_newer_version_posts_with_github_body(self):
        await self._run(_manifest("0.25.1"))
        res = await self._run(
            manifest=_manifest("0.25.1"),
            gh=_gh("0.25.3", body="- GitHub only change for 0.25.3"),
        )
        self.assertTrue(res["posted"])
        self.assertEqual(res["version"], "0.25.3")
        embed = self.announce.sent[0]["embed"]
        self.assertIn("GitHub only change for 0.25.3", embed.description)
        fields = {f.name: f.value for f in embed.fields}
        self.assertIn("releases/tag/0.25.3", fields["Release page"])

    async def test_older_version_is_ignored(self):
        await self._run(_manifest("0.25.5"))
        res = await self._run(_manifest("0.25.4"))
        self.assertFalse(res["posted"])
        self.assertEqual(res["skipped"], "older")
        self.assertEqual(self.announce.sent, [])

    async def test_send_failure_releases_claim_and_retries_once(self):
        await self._run(_manifest("0.25.1"))
        self.announce.fail_next = True
        res = await self._run(_manifest("0.25.2"))
        self.assertFalse(res["posted"])
        self.assertIn("error", res)
        self.assertEqual([v for v, _ in await self._posted_versions()], ["0.25.1"])
        res2 = await self._run(_manifest("0.25.2"))
        self.assertTrue(res2["posted"])
        self.assertEqual(len(self.announce.sent), 1)

    async def test_missing_channel_does_not_record_and_retries(self):
        await self._run(_manifest("0.25.1"))
        self.bot.channels.pop(ANNOUNCE_ID)
        res = await self._run(_manifest("0.25.2"))
        self.assertFalse(res["posted"])
        self.assertEqual(res["skipped"], "no_channel")
        self.assertEqual([v for v, _ in await self._posted_versions()], ["0.25.1"])
        self.bot.channels[ANNOUNCE_ID] = self.announce
        res2 = await self._run(_manifest("0.25.2"))
        self.assertTrue(res2["posted"])
        self.assertEqual(len(self.announce.sent), 1)

    async def test_changelog_falls_back_to_public_release_history(self):
        await self._run(_manifest("0.25.1"))
        res = await self._run(
            manifest={"latest_version": "0.25.2", "version": "0.25.2", "notes": "", "message": ""},
            public={"releases": [{"version": "0.25.1", "notes": "old"}, {"version": "0.25.2", "notes": "# 0.25.2\n\n- History notes picked up"}]},
        )
        self.assertTrue(res["posted"])
        self.assertIn("History notes picked up", self.announce.sent[0]["embed"].description)

    async def test_changelog_uses_update_json_notes_when_history_fails(self):
        await self._run(_manifest("0.25.1"))
        res = await self._run(
            manifest=_manifest("0.25.2", notes="- Manifest notes survive"),
            public_exc=RuntimeError("site down"),
        )
        self.assertTrue(res["posted"])
        self.assertIn("Manifest notes survive", self.announce.sent[0]["embed"].description)

    async def test_pro_ping_only_when_role_and_channel_exist(self):
        await self._run(_manifest("0.25.1"))
        # No role yet: announcement post only, no Pro message, no error.
        res = await self._run(_manifest("0.25.2"))
        self.assertTrue(res["posted"])
        self.assertEqual(self.pro_channel.sent, [])
        # Role + Pro channel: both get the message; Pro channel pings the role.
        role = _Role(PRO_ROLE_ID, "Pro")
        self.bot.guild = FakeGuild(roles=[role], text_channels=[self.pro_channel])
        self.pro_channel.name = "pro"
        res = await self._run(_manifest("0.25.3"))
        self.assertTrue(res["posted"])
        self.assertEqual(len(self.announce.sent), 2)
        self.assertEqual(len(self.pro_channel.sent), 1)
        self.assertEqual(self.pro_channel.sent[0]["content"], f"<@&{PRO_ROLE_ID}>")
        self.assertIn("0.25.3", self.pro_channel.sent[0]["embed"].title)

    async def test_no_data_does_nothing(self):
        res = await self._run(manifest=None, gh=None)
        self.assertFalse(res["posted"])
        self.assertEqual(res["skipped"], "no_data")


if __name__ == "__main__":
    unittest.main()
