"""Persistent role chooser tests (choose-roles panel).

Covers:
  * the panel offers exactly the 12 live self-assignable roles, by role id
  * the Streamer role is not offered: presence owns it (round 3)
  * stable custom_ids (what Discord uses to resolve handlers after a restart)
  * a freshly-constructed panel (simulating a bot restart) resolves every
    custom_id to a bound callback
  * a button toggles both ways: click adds, click again removes
  * staff roles and Pro are refused even if their id is passed in
  * a deleted role shows "not found" and grants nothing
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

import discord  # noqa: E402

from bot.cogs.roles_cog import (  # noqa: E402
    SELF_ROLE_BUTTONS,
    PersistentRolePanel,
)

PRO_ROLE_ID = 1586740511526359091
MODERATOR_ROLE_ID = 1522239890597740544
STAFF_ROLE_ID = 1522239628298424430
BRIEFING_ROLE_ID = 1522333693014839296

EXPECTED_LABELS = {
    "MSFS 2020", "MSFS 2024", "X-Plane 12", "VATSIM Pilot", "OBS Tools",
    "Camera and Charts", "Performance", "Ground Control", "VATSIM FIDS",
    "Briefing", "Dispatch", "Live Map",
}
XPLANE_ROLE_ID = 1587482885911220416
FORBIDDEN_LABELS = {
    "Pro", "Public Beta", "Verified Tester", "Server Booster", "OPS CONTROL",
    "Moderator", "System Admin", "Support Dispatch", "Developer",
    "Beta Coordinator", "Operations Director", "Member",
}
EXPECTED_CUSTOM_IDS = {f"role:id:{role_id}" for role_id, _ in SELF_ROLE_BUTTONS}


class _FakeRole:
    def __init__(self, role_id: int, name: str):
        self.id = role_id
        self.name = name

    def __eq__(self, other):
        return isinstance(other, _FakeRole) and other.id == self.id

    def __hash__(self):
        return hash(self.id)


class _FakeMember:
    def __init__(self, roles: list):
        self.id = 123
        self.name = "user"
        self.display_name = "user"
        self.roles = roles
        self.added: list = []
        self.removed: list = []

    async def add_roles(self, role, reason=None):
        self.added.append(role.name)
        self.roles.append(role)

    async def remove_roles(self, role, reason=None):
        self.removed.append(role.name)
        if role in self.roles:
            self.roles.remove(role)


class _FakeGuild:
    def __init__(self, roles: list):
        self.id = 1
        self.name = "Test Guild"
        self.roles = roles

    def get_role(self, role_id: int):
        for role in self.roles:
            if role.id == role_id:
                return role
        return None


class _FakeResponse:
    def __init__(self):
        self.messages = []

    async def send_message(self, content=None, ephemeral=False, **kwargs):
        self.messages.append({"content": content, "ephemeral": ephemeral})


def _live_roles():
    return [_FakeRole(role_id, label) for role_id, label in SELF_ROLE_BUTTONS]


class RolePanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.roles = _live_roles()

    def _fresh_panel(self) -> PersistentRolePanel:
        # A freshly constructed view == what Discord instantiates after restart.
        return PersistentRolePanel()

    def _interaction(self, member, guild):
        interaction = mock.Mock()
        interaction.user = mock.Mock(spec=discord.Member)
        interaction.user.id = member.id
        interaction.user.name = member.name
        interaction.user.display_name = member.display_name
        interaction.user.roles = member.roles
        interaction.user.add_roles = member.add_roles
        interaction.user.remove_roles = member.remove_roles
        interaction.guild = guild
        interaction.response = _FakeResponse()
        return interaction

    def test_panel_offers_only_self_assignable_roles(self):
        panel = self._fresh_panel()
        labels = {child.label for child in panel.children}
        self.assertEqual(labels, EXPECTED_LABELS)
        self.assertEqual(len(panel.children), 12)
        self.assertFalse(labels & FORBIDDEN_LABELS)
        # X-Plane 12 is offered with its live role id.
        self.assertIn(f"role:id:{XPLANE_ROLE_ID}", {c.custom_id for c in panel.children})
        # Streamer is presence-only now; it must not be a chooser button.
        self.assertNotIn("Streamer", labels)
        self.assertNotIn(1522243190709682266, {rid for rid, _ in SELF_ROLE_BUTTONS})
        self.assertNotIn(1522243190709682266, {c.custom_id for c in panel.children})
        for role_id, _ in SELF_ROLE_BUTTONS:
            self.assertNotIn(role_id, {PRO_ROLE_ID, MODERATOR_ROLE_ID, STAFF_ROLE_ID})

    def test_panel_grouped_into_three_rows_of_four(self):
        panel = self._fresh_panel()
        rows = {}
        for child in panel.children:
            rows.setdefault(child.row, []).append(child.label)
        self.assertEqual(sorted(rows), [0, 1, 2])
        self.assertEqual(
            rows[0], ["MSFS 2020", "MSFS 2024", "X-Plane 12", "VATSIM Pilot"]
        )
        self.assertEqual(len(rows[1]), 4)
        self.assertEqual(len(rows[2]), 4)
        self.assertEqual(panel.children[0].style, discord.ButtonStyle.primary)
        self.assertEqual(panel.children[3].style, discord.ButtonStyle.success)
        self.assertEqual(panel.children[4].style, discord.ButtonStyle.secondary)

    def test_custom_ids_stable_across_instances(self):
        panel = self._fresh_panel()
        ids = {child.custom_id for child in panel.children}
        self.assertEqual(ids, EXPECTED_CUSTOM_IDS)

    def test_every_custom_id_resolves_to_callback(self):
        panel = self._fresh_panel()
        for child in panel.children:
            self.assertIsNotNone(child.custom_id)
            self.assertTrue(
                callable(getattr(child, "callback", None)),
                f"{child.custom_id} has no bound callback",
            )

    async def test_role_toggle_both_ways_through_resolved_callback(self):
        member = _FakeMember(roles=[])
        guild = _FakeGuild(self.roles)
        panel = self._fresh_panel()
        briefing = next(
            c for c in panel.children if c.custom_id == f"role:id:{BRIEFING_ROLE_ID}"
        )

        interaction = self._interaction(member, guild)
        await briefing.callback(interaction)
        self.assertEqual(member.added, ["Briefing"])
        self.assertEqual(interaction.response.messages[0]["content"], "Added Briefing.")

        interaction2 = self._interaction(member, guild)
        await briefing.callback(interaction2)
        self.assertEqual(member.removed, ["Briefing"])
        self.assertEqual(interaction2.response.messages[0]["content"], "Removed Briefing.")

    async def test_forbidden_role_id_is_refused(self):
        member = _FakeMember(roles=[])
        guild = _FakeGuild(self.roles + [_FakeRole(PRO_ROLE_ID, "Pro")])
        panel = self._fresh_panel()
        for bad_id in (PRO_ROLE_ID, MODERATOR_ROLE_ID, STAFF_ROLE_ID):
            guild.roles.append(_FakeRole(bad_id, "Staff"))
            interaction = self._interaction(member, guild)
            await panel._toggle(interaction, bad_id, "Staff")
            self.assertEqual(
                interaction.response.messages[0]["content"],
                "That role cannot be selected here.",
            )
        self.assertEqual(member.added, [])

    async def test_deleted_role_shows_not_found(self):
        member = _FakeMember(roles=[])
        guild = _FakeGuild([r for r in self.roles if r.id != BRIEFING_ROLE_ID])
        panel = self._fresh_panel()
        briefing = next(
            c for c in panel.children if c.custom_id == f"role:id:{BRIEFING_ROLE_ID}"
        )
        interaction = self._interaction(member, guild)
        await briefing.callback(interaction)
        self.assertEqual(
            interaction.response.messages[0]["content"], "Role 'Briefing' not found."
        )
        self.assertEqual(member.added, [])


if __name__ == "__main__":
    unittest.main()
