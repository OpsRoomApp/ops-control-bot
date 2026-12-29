"""
OPS CONTROL - Role Selection System

/roles -- Let users select their simulator, network, and tester status
using Discord select menus. Updates the user's profile in the database
and optionally assigns Discord roles when configured.
/rolepanel -- [Admin] Post the persistent reaction-role panel (v0.25.55 / B4)

Discord onboarding note: the native onboarding flow is managed in the
Discord server settings (Server Settings > Onboarding). The /roles
command here provides a self-service alternative without requiring
manual Discord configuration.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.cogs.roles")

SIMULATOR_OPTIONS = [
    discord.SelectOption(label="MSFS 2020", value="MSFS2020", description="Microsoft Flight Simulator 2020"),
    discord.SelectOption(label="MSFS 2024", value="MSFS2024", description="Microsoft Flight Simulator 2024"),
    discord.SelectOption(label="X-Plane 12", value="XP12", description="X-Plane 12"),
    discord.SelectOption(label="X-Plane 11", value="XP11", description="X-Plane 11"),
    discord.SelectOption(label="P3D v5", value="P3Dv5", description="Prepar3D v5"),
    discord.SelectOption(label="P3D v6", value="P3Dv6", description="Prepar3D v6"),
]

NETWORK_OPTIONS = [
    discord.SelectOption(label="VATSIM", value="VATSIM", description="Online ATC network"),
    discord.SelectOption(label="IVAO", value="IVAO", description="International Virtual Aviation Organisation"),
    discord.SelectOption(label="PilotEdge", value="PilotEdge", description="PilotEdge ATC network"),
    discord.SelectOption(label="None / Offline", value="none", description="No online network"),
]

# Live OPS ROOM self-assignable roles: (role id, button label), grouped.
# Roles are resolved by id, so a rename does not break the panel. Only roles
# in this list can be toggled: staff roles, Pro, Verified Tester, Public Beta,
# Server Booster, OPS CONTROL and @everyone are never offered.
# Row 1: simulators + network. Row 2-3: modules.
SELF_ROLE_BUTTONS: list[tuple[int, str]] = [
    (1522242332051902495, "MSFS 2020"),
    (1522242451816054814, "MSFS 2024"),
    (1587482885911220416, "X-Plane 12"),
    (1522243082488385556, "VATSIM Pilot"),
    (1522335128137891892, "OBS Tools"),
    (1522334893349015752, "Camera and Charts"),
    (1522334774746812558, "Performance"),
    (1522334694484738130, "Ground Control"),
    (1522333870526169221, "VATSIM FIDS"),
    (1522333693014839296, "Briefing"),
    (1522243311417426045, "Dispatch"),
    (1522335332140454069, "Live Map"),
]
SELF_ROLE_IDS = frozenset(role_id for role_id, _ in SELF_ROLE_BUTTONS)
SIMULATOR_ROLE_IDS = frozenset({1522242332051902495, 1522242451816054814, 1587482885911220416})
NETWORK_ROLE_IDS = frozenset({1522243082488385556})

ROLE_PANEL_TITLE = "OPS ROOM | Choose Your Roles"
ROLE_PANEL_DESCRIPTION = (
    "**Choose your roles**\n"
    "Pick any role below. Click it again to remove it.\n\n"
    "**Simulator**\n"
    "MSFS 2020  ·  MSFS 2024  ·  X-Plane 12\n\n"
    "**Network**\n"
    "VATSIM Pilot\n\n"
    "**Modules**\n"
    "OBS Tools  ·  Camera and Charts  ·  Performance  ·  Ground Control\n"
    "VATSIM FIDS  ·  Briefing  ·  Dispatch  ·  Live Map"
)
ROLE_PANEL_FOOTER = "OPS ROOM | Operations Centre"


def role_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title=ROLE_PANEL_TITLE,
        description=ROLE_PANEL_DESCRIPTION,
        color=0x6366F1,
    )
    embed.set_footer(text=ROLE_PANEL_FOOTER)
    return embed


class RoleSelectView(discord.ui.View):
    """View with simulator, network, and tester select menus."""

    def __init__(self) -> None:
        super().__init__(timeout=180)

    @discord.ui.select(
        placeholder="Select your simulator",
        min_values=1,
        max_values=1,
        options=SIMULATOR_OPTIONS,
    )
    async def simulator_select(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        value = select.values[0]
        db = await get_db()
        await db.execute(
            """
            INSERT OR IGNORE INTO users (id, username, display_name, first_joined, last_seen, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (interaction.user.id, interaction.user.name, interaction.user.display_name, utc_now_iso(), utc_now_iso()),
        )
        await db.execute(
            "UPDATE users SET simulator = ?, last_seen = ? WHERE id = ?",
            (value, utc_now_iso(), interaction.user.id),
        )
        await db.commit()
        await interaction.response.send_message(f"Simulator set to **{value}**.", ephemeral=True)

    @discord.ui.select(
        placeholder="Select your network",
        min_values=1,
        max_values=1,
        options=NETWORK_OPTIONS,
    )
    async def network_select(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        value = select.values[0]
        db = await get_db()
        await db.execute(
            """
            INSERT OR IGNORE INTO users (id, username, display_name, first_joined, last_seen, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (interaction.user.id, interaction.user.name, interaction.user.display_name, utc_now_iso(), utc_now_iso()),
        )
        await db.execute(
            "UPDATE users SET network = ?, last_seen = ? WHERE id = ?",
            (value, utc_now_iso(), interaction.user.id),
        )
        await db.commit()
        await interaction.response.send_message(f"Network set to **{value}**.", ephemeral=True)


# v0.25.55 (B4) -- Persistent role panel that survives bot restarts
class PersistentRolePanel(discord.ui.View):
    """Persistent role chooser: one button per self-assignable role.

    A click adds the role; the same button clicked again removes it. Buttons
    carry the stable custom_id ``role:id:<role id>``, so renaming a role does
    not break an existing panel message.
    """

    def __init__(self):
        super().__init__(timeout=None)
        for index, (role_id, label) in enumerate(SELF_ROLE_BUTTONS):
            if role_id in SIMULATOR_ROLE_IDS:
                style = discord.ButtonStyle.primary
            elif role_id in NETWORK_ROLE_IDS:
                style = discord.ButtonStyle.success
            else:
                style = discord.ButtonStyle.secondary
            button = discord.ui.Button(
                label=label,
                style=style,
                custom_id=f"role:id:{role_id}",
                row=index // 4,
            )
            button.callback = self._make_callback(role_id, label)
            self.add_item(button)

    def _make_callback(self, role_id: int, label: str):
        async def callback(interaction: discord.Interaction) -> None:
            await self._toggle(interaction, role_id, label)

        return callback

    async def _toggle(self, interaction: discord.Interaction, role_id: int, label: str):
        if not isinstance(interaction.user, discord.Member) or interaction.guild is None:
            return await interaction.response.send_message("Unknown user.", ephemeral=True)
        if role_id not in SELF_ROLE_IDS:
            return await interaction.response.send_message(
                "That role cannot be selected here.", ephemeral=True
            )
        role = interaction.guild.get_role(role_id)
        if role is None:
            return await interaction.response.send_message(f"Role '{label}' not found.", ephemeral=True)
        has_role = role in interaction.user.roles
        try:
            if has_role:
                await interaction.user.remove_roles(role)
                await interaction.response.send_message(f"Removed {role.name}.", ephemeral=True)
            else:
                await interaction.user.add_roles(role)
                await interaction.response.send_message(f"Added {role.name}.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I cannot manage that role.", ephemeral=True)


class RolesCog(commands.Cog):
    """Role and profile selection system."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="rolepanel",
        description="[Admin] Post the persistent reaction-role panel in this channel.",
    )
    @app_commands.default_permissions(administrator=True)
    async def rolepanel(self, interaction: discord.Interaction) -> None:
        """Post the persistent role selection panel (v0.25.55 / B4)."""
        await interaction.channel.send(embed=role_panel_embed(), view=PersistentRolePanel())
        await interaction.response.send_message("Role panel posted!", ephemeral=True)

    @app_commands.command(
        name="roles",
        description="Select your simulator, network, and testing preferences.",
    )
    async def roles(self, interaction: discord.Interaction) -> None:
        """Open the role selection panel."""
        embed = discord.Embed(
            title="OPS ROOM Preferences",
            description=(
                "Select your simulator and network below. "
                "These settings update your OPS ROOM profile.\n\n"
                "Verified Tester, Public Beta and Pro are granted by staff or the "
                "Pro service, not here."
            ),
            color=0x6366F1,
        )
        embed.set_footer(text="OPS ROOM Operations Platform")
        await interaction.response.send_message(embed=embed, view=RoleSelectView(), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RolesCog(bot))
    logger.info("Roles cog loaded.")
