"""OPS CONTROL - Release Auto-Post Cog

Polls update.json and GitHub releases. Posts a new OPS ROOM version once in
the announcement channel, with version, changelog and download link.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands, tasks

from bot.config import config
from bot.services.release_autopost import check_and_announce

logger = logging.getLogger("ops_control.cogs.release_autopost")


class ReleaseAutopostCog(commands.Cog):
    """Automatic release announcements (once per version)."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        if config.release_autopost_enabled and config.discord_announcement_channel:
            self._poll.change_interval(seconds=max(30, config.release_autopost_poll_seconds))
            self._poll.start()
        else:
            logger.info(
                "Release auto-post off (enabled=%s, channel=%s)",
                config.release_autopost_enabled,
                config.discord_announcement_channel,
            )

    async def cog_unload(self) -> None:
        if self._poll.is_running():
            self._poll.cancel()

    @tasks.loop(seconds=300)
    async def _poll(self) -> None:
        try:
            result = await check_and_announce(self.bot)
            if result.get("posted"):
                logger.info("Release auto-posted: %s", result.get("version"))
        except Exception:
            logger.exception("Release auto-post poll failed - continuing")

    @_poll.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ReleaseAutopostCog(bot))
    logger.info("Release auto-post cog loaded.")
