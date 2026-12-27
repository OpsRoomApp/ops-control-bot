"""
OPS CONTROL - Cog Loader

Auto-discovers and loads all Discord.py Cog modules from bot/cogs/.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bot.core.bot import OpsControlBot

logger = logging.getLogger("ops_control.loader")

_REQUIRED_COGS: list[str] = [
    "bot.cogs.status",
    "bot.cogs.welcome",
    "bot.cogs.announce",
    "bot.cogs.notam",
    "bot.cogs.flight_ops",
    "bot.cogs.simbrief",
    "bot.cogs.weather",
    "bot.cogs.weather_group",
    "bot.cogs.atis",
    "bot.cogs.sigmet",
    "bot.cogs.notam_external",
    "bot.cogs.releases",
    "bot.cogs.vatsim",
    "bot.cogs.ops_dashboard",
    "bot.cogs.profile",
    "bot.cogs.preferences",
    "bot.cogs.logbook",
    "bot.cogs.admin",
    "bot.cogs.ticket_system",
    "bot.cogs.purge",
    "bot.cogs.help_cog",
    "bot.cogs.betatester",
    "bot.cogs.roles_cog",
    "bot.cogs.verify",
    "bot.cogs.randomroute",
    # v0.26 -- public feedback / feature requests forum
    "bot.cogs.feedback",
    # v0.25.55 (B2) -- full moderation suite + automod
    "bot.cogs.moderation",
    # v0.25.55 (B3) -- VATSIM event reminders
    "bot.cogs.vatsim_events",
    # v0.25.56 -- Community rules + VATSIM auto takeoff/landing tracker
    "bot.cogs.rules",
    "bot.cogs.vatsim_tracker",
    # community flight events: leaderboard + app pairing + visibility
    "bot.cogs.community",
    # OPS ROOM Pro: /pro redeem + /pro status + Pro role/channel setup
    "bot.cogs.pro",
    # Release auto-post: update.json / GitHub -> announcement channel (once per version)
    "bot.cogs.release_autopost",
    # Member join/leave logs in the staff log channel (join time stored in SQLite)
    "bot.cogs.member_logs",
    # Dynamic roles: Streamer role follows Discord presence (Now Flying and
    # Butter are granted by the flight event paths in services/)
    "bot.cogs.dynamic_roles_cog",
    # Photo of the week contest: entries, Monday vote, Sunday winner
    "bot.cogs.photo_of_week",
    # Round 3: staff quick-reply slash commands, public auto-responder,
    # one-time community flight milestones
    "bot.cogs.quick_replies",
    "bot.cogs.auto_responder",
    "bot.cogs.community_milestones",
]


async def load_cogs(bot: OpsControlBot) -> None:
    """Load all Cog modules, gracefully skipping failures."""
    loaded: list[str] = []
    failed: list[tuple[str, str]] = []

    for module_name in _REQUIRED_COGS:
        try:
            await bot.load_extension(module_name)
            loaded.append(module_name)
            logger.info("  Loaded: %s", module_name)
        except Exception as exc:
            failed.append((module_name, str(exc)))
            logger.error("  Failed to load %s: %s", module_name, exc)

    logger.info(
        "Cog loading complete -- %d loaded, %d failed",
        len(loaded),
        len(failed),
    )
    for name, reason in failed:
        logger.warning("  Skipped %s: %s", name, reason)
