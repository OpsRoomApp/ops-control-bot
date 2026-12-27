"""OPS CONTROL - Dynamic roles cog.

Keeps the Streamer role in sync with Discord presence:
  * presence shows a stream -> add the Streamer role (STREAMER_ROLE_ID)
  * stream stops -> remove it again, but only if the bot added it itself
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from bot.config import config
from bot.services.dynamic_roles import is_streaming, set_streamer_role

logger = logging.getLogger("ops_control.cogs.dynamic_roles")


class DynamicRolesCog(commands.Cog):
    """Presence-driven role updates."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._reconciled = False

    @commands.Cog.listener()
    async def on_presence_update(self, before: discord.Member, after: discord.Member) -> None:
        try:
            streaming = is_streaming(after.activities)
            if streaming == is_streaming(before.activities) and not streaming:
                return
            result = await set_streamer_role(after, streaming)
            if result:
                logger.info("Streamer role %s for %s (%s)", result, after, after.id)
        except Exception:
            logger.exception("Streamer presence update failed for %s", getattr(after, "id", "?"))

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Reconcile once after startup (covers streams already running)."""
        if self._reconciled:
            return
        self._reconciled = True
        guild = self.bot.get_guild(config.guild_id)
        if guild is None or not config.streamer_role_id:
            return
        streaming_ids = set()
        try:
            for member in guild.members:
                if is_streaming(member.activities):
                    streaming_ids.add(member.id)
                    await set_streamer_role(member, True)
        except Exception:
            logger.exception("Streamer startup reconcile failed")
        # Remove auto-added Streamer roles from members who are no longer streaming.
        try:
            from bot.database import get_db

            db = await get_db()
            cursor = await db.execute(
                "SELECT discord_id FROM auto_roles WHERE role_id = ?",
                (int(config.streamer_role_id),),
            )
            rows = await cursor.fetchall()
            for row in rows:
                uid = int(row["discord_id"])
                if uid in streaming_ids:
                    continue
                member = guild.get_member(uid)
                if member is not None:
                    await set_streamer_role(member, False)
        except Exception:
            logger.exception("Streamer startup cleanup failed")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(DynamicRolesCog(bot))
    logger.info("Dynamic roles cog loaded.")
