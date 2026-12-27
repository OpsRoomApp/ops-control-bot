"""Round 5: gift Pro to current Discord members (prepared, no live grants)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

_TMPDIR = tempfile.mkdtemp(prefix="ops_test_gift_")
os.environ["DISCORD_TOKEN"] = "test-token"
os.environ["GUILD_ID"] = "1"
os.environ["OWNER_USER_ID"] = "2"
os.environ["ARRIVALS_CHANNEL_ID"] = "3"
os.environ["DATABASE_PATH"] = os.path.join(_TMPDIR, "test.db")
os.environ["ADMIN_API_TOKEN"] = "bot-test-token"

from bot.services import pro as pro_service  # noqa: E402


def _cfg(**over):
    base = dict(
        guild_id=1,
        owner_user_id=2,
        moderator_role_id=777,
        admin_api_base_url="https://admin.example.test",
        admin_api_token="bot-test-token",
        pro_role_id=0,
        pro_role_name="Pro",
        pro_channel_id=0,
        pro_channel_name="pro",
    )
    base.update(over)
    return mock.Mock(**base)


class FakeRole:
    def __init__(self, rid):
        self.id = rid


class FakePerms:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class FakeGuildMember:
    def __init__(self, uid, name, *, bot=False, roles=None, **perms):
        self.id = uid
        self.name = name
        self.display_name = name
        self.bot = bot
        self.roles = list(roles or [])
        self.guild_permissions = FakePerms(**perms)
        self.dms: list[str] = []

    async def send(self, content=None, **kw):
        self.dms.append(content)
        return mock.Mock(id=1)


class GiftMemberTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = _cfg()
        self.patch = mock.patch.object(pro_service, "config", self.cfg)
        self.patch.start()
        self._old_interval = pro_service.GIFT_DM_INTERVAL_SECONDS
        pro_service.GIFT_DM_INTERVAL_SECONDS = 0
        pro_service._gift_dm_lock = None
        pro_service._last_gift_dm_at = 0.0

    def tearDown(self):
        pro_service.GIFT_DM_INTERVAL_SECONDS = self._old_interval
        pro_service._gift_dm_lock = None
        pro_service._last_gift_dm_at = 0.0
        self.patch.stop()

    def test_candidates_skip_bots_and_optional_staff(self):
        guild = mock.Mock()
        guild.members = [
            FakeGuildMember(10, "Alice"),
            FakeGuildMember(11, "Botty", bot=True),
            FakeGuildMember(12, "Mod", roles=[FakeRole(777)]),
            FakeGuildMember(13, "Admin", administrator=True),
            FakeGuildMember(14, "Owner"),  # config.owner_user_id is 2; set below
            FakeGuildMember(2, "TheOwner"),
            FakeGuildMember(15, "Bob"),
        ]
        all_humans = [m["discord_id"] for m in pro_service.gift_candidates(guild, skip_staff=False)]
        self.assertEqual(all_humans, [13, 10, 15, 12, 14, 2])  # sorted by name
        self.assertNotIn(11, all_humans)
        non_staff = [m["discord_id"] for m in pro_service.gift_candidates(guild, skip_staff=True)]
        self.assertEqual(non_staff, [10, 15, 14])
        # Names and IDs are both present.
        sample = next(m for m in pro_service.gift_candidates(guild, skip_staff=False) if m["discord_id"] == 10)
        self.assertEqual(sample["name"], "Alice")

    def test_dm_text_has_key_why_line_and_six_pcs(self):
        text = pro_service.GIFT_DM_TEXT.format(key="OR-AAAA-BBBB-CCCC-DDDD")
        lines = text.split("\n")
        self.assertEqual(len(lines), 3)
        self.assertIn("gift to members", lines[0])
        self.assertIn("OR-AAAA-BBBB-CCCC-DDDD", lines[1])
        self.assertIn("up to 6 PCs", lines[2])
        self.assertNotIn("—", text)
        self.assertNotIn(" - ", text)

    async def test_send_gift_dm_sends_exact_text(self):
        member = FakeGuildMember(10, "Alice")
        await pro_service.send_gift_dm(member, "OR-KEY")
        self.assertEqual(len(member.dms), 1)
        self.assertIn("OR-KEY", member.dms[0])
        self.assertIn("up to 6 PCs", member.dms[0])

    async def test_dry_run_and_apply_call_admin_api_with_source(self):
        members = [{"discord_id": 10, "name": "Alice"}]
        with mock.patch.object(pro_service, "_request_json", mock.AsyncMock(return_value={"ok": True})) as req:
            await pro_service.dry_run_gift_members(members)
            req.assert_awaited_once_with("POST", "/api/pro/gift/dry-run", body={"members": members})
        with mock.patch.object(pro_service, "_request_json", mock.AsyncMock(return_value={"ok": True})) as req:
            await pro_service.apply_gift_members(members)
            req.assert_awaited_once_with(
                "POST",
                "/api/pro/gift/apply",
                body={"members": members, "source": "gift_members_2026_12"},
            )


if __name__ == "__main__":
    unittest.main()
