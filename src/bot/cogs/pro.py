"""OPS CONTROL - OPS ROOM Pro Cog

/pro redeem <key> -- link a paid OPS ROOM Pro licence key to this Discord
                     account and receive the Pro role.
/pro status       -- show whether the caller is Pro.

On startup the cog makes sure the Pro role and the Pro-only channel exist
(creating them only when the bot has the Discord permissions) and syncs the
role for active Pro members.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import config
from bot.services import pro as pro_service

logger = logging.getLogger("ops_control.cogs.pro")

LICENCE_KEY_RE = re.compile(r"^OR-(?:[0-9A-Z]{4}-){3,6}[0-9A-Z]{4}$")
KEY_SHAPE_MESSAGE = "That does not look like an OPS ROOM licence key. It looks like OR-ABCD-EFGH-JKLM-NPQR or OR-ABCD-EFGH-JKLM-NPQR-RSTU-VWXY-Z234."
BUY_LINE = "OPS ROOM Pro is coming soon. See https://opsroom.live/pro for details."

ERROR_MESSAGES = {
    "not_found": "That key was not found.",
    "not_fulfilled": "That order is not paid yet.",
    "already_claimed": "That key is already linked to another Discord account.",
    "revoked": "That order was refunded or charged back, so it cannot be redeemed.",
    "expired": "That Pro licence has expired, so it cannot be redeemed.",
    "test_mode": "That payment is not a completed live purchase.",
    "not_paid": "That payment is not a completed live purchase.",
    "verify_unavailable": "Could not verify the payment right now. Try again later.",
    "not_configured": "Could not verify the payment right now. Try again later.",
}


def _since_label(value) -> str:
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


class ProCog(commands.Cog):
    """OPS ROOM Pro access: redeem a licence key, show status, keep the role in sync."""

    pro = app_commands.Group(name="pro", description="OPS ROOM Pro status and licence redeem.")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._startup_done = False

    # ------------------------------------------------------------------
    # Startup: Pro role + Pro-only channel + role sync (never fatal)
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._startup_done:
            return
        self._startup_done = True
        try:
            await pro_service.ensure_pro_role(self.bot)
        except pro_service.ProRoleSetupError as exc:
            logger.warning("Pro role not ready: %s", exc)
            return
        except Exception:
            logger.exception("Pro role setup failed")
            return
        try:
            await pro_service.ensure_pro_channel(self.bot)
        except Exception:
            logger.exception("Pro channel setup failed")
        try:
            await pro_service.reconcile_pro_roles(self.bot)
        except Exception:
            logger.exception("Pro role sync failed")

    # ------------------------------------------------------------------
    # /pro redeem
    # ------------------------------------------------------------------

    @pro.command(name="redeem", description="Link your OPS ROOM Pro licence key to your Discord account.")
    @app_commands.describe(key="Your OPS ROOM Pro licence key (OR-XXXX-XXXX-XXXX-XXXX or the 7-group key from your email)")
    async def pro_redeem(self, interaction: discord.Interaction, key: str) -> None:
        await self.handle_redeem(interaction, key)

    async def handle_redeem(self, interaction: discord.Interaction, key: str) -> None:
        canonical = re.sub(r"\s+", "", str(key or "")).upper()
        await interaction.response.defer(ephemeral=True)
        if not LICENCE_KEY_RE.match(canonical):
            await interaction.followup.send(KEY_SHAPE_MESSAGE, ephemeral=True)
            return

        try:
            result = await pro_service.redeem_key(interaction.user.id, canonical)
        except pro_service.ProApiError as exc:
            logger.warning("Pro redeem failed (admin-api): %s", exc)
            await interaction.followup.send(
                "Could not reach the OPS ROOM server right now. Try again later.", ephemeral=True
            )
            return

        if not result.get("ok"):
            error = str(result.get("error") or "")
            message = ERROR_MESSAGES.get(error, "That key could not be redeemed. Check the key and try again.")
            await interaction.followup.send(message, ephemeral=True)
            return

        # The order is verified and bound to this Discord account. Grant the role.
        try:
            outcome = await pro_service.apply_pro_role(
                self.bot, interaction.user.id, True, reason="OPS ROOM Pro purchase"
            )
        except pro_service.ProRoleSetupError as exc:
            logger.warning("Pro role could not be added after redeem: %s", exc)
            await interaction.followup.send(
                "Your purchase is linked to your account, but the Pro role could not be added yet. "
                "Staff have the details in the bot log and will fix it.",
                ephemeral=True,
            )
            return
        except Exception:
            logger.exception("Pro role add failed after redeem")
            await interaction.followup.send(
                "Your purchase is linked to your account, but the Pro role could not be added right now. "
                "Try /pro status in a minute.",
                ephemeral=True,
            )
            return

        if outcome.get("skipped") == "not_in_guild":
            await interaction.followup.send(
                "Your purchase is linked to your account. Join the Discord server to receive the Pro role.",
                ephemeral=True,
            )
            return
        if outcome.get("changed"):
            try:
                await pro_service.send_pro_welcome(self.bot, interaction.user.id)
            except Exception:
                logger.exception("Pro welcome failed after redeem for %s", interaction.user.id)
        await interaction.followup.send(
            "Pro is active on your Discord account. You now have the Pro role and access to the Pro channel.",
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # /pro status
    # ------------------------------------------------------------------

    @pro.command(name="info", description="Staff: post what Pro costs and adds.")
    @app_commands.default_permissions(manage_messages=True)
    async def pro_info(self, interaction: discord.Interaction) -> None:
        from bot.cogs.quick_replies import post_quick_reply

        await post_quick_reply(interaction, "pro")

    @pro.command(name="gift", description="Owner: preview or send a free Pro gift to server members.")
    @app_commands.describe(
        skip_staff="Leave staff out of the gift list.",
        confirm="Grant the gift and send DMs. Without this it is only a dry run.",
    )
    @app_commands.default_permissions(administrator=True)
    async def pro_gift(self, interaction: discord.Interaction, skip_staff: bool = False, confirm: bool = False) -> None:
        if interaction.user.id != int(getattr(config, "owner_user_id", 0) or 0):
            await interaction.response.send_message("Only the owner can use this command.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild or self.bot.get_guild(config.guild_id)
        if guild is None:
            await interaction.followup.send("OPS ROOM server not found.", ephemeral=True)
            return
        members = pro_service.gift_candidates(guild, skip_staff=skip_staff)
        if not members:
            await interaction.followup.send("No human members to gift.", ephemeral=True)
            return
        try:
            preview = await pro_service.dry_run_gift_members(members)
        except pro_service.ProApiError as exc:
            logger.warning("Gift dry run failed: %s", exc)
            await interaction.followup.send("Could not reach the OPS ROOM server right now. Try again later.", ephemeral=True)
            return
        if not preview.get("ok"):
            await interaction.followup.send(
                f"Gift dry run was rejected: {preview.get('detail') or preview.get('error') or 'unknown error'}.",
                ephemeral=True,
            )
            return
        would = list(preview.get("would_gift") or [])
        already = list(preview.get("already_has") or [])
        summary = f"Dry run: {len(would)} member(s) would get Pro, {len(already)} already have Pro."
        if not confirm:
            logger.info("Pro gift dry run: %s would gift, %s already have Pro", len(would), len(already))
            for entry in would:
                logger.info("Pro gift dry run member: %s %s", entry.get("discord_id"), entry.get("name"))
            chunks = self._gift_list_chunks(would)
            await interaction.followup.send(summary, ephemeral=True)
            for chunk in chunks[:8]:
                await interaction.followup.send(chunk, ephemeral=True)
            if len(chunks) > 8:
                await interaction.followup.send("List is long. Full list is in the bot log.", ephemeral=True)
            return
        try:
            applied = await pro_service.apply_gift_members(members)
        except pro_service.ProApiError as exc:
            logger.warning("Gift apply failed: %s", exc)
            await interaction.followup.send("Could not reach the OPS ROOM server right now. Try again later.", ephemeral=True)
            return
        if not applied.get("ok"):
            await interaction.followup.send(
                f"Gift apply was rejected: {applied.get('detail') or applied.get('error') or 'unknown error'}.",
                ephemeral=True,
            )
            return
        granted = list(applied.get("granted") or [])
        skipped = list(applied.get("skipped") or [])
        role_failed: list[str] = []
        dm_failed: list[str] = []
        dm_sent = 0
        for entry in granted:
            uid = int(entry.get("discord_id") or 0)
            key = str(entry.get("licence_key") or "")
            name = str(entry.get("name") or "")
            try:
                outcome = await pro_service.apply_pro_role(self.bot, uid, True, reason="OPS ROOM Pro gift")
                if outcome.get("skipped") == "not_in_guild" or not outcome.get("ok"):
                    role_failed.append(f"{uid} {name}".strip())
            except Exception:
                logger.exception("Gift role grant failed for %s", uid)
                role_failed.append(f"{uid} {name}".strip())
            member = guild.get_member(uid)
            if member is None:
                dm_failed.append(f"{uid} {name}".strip())
                continue
            try:
                await pro_service.send_gift_dm(member, key)
                dm_sent += 1
            except Exception as exc:
                logger.warning("Gift DM failed for %s: %s", uid, exc.__class__.__name__)
                dm_failed.append(f"{uid} {name}".strip())
        lines = [
            f"Gift done. Licences: {len(granted)}. Already had Pro: {len(skipped)}. DMs sent: {dm_sent}.",
        ]
        if role_failed:
            lines.append("Role failed: " + ", ".join(role_failed[:20]))
        if dm_failed:
            lines.append("DM failed: " + ", ".join(dm_failed[:20]))
        await interaction.followup.send("\n".join(lines)[:1900], ephemeral=True)

    @staticmethod
    def _gift_list_chunks(entries: list[dict], limit: int = 1800) -> list[str]:
        chunks: list[str] = []
        current = ""
        for entry in entries:
            line = f"{entry.get('discord_id')} {entry.get('name')}\n"
            if current and len(current) + len(line) > limit:
                chunks.append(current.rstrip())
                current = ""
            current += line
        if current.strip():
            chunks.append(current.rstrip())
        return chunks

    @pro.command(name="status", description="Show whether your Discord account is linked to OPS ROOM Pro.")
    async def pro_status(self, interaction: discord.Interaction) -> None:
        await self.handle_status(interaction)

    async def handle_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            data = await pro_service.fetch_status(interaction.user.id)
        except pro_service.ProApiError as exc:
            logger.warning("Pro status lookup failed (admin-api): %s", exc)
            await interaction.followup.send(
                "Pro status is unavailable right now. Try again later.", ephemeral=True
            )
            return

        if data.get("ok") and data.get("pro"):
            since = _since_label(data.get("since"))
            line = f"You are Pro since {since}." if since else "You are Pro."
            member = getattr(interaction, "user", None)
            guild = getattr(interaction, "guild", None) or self.bot.get_guild(config.guild_id)
            role = pro_service.resolve_pro_role(guild) if guild is not None else None
            roles = list(getattr(member, "roles", []) or [])
            if role is not None and role in roles:
                line += " You have the Pro role."
            elif role is not None:
                line += " The Pro role is not on your account yet. Try /pro redeem with your key, or ask staff."
            await interaction.followup.send(line, ephemeral=True)
            return

        await interaction.followup.send(f"You are not Pro. {BUY_LINE}", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ProCog(bot))
    logger.info("Pro cog loaded.")
