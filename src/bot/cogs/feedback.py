"""OPS CONTROL - Feedback / Feature Requests Cog

/feedback -- opens a modal; on submit creates a public forum thread in the
feedback forum (config.feedback_forum_channel_id, default 1522234516922433661).

Round 3 feature voting:
  * every new post in the feedback forum gets one 👍 reaction from the bot
  * votes are counted and stored (feature_requests / feature_votes)
  * at 10 votes the request joins the short Planned list the bot keeps edited
    in #planned-features and gets the Planned tag
  * staff move a request with /feature status post:<id or link>
    status:<Shipped|Rejected> [note]; Shipped replies once and pings the
    voters once, then marks the request Shipped.

Feedback from the desktop app and website arrives via the admin-api
`feedback_new` pending action instead (pending_actions.py); this command is
the Discord-native submission path. on_thread_create covers both paths (and
posts made directly in the forum) for the vote reaction.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import config
from bot.services.audit import log_event
from bot.services.feature_votes import (
    VOTE_EMOJI,
    is_feedback_thread,
    recount_votes,
    register_feature_request,
    set_status,
)

logger = logging.getLogger("ops_control.cogs.feedback")

FEEDBACK_FORUM_ID = config.feedback_forum_channel_id

_KIND_LABELS = {
    "feedback": "Feedback",
    "feature_request": "Feature Request",
}

_KIND_COLORS = {
    "feedback": 0x3B82F6,
    "feature_request": 0x8B5CF6,
}


def _is_staff(member: discord.Member) -> bool:
    """Staff, mods and admins may move requests (staff-only command)."""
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


def _parse_thread_id(raw: str) -> int:
    text = str(raw or "").strip()
    match = re.search(r"(\d{15,22})", text)
    return int(match.group(1)) if match else 0


class FeedbackModal(discord.ui.Modal, title="Submit Feedback"):  # type: ignore[misc]
    """Modal form for feedback / feature requests.

    Discord limits modals to 5 TextInput fields: Category, Title, Description.
    """

    category = discord.ui.TextInput(
        label="Category",
        placeholder="feedback or feature_request",
        required=True,
        max_length=20,
    )
    title = discord.ui.TextInput(
        label="Title",
        placeholder="Short summary of your idea or feedback",
        required=True,
        max_length=100,
    )
    description = discord.ui.TextInput(
        label="Description",
        placeholder="What would you like to see, or what did you like?",
        required=True,
        style=discord.TextStyle.paragraph,
        max_length=2000,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        raw_kind = self.category.value.strip().lower()
        kind = "feature_request" if "feature" in raw_kind else "feedback"
        title = self.title.value.strip()
        description = self.description.value.strip()

        forum_id = FEEDBACK_FORUM_ID
        if not forum_id:
            await interaction.followup.send(
                "The feedback forum is not configured yet. Contact the OPS ROOM team instead.",
                ephemeral=True,
            )
            return

        forum = interaction.guild.get_channel(forum_id) if interaction.guild else None
        if not forum or not isinstance(forum, discord.ForumChannel):
            await interaction.followup.send(
                "The feedback forum could not be found. Contact the OPS ROOM team instead.",
                ephemeral=True,
            )
            return

        kind_label = _KIND_LABELS.get(kind, "Feedback")
        thread_name = f"[{kind_label}] {title}"[:100]

        embed = discord.Embed(
            title=title,
            color=_KIND_COLORS.get(kind, 0x3B82F6),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Type", value=kind_label, inline=True)
        embed.add_field(name="Submitted by", value=interaction.user.mention, inline=True)
        embed.add_field(name="Details", value=description[:1024], inline=False)
        embed.set_footer(text="Feedback is reviewed and routed from the admin panel")

        try:
            thread = await forum.create_thread(
                name=thread_name,
                content=f"{interaction.user.mention} submitted new **{kind_label.lower()}**: {title}",
                embed=embed,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Failed to open feedback thread")
            await interaction.followup.send(
                f"Could not create the feedback thread ({type(exc).__name__}). Please try again later.",
                ephemeral=True,
            )
            return

        # Add the vote reaction now; on_thread_create also calls this and the
        # helper is idempotent, so the reaction is never doubled.
        try:
            await register_feature_request(thread, title=title, author_id=interaction.user.id)
        except Exception:
            logger.exception("Could not add vote reaction to feedback thread")

        try:
            await log_event(
                "feedback_submitted",
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
                detail=f"kind={kind} title={title} thread_id={getattr(thread, 'id', '')}",
            )
        except Exception:
            pass

        thread_link = f"https://discord.com/channels/{interaction.guild_id}/{thread.id}" if getattr(thread, "id", None) else "the forum"
        await interaction.followup.send(
            f"Thanks for the feedback. Your {kind_label.lower()} is live in the forum: <#{forum.id}> ({thread_link})",
            ephemeral=True,
        )


class FeedbackCog(commands.Cog):
    """Public feedback, feature request voting and the Planned list."""

    feature_group = app_commands.Group(
        name="feature",
        description="Staff: move a feature request to Shipped or Rejected.",
        default_permissions=discord.Permissions(manage_messages=True),
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="feedback",
        description="Submit feedback or a feature request.",
    )
    async def feedback(self, interaction: discord.Interaction) -> None:
        """Open the feedback modal."""
        await interaction.response.send_modal(FeedbackModal())

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        """Add the vote reaction to every new feedback forum post."""
        try:
            if is_feedback_thread(thread):
                await register_feature_request(thread)
        except Exception:
            logger.exception("on_thread_create vote reaction failed for %s", getattr(thread, "id", "?"))

    async def _recount_from_payload(self, payload: discord.RawReactionActionEvent) -> None:
        if str(payload.emoji) != VOTE_EMOJI:
            return
        bot_id = getattr(self.bot.user, "id", None)
        if bot_id is not None and int(payload.user_id) == int(bot_id):
            return
        channel = self.bot.get_channel(payload.channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(payload.channel_id)
            except Exception:
                return
        if not is_feedback_thread(channel):
            return
        if int(payload.message_id) != int(channel.id):
            return  # only the starter message is the vote
        await recount_votes(self.bot, channel)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        try:
            await self._recount_from_payload(payload)
        except Exception:
            logger.exception("Vote count failed on reaction add")

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        try:
            await self._recount_from_payload(payload)
        except Exception:
            logger.exception("Vote count failed on reaction remove")

    @feature_group.command(
        name="status",
        description="Staff: move a feature request to Shipped or Rejected.",
    )
    @app_commands.describe(
        post="Feature request post: thread id or link",
        status="New status for the request",
        note="Optional short note added to the Shipped reply",
    )
    async def feature_status(
        self,
        interaction: discord.Interaction,
        post: str,
        status: Literal["Shipped", "Rejected"],
        note: str | None = None,
    ) -> None:
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        if member is None or not _is_staff(member):
            await interaction.response.send_message(
                "This command is for staff only.", ephemeral=True
            )
            return
        thread_id = _parse_thread_id(post)
        if not thread_id:
            await interaction.response.send_message(
                "Give a feature request thread id or link.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        thread = None
        if interaction.guild is not None:
            thread = interaction.guild.get_channel(thread_id)
        if thread is None:
            try:
                thread = await self.bot.fetch_channel(thread_id)
            except Exception:
                thread = None
        if not isinstance(thread, discord.Thread) or not is_feedback_thread(thread):
            await interaction.followup.send(
                "That is not a post in the feedback forum.", ephemeral=True
            )
            return
        try:
            result = await set_status(self.bot, thread, status, note)
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        except Exception as exc:
            logger.exception("Could not set feature status")
            await interaction.followup.send(
                f"Could not update the request ({type(exc).__name__}).", ephemeral=True
            )
            return
        lines = [f"<#{thread.id}> is now **{status}**."]
        if result.get("tagged"):
            lines.append(f"Tag {status} applied.")
        if status == "Shipped":
            if result.get("already_pinged"):
                lines.append("Voters were already pinged for this request, so nobody was pinged again.")
            elif result.get("pinged"):
                lines.append(f"Pinged {result['pinged']} voter(s) once in the request.")
            else:
                lines.append("Replied in the request (no voters to ping).")
        await interaction.followup.send(" ".join(lines), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(FeedbackCog(bot))
    logger.info("Feedback cog loaded.")
