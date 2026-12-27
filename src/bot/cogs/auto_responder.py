"""OPS CONTROL - Auto-responder cog.

Listens to messages in the public general/support channels and replies once
with the matching stored answer. No command needed from the member. Staff,
mods, admins, bots and staff channels are ignored; one reply per message and
a short per-channel cooldown keep it calm.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from bot.services.auto_responder import AutoResponder, seed_auto_responses

logger = logging.getLogger("ops_control.cogs.auto_responder")


class AutoResponderCog(commands.Cog):
    """Automatic matching-phrase answers in general and support channels."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.responder = AutoResponder(bot)

    async def cog_load(self) -> None:
        try:
            await seed_auto_responses()
        except Exception:
            logger.exception("Could not seed auto-responder pairs")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        try:
            result = await self.responder.maybe_reply(message)
            if result:
                logger.info("Auto-responder replied with %s in channel %s", result["slug"], result["channel_id"])
        except Exception:
            logger.exception("Auto-responder handler failed")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AutoResponderCog(bot))
    logger.info("Auto-responder cog loaded.")
