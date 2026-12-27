"""OPS CONTROL - Staff quick replies.

Staff-only slash commands that post the standard short answer in the current
channel:

    /install        how to install and update
    /vatsim setup   VATSIM setup
    /xplane         X-Plane 12 setup
    /pro info       what Pro costs and adds (the /pro group already holds
                    redeem and status, so the staff answer is a subcommand)
    /licence        activate the licence, move to a new PC

Every answer is short, true to the current docs and the current app, and
carries one link. Staff roles, mods and admins only (runtime check, plus
Discord's default Manage Messages permission).
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import config

logger = logging.getLogger("ops_control.cogs.quick_replies")

QUICK_REPLIES: dict[str, tuple[str, str]] = {
    "install": (
        "Download the OPS ROOM installer (or portable ZIP) from the downloads page and run it. "
        "On first run choose App window, Browser or Notification area (tray), then open OPS ROOM "
        "and set SimBrief and VATSIM in Settings. To update, install the newest version from the same page.",
        "https://opsroom.live/getting-started",
    ),
    "vatsim": (
        "In OPS ROOM open Settings, set ACTIVE NETWORK to VATSIM and enter your VATSIM CID "
        "(and password where shown). Then load your SimBrief OFP and start the flight; VATSIM is optional.",
        "https://opsroom.live/documentation",
    ),
    "xplane": (
        "Pick X-Plane 12 in Settings › Simulator, load a flight and allow local traffic in the "
        "X-Plane Network settings. Use X-Plane 12.1.1 or later; no FSUIPC or XPUIPC is needed.",
        "https://opsroom.live/faq",
    ),
    "pro": (
        "Pro is €24.99 once, no subscription, and works on up to 6 PCs. "
        "It adds cloud neural voices, all 146 airline announcement packs and backgrounds, "
        "the pilot career and the cloud logbook; the core app stays free.",
        "https://opsroom.live/pro",
    ),
    "licence": (
        "Open Licence & Pro in OPS ROOM, paste your key and press ACTIVATE. "
        "To move Pro to a new PC, press DEACTIVATE THIS PC on the old PC first, "
        "then activate the key on the new one.",
        "https://opsroom.live/pro",
    ),
}


def _is_staff(member: discord.Member) -> bool:
    if member.id == config.owner_user_id:
        return True
    if member.guild_permissions.administrator or member.guild_permissions.manage_messages:
        return True
    staff_roles = (
        config.support_dispatch_role_id,
        config.moderator_role_id,
        config.ops_control_role_id,
        config.developer_role_id,
    )
    return any(rid and any(r.id == rid for r in member.roles) for rid in staff_roles)


async def post_quick_reply(interaction: discord.Interaction, key: str) -> None:
    """Post one standard quick reply in the current channel (staff only)."""
    member = interaction.user if isinstance(interaction.user, discord.Member) else None
    if member is None or not _is_staff(member):
        await interaction.response.send_message(
            "These quick replies are for staff only.", ephemeral=True
        )
        return
    text, link = QUICK_REPLIES[key]
    await interaction.response.send_message(
        f"{text}\n{link}",
        allowed_mentions=discord.AllowedMentions.none(),
    )


class QuickRepliesCog(commands.Cog):
    """Staff-only standard answers posted in the current channel."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    vatsim = app_commands.Group(name="vatsim", description="VATSIM setup help.")

    async def _post(self, interaction: discord.Interaction, key: str) -> None:
        await post_quick_reply(interaction, key)

    @app_commands.command(name="install", description="Staff: post the standard install and update answer.")
    @app_commands.default_permissions(manage_messages=True)
    async def install(self, interaction: discord.Interaction) -> None:
        await self._post(interaction, "install")

    @vatsim.command(name="setup", description="Staff: post the standard VATSIM setup answer.")
    @app_commands.default_permissions(manage_messages=True)
    async def vatsim_setup(self, interaction: discord.Interaction) -> None:
        await self._post(interaction, "vatsim")

    @app_commands.command(name="xplane", description="Staff: post the standard X-Plane 12 setup answer.")
    @app_commands.default_permissions(manage_messages=True)
    async def xplane(self, interaction: discord.Interaction) -> None:
        await self._post(interaction, "xplane")

    @app_commands.command(name="licence", description="Staff: post how to activate or move the Pro licence.")
    @app_commands.default_permissions(manage_messages=True)
    async def licence(self, interaction: discord.Interaction) -> None:
        await self._post(interaction, "licence")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(QuickRepliesCog(bot))
    logger.info("Quick replies cog loaded.")
