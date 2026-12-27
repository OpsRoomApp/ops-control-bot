"""OPS CONTROL - Community flight milestone cog.

Checks the bot's own flight count at startup and every MILESTONE_POLL_SECONDS
(default 900 s). Posts one short message in #general when a round threshold
(1000, 5000, 10000) is reached for the first time. Never fakes a count.
"""

from __future__ import annotations

import logging

from discord.ext import commands, tasks

from bot.config import config
from bot.services.milestones import check_community_milestones

logger = logging.getLogger("ops_control.cogs.community_milestones")


class CommunityMilestonesCog(commands.Cog):
    """One-time community flight milestone posts."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        interval = max(60, int(config.milestone_poll_seconds))
        self._poll.change_interval(seconds=interval)
        self._poll.start()

    async def cog_unload(self) -> None:
        if self._poll.is_running():
            self._poll.cancel()

    @tasks.loop(seconds=900)
    async def _poll(self) -> None:
        try:
            result = await check_community_milestones(self.bot)
            if result.get("post"):
                logger.info("Community milestone posted: %s", result["post"])
        except Exception:
            logger.exception("Community milestone poll failed - continuing")

    @_poll.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CommunityMilestonesCog(bot))
    logger.info("Community milestones cog loaded.")
