"""
OPS CONTROL - Ticket System

Complete Discord ticket system:
- Persistent support panel with buttons
- Modal-based ticket creation (support tickets and bug reports)
- Private ticket channels named ticket-{number}-{username}
- Role-based permissions (creator, Support Dispatch, Moderator, OPS CONTROL, bot)
- Support Dispatch role mention on ticket creation (AllowedMentions restricted)
- Owner + Developer role mentions on bug reports (AllowedMentions restricted)
- Claim Ticket + Close Ticket buttons (staff only)
- Transcript workflow on close (HTML archive + DM to creator)
- Database records for all tickets and bugs
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso
from bot.services.audit import log_event
from bot.services.discord_log import (
    log_ticket_created,
    log_ticket_closed,
    log_bug_submitted,
)
from bot.services.ticket_transcript import (
    _disable_ticket_controls,
    close_ticket_with_transcript,
    ticket_channel_name,
    ticket_thread_name,
)

logger = logging.getLogger("ops_control.cogs.tickets")

# Role IDs (from config)
SUPPORT_DISPATCH = config.support_dispatch_role_id
MODERATOR_ROLE = config.moderator_role_id
OPS_CONTROL_ROLE = config.ops_control_role_id
DEVELOPER_ROLE = config.developer_role_id
BUG_REPORTS_CHANNEL = config.bug_reports_channel_id

# Category ID for ticket channels
TICKET_CATEGORY_ID = config.support_category_id

# Ticket counter lives next to the database (Docker-safe, no relative path assumptions)
TICKET_COUNTER_FILE = str(Path(config.database_path).parent / "ticket_counter.txt")


def _get_next_ticket_number() -> int:
    """Return the next ticket number and persist it."""
    counter_path = Path(TICKET_COUNTER_FILE)
    try:
        with open(counter_path, "r") as f:
            num = int(f.read().strip())
    except (FileNotFoundError, ValueError):
        num = 0

    num += 1
    try:
        counter_path.parent.mkdir(parents=True, exist_ok=True)
        with open(counter_path, "w") as f:
            f.write(str(num))
    except OSError:
        pass

    return num


def _is_staff(member: discord.Member) -> bool:
    """Return True if the member has a staff role or is the owner."""
    if member.id == config.owner_user_id:
        return True
    if member.guild_permissions.administrator:
        return True
    staff_roles = (SUPPORT_DISPATCH, MODERATOR_ROLE, OPS_CONTROL_ROLE)
    return any(rid and any(r.id == rid for r in member.roles) for rid in staff_roles)


# ---------------------------------------------------------------------------
# Support Ticket Modal
# ---------------------------------------------------------------------------


class SupportTicketModal(discord.ui.Modal, title="Create Support Ticket"):
    """Modal form for creating a support ticket."""

    subject = discord.ui.TextInput(
        label="Subject",
        placeholder="Brief description of your issue",
        required=True,
        max_length=100,
    )
    description = discord.ui.TextInput(
        label="Description",
        placeholder="Describe your issue in detail. Include relevant information.",
        required=True,
        style=discord.TextStyle.paragraph,
        max_length=2000,
    )
    priority = discord.ui.TextInput(
        label="Priority",
        placeholder="Low, Normal, High, or Critical",
        required=False,
        max_length=20,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        subject = self.subject.value.strip()
        description = self.description.value.strip()
        priority = (self.priority.value.strip() or "Normal")[:20]
        ticket_num = _get_next_ticket_number()

        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        username = (
            member.display_name if member and member.display_name.strip() else
            interaction.user.name or str(interaction.user.id)
        )

        # Open a private thread under the ticket entry channel (#submit-ticket).
        # One thread per ticket, named after the member and a short subject.
        channel = await _create_ticket_thread(
            interaction,
            ticket_num,
            username,
            subject,
        )

        channel_mention = channel.mention if channel else "N/A"

        if channel:
            embed = discord.Embed(
                title=f"Support Ticket #{ticket_num}",
                color=0x8B5CF6,
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(
                name="Created by",
                value=f"{interaction.user.mention} ({username})",
                inline=False,
            )
            embed.add_field(name="Priority", value=priority, inline=True)
            embed.add_field(name="Subject", value=subject, inline=False)
            embed.add_field(name="Description", value=description[:1024], inline=False)
            embed.set_footer(text="A staff member will assist you shortly.")

            view = TicketActionView(ticket_num)
            # Mention the ticket creator + Support Dispatch role once, so the
            # new private thread does not sit unseen.
            allowed = discord.AllowedMentions(
                users=[interaction.user],
                roles=[discord.Object(SUPPORT_DISPATCH)] if SUPPORT_DISPATCH else [],
                everyone=False,
                replied_user=False,
            )
            content = f"{interaction.user.mention} <@&{SUPPORT_DISPATCH}>"
            if not SUPPORT_DISPATCH:
                content = interaction.user.mention
            await channel.send(content=content, embed=embed, view=view, allowed_mentions=allowed)

        # Save to database
        now_iso = utc_now_iso()
        db = await get_db()
        await db.execute(
            """
            INSERT INTO tickets
                (user_id, username, category, priority, description, subject,
                 channel_id, created_at, is_thread, last_activity_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                interaction.user.id, username, "support", priority, description, subject,
                channel.id if channel else None, now_iso, now_iso,
            ),
        )
        await db.commit()

        await interaction.followup.send(
            f"Support ticket **#{ticket_num}** created. {channel_mention}",
            ephemeral=True,
        )

        await log_event(
            "ticket",
            user_id=interaction.user.id,
            username=username,
            guild_id=interaction.guild_id,  # type: ignore[arg-type]
            channel_id=channel.id if channel else None,
            detail=f"Support ticket #{ticket_num}: {subject} ({priority})",
        )

        if member:
            await log_ticket_created(
                interaction.client,  # type: ignore[arg-type]
                member,
                ticket_num,
                subject,
                channel_mention,
            )


# ---------------------------------------------------------------------------
# Bug Report Modal
# ---------------------------------------------------------------------------


class BugReportModal(discord.ui.Modal, title="Report a Bug"):
    """Modal form for structured bug reports.

    Discord limits modals to 5 TextInput fields.
    Fields: Title, Version, Module, Description, Steps to reproduce.
    """

    title_input = discord.ui.TextInput(
        label="Bug Title",
        placeholder="Brief summary of the issue",
        required=True,
        max_length=100,
    )
    version = discord.ui.TextInput(
        label="OPS ROOM Version",
        placeholder="e.g. v0.24.106",
        required=True,
        max_length=50,
    )
    module = discord.ui.TextInput(
        label="Module / Area",
        placeholder="e.g. Black Box, Flight Planner, Camera Bridge",
        required=True,
        max_length=100,
    )
    description = discord.ui.TextInput(
        label="Description",
        placeholder="What happened? Include simulator and aircraft if relevant.",
        required=True,
        style=discord.TextStyle.paragraph,
        max_length=2000,
    )
    steps = discord.ui.TextInput(
        label="Steps to Reproduce",
        placeholder="Step-by-step instructions to reproduce the issue.",
        required=False,
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        title = self.title_input.value.strip()
        version = self.version.value.strip()
        module = self.module.value.strip()
        description = self.description.value.strip()
        steps_text = self.steps.value.strip() or None

        ticket_num = _get_next_ticket_number()

        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        username = (
            member.display_name if member and member.display_name.strip() else
            interaction.user.name or str(interaction.user.id)
        )

        # Save to database first so the forum post can carry the bug id.
        db = await get_db()
        cursor = await db.execute(
            """
            INSERT INTO bugs (reporter_id, reporter_name, version, module, description, steps, title, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (interaction.user.id, username, version, module, description, steps_text, title, utc_now_iso()),
        )
        await db.commit()
        bug_db_id = cursor.lastrowid

        # Bugs are public: post the report as a forum post in #bugs with the
        # Open tag. No private channel is created; everyone can read it.
        thread_id = await _notify_bug_report(
            interaction.guild,
            ticket_num=ticket_num,
            bug_db_id=bug_db_id,
            reporter_mention=interaction.user.mention,
            reporter_id=interaction.user.id,
            title=title,
            description=description,
            version=version,
            module=module,
            steps=steps_text,
        )

        if thread_id:
            await db.execute(
                "UPDATE bugs SET thread_id = ?, channel_id = ? WHERE id = ?",
                (thread_id, thread_id, bug_db_id),
            )
            await db.commit()

        channel_mention = f"<#{thread_id}>" if thread_id else "N/A"

        await interaction.followup.send(
            f"Bug report **#{ticket_num}** submitted. {channel_mention}",
            ephemeral=True,
        )

        await log_event(
            "bug",
            user_id=interaction.user.id,
            username=username,
            guild_id=interaction.guild_id,  # type: ignore[arg-type]
            channel_id=thread_id,
            detail=f"Bug #{ticket_num}: {title}",
        )

        if member:
            await log_bug_submitted(
                interaction.client,  # type: ignore[arg-type]
                member,
                ticket_num,
                title,
                channel_mention,
            )


# ---------------------------------------------------------------------------
# Bug report notification (text channel or forum thread)
# ---------------------------------------------------------------------------


BUG_FORUM_TAG_OPEN = "Open"


def _find_open_tag(channel: discord.ForumChannel) -> discord.ForumTag | None:
    """Return the forum tag named Open (case-insensitive), or None."""
    for tag in getattr(channel, "available_tags", []) or []:
        if str(getattr(tag, "name", "")).strip().lower() == BUG_FORUM_TAG_OPEN.lower():
            return tag
    return None


async def _notify_bug_report(
    guild: discord.Guild | None,
    *,
    ticket_num: int,
    bug_db_id: int | None,
    reporter_mention: str,
    reporter_id: int | None = None,
    title: str,
    description: str,
    version: str,
    module: str,
    steps: str | None = None,
) -> int | None:
    """Post a new bug report to the bug forum (#bugs).

    The bug channel is BUG_REPORTS_CHANNEL_ID (falling back to
    BUG_FORUM_CHANNEL_ID). A forum channel gets a new public thread with the
    Open tag; a text channel gets a normal message. Returns the thread (or
    message) id, or None on failure. Never raises.
    """
    if guild is None:
        return None
    channel_id = BUG_REPORTS_CHANNEL or config.bug_forum_channel_id
    if not channel_id:
        return None
    bug_ch = guild.get_channel(channel_id)
    if bug_ch is None or not isinstance(bug_ch, (discord.TextChannel, discord.ForumChannel)):
        return None

    notify_embed = discord.Embed(
        title="New Bug Report",
        color=0xF59E0B,
        timestamp=discord.utils.utcnow(),
    )
    notify_embed.add_field(name="Reporter", value=reporter_mention, inline=True)
    notify_embed.add_field(name="Bug ID", value=str(bug_db_id), inline=True)
    notify_embed.add_field(name="Ticket", value=f"#{ticket_num}", inline=True)
    notify_embed.add_field(name="Title", value=title, inline=False)
    notify_embed.add_field(name="Description", value=description[:1024], inline=False)
    if steps:
        notify_embed.add_field(name="Steps to Reproduce", value=steps[:1024], inline=False)
    notify_embed.add_field(name="Version", value=version, inline=True)
    notify_embed.add_field(name="Module", value=module, inline=True)
    notify_embed.set_footer(text=f"Bug ID: {bug_db_id}")

    allowed = discord.AllowedMentions(
        users=[
            discord.Object(id=uid)
            for uid in (config.owner_user_id, reporter_id)
            if uid
        ],
        roles=[discord.Object(id=DEVELOPER_ROLE)] if DEVELOPER_ROLE else [],
        everyone=False,
        replied_user=False,
    )
    mentions = reporter_mention
    if config.owner_user_id and config.owner_user_id != reporter_id:
        mentions += f" <@{config.owner_user_id}>"
    if DEVELOPER_ROLE:
        mentions += f" <@&{DEVELOPER_ROLE}>"
    view = EscalateToSupportView(ticket_num)
    try:
        if isinstance(bug_ch, discord.ForumChannel):
            thread_name = f"Bug #{ticket_num}: {title}"[:100]
            open_tag = _find_open_tag(bug_ch)
            kwargs: dict = {
                "name": thread_name,
                "content": mentions.strip() or None,
                "embed": notify_embed,
                "view": view,
                "allowed_mentions": allowed,
            }
            if open_tag is not None:
                kwargs["applied_tags"] = [open_tag]
            else:
                logger.warning("Bug forum has no Open tag; posting bug #%s without a tag", ticket_num)
            thread = await bug_ch.create_thread(**kwargs)
            return int(getattr(thread, "id", 0) or 0) or None
        msg = await bug_ch.send(
            content=mentions.strip() or None,
            embed=notify_embed,
            view=view,
            allowed_mentions=allowed,
        )
        return int(getattr(msg, "id", 0) or 0) or None
    except Exception:
        logger.exception("Failed to notify the bug channel")
        return None


# ---------------------------------------------------------------------------
# Escalate-to-support view (attached to bug report notifications)
# ---------------------------------------------------------------------------


class EscalateToSupportView(discord.ui.View):
    """Button to create a support ticket from a bug report notification."""

    def __init__(self, bug_num: int = 0) -> None:
        super().__init__(timeout=None)
        self.bug_num = bug_num

    @discord.ui.button(
        label="Create Support Ticket",
        style=discord.ButtonStyle.primary,
        custom_id="bug:escalate_support",
    )
    async def escalate(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Open the support ticket modal for escalation."""
        await interaction.response.send_modal(SupportTicketModal())


# ---------------------------------------------------------------------------
# Ticket Action View (Claim + Close)
# ---------------------------------------------------------------------------



# v0.25.55 (B1) - Close-reason prompt shown to staff before closing a ticket
class CloseReasonModal(discord.ui.Modal, title="Close Ticket"):
    """Prompt staff for a close reason before finalising the ticket."""

    reason = discord.ui.TextInput(
        label="Close reason",
        style=discord.TextStyle.paragraph,
        required=True,
        min_length=4,
        max_length=500,
        placeholder="Briefly explain why this ticket is being closed...",
    )

    def __init__(self, view, interaction: discord.Interaction):
        super().__init__()
        self._view = view
        self._orig_interaction = interaction

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self._view._close_with_reason(self._orig_interaction, str(self.reason))



class TicketActionView(discord.ui.View):
    """View with claim and close buttons for ticket channels."""

    def __init__(self, ticket_num: int = 0) -> None:
        super().__init__(timeout=None)
        self._ticket_num = ticket_num

    @discord.ui.button(label="Claim Ticket", style=discord.ButtonStyle.success, custom_id="ticket:claim")
    async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Claim the ticket (staff only)."""
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.defer(ephemeral=True)
            return

        if not _is_staff(interaction.user):
            await interaction.response.send_message(
                "You do not have permission to claim tickets.",
                ephemeral=True,
            )
            return

        # Update claim in database and channel
        ch_id = interaction.channel_id
        db = await get_db()
        await db.execute(
            "UPDATE tickets SET assigned_to = ?, updated_at = ? WHERE channel_id = ?",
            (interaction.user.id, utc_now_iso(), ch_id),
        )
        await db.execute(
            "UPDATE bugs SET assigned_to = ?, updated_at = ? WHERE channel_id = ?",
            (interaction.user.id, utc_now_iso(), ch_id),
        )
        await db.commit()

        await interaction.response.send_message(
            f"Ticket claimed by {interaction.user.mention}.",
            ephemeral=False,
        )

        await log_event(
            "ticket_claimed",
            user_id=interaction.user.id,
            username=interaction.user.display_name,
            guild_id=interaction.guild_id,
            channel_id=ch_id,
            detail=f"Ticket #{self._ticket_num} claimed by {interaction.user.display_name}",
        )

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.danger, custom_id="ticket:close")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Prompt staff for a close reason, then close the ticket (v0.25.55)."""
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.defer(ephemeral=True)
            return

        if not _is_staff(interaction.user):
            await interaction.response.send_message(
                "You do not have permission to close this ticket.",
                ephemeral=True,
            )
            return

        # v0.25.55: show the close-reason modal instead of closing immediately
        await interaction.response.send_modal(CloseReasonModal(self, interaction))


    async def _close_with_reason(self, interaction: discord.Interaction, close_reason: str) -> None:
        """v0.25.55: Perform the actual close after staff has provided a reason."""
        await interaction.followup.send("Closing ticket...", ephemeral=True)

        # Resolve ticket info from database
        ch_id = interaction.channel_id
        db = await get_db()
        cursor = await db.execute(
            "SELECT id, user_id, username, subject, priority, assigned_to, created_at FROM tickets WHERE channel_id = ?",
            (ch_id,),
        )
        ticket_row = await cursor.fetchone()

        is_bug = False
        if not ticket_row:
            cursor = await db.execute(
                "SELECT id, reporter_id AS user_id, reporter_name AS username, title AS subject, priority, assigned_to, created_at FROM bugs WHERE channel_id = ?",
                (ch_id,),
            )
            ticket_row = await cursor.fetchone()
            is_bug = True

        if not ticket_row:
            await interaction.followup.send(
                "Could not find this ticket in the database.",
                ephemeral=True,
            )
            return

        t_id: int = ticket_row["id"]
        t_subject = ticket_row["subject"] or "No subject"
        t_creator_id: int = ticket_row["user_id"]
        t_creator_name = ticket_row["username"] or "user"
        t_priority = ticket_row["priority"] or "Normal"
        t_assigned = ticket_row["assigned_to"]
        t_created = ticket_row["created_at"] or ""

        # Idempotency: duplicate close must be a no-op.
        status_col = "bugs" if is_bug else "tickets"
        cursor = await db.execute(
            f"SELECT status FROM {status_col} WHERE id = ?", (t_id,)
        )
        status_row = await cursor.fetchone()
        if status_row and status_row["status"] == "closed":
            await interaction.followup.send(
                "This ticket is already closed.",
                ephemeral=True,
            )
            return

        # Lock ticket controls before processing.
        channel = interaction.channel
        if isinstance(channel, (discord.TextChannel, discord.Thread)):
            try:
                await _disable_ticket_controls(channel)
            except Exception:
                logger.exception("Failed to lock ticket controls")

        assigned_staff_name = None
        if t_assigned:
            member = interaction.guild.get_member(t_assigned) if interaction.guild else None
            assigned_staff_name = member.display_name if member else str(t_assigned)

        # Transcript workflow for support tickets.
        if is_bug:
            # Bug channels close without the full transcript workflow.
            await db.execute(
                "UPDATE bugs SET status = 'closed', updated_at = ? WHERE id = ?",
                (utc_now_iso(), t_id),
            )
            await db.commit()
            await log_event(
                "ticket_closed",
                user_id=interaction.user.id,
                username=interaction.user.display_name,
                guild_id=interaction.guild_id,
                channel_id=ch_id,
                detail=f"Bug #{t_id} closed: {t_subject}",
            )
            if interaction.user is not None and isinstance(interaction.user, discord.Member):
                await log_ticket_closed(
                    interaction.client,  # type: ignore[arg-type]
                    interaction.user,
                    t_id,
                    t_creator_name,
                )
            try:
                await channel.delete()  # type: ignore[union-attr]
            except Exception:
                logger.exception("Failed to delete bug channel")
            return

        transcript_result = await close_ticket_with_transcript(
            interaction.client,  # type: ignore[arg-type]
            channel,  # type: ignore[arg-type]
            interaction.user,
            ticket_id=t_id,
            creator_user_id=t_creator_id,
            creator_name=t_creator_name,
            subject=t_subject,
            priority=t_priority,
            assigned_staff=assigned_staff_name,
            opened_at=t_created,
            ticket_number=self._ticket_num or t_id,
            close_reason=close_reason,
        )

        if transcript_result["transcript_status"] == "failed":
            # Archive unavailable: preserve channel, allow retry.
            await interaction.followup.send(
                "The ticket could not be archived, so it has been preserved. "
                "Please retry closing once the archive channel is available.",
                ephemeral=True,
            )
            return

        # Transcript delivered: log and delete the channel.
        await log_event(
            "ticket_closed",
            user_id=interaction.user.id,
            username=interaction.user.display_name,
            guild_id=interaction.guild_id,
            channel_id=ch_id,
            detail=f"Ticket #{t_id} closed with transcript: {t_subject}",
        )
        if isinstance(interaction.user, discord.Member):
            await log_ticket_closed(
                interaction.client,  # type: ignore[arg-type]
                interaction.user,
                t_id,
                t_creator_name,
            )
        if isinstance(channel, discord.Thread):
            # Thread tickets: lock and archive the thread. History stays.
            await _lock_and_archive_thread(channel)
            logger.info("Ticket thread locked and archived after transcript: %s", ch_id)
        else:
            try:
                await channel.delete()  # type: ignore[union-attr]
                logger.info("Ticket channel deleted after transcript: %s", ch_id)
            except Exception:
                logger.exception("Failed to delete ticket channel after transcript")


# ---------------------------------------------------------------------------
# Support Panel View (persistent buttons)
# ---------------------------------------------------------------------------


class SupportPanelView(discord.ui.View):
    """Persistent view with support ticket and bug report buttons."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Create Support Ticket",
        style=discord.ButtonStyle.primary,
        custom_id="support:create_ticket",
    )
    async def create_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Open the support ticket modal."""
        await interaction.response.send_modal(SupportTicketModal())

    @discord.ui.button(
        label="Report Bug",
        style=discord.ButtonStyle.danger,
        custom_id="support:report_bug",
    )
    async def report_bug(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        """Open the bug report modal."""
        await interaction.response.send_modal(BugReportModal())


# ---------------------------------------------------------------------------
# Channel Creation Helper
# ---------------------------------------------------------------------------


async def _create_ticket_channel(
    interaction: discord.Interaction,
    ticket_num: int,
    username: str,
    ticket_type: str,
) -> discord.TextChannel | None:
    """Create a private ticket channel with proper permissions.

    Channel name: ticket-{number}-{username} (username-based, sanitized).
    Permissions: creator + staff roles allowed; everyone else denied.
    """
    if not interaction.guild:
        return None

    fallback_id = interaction.user.id
    channel_name = ticket_channel_name(ticket_num, username, fallback_id)

    category = None
    if TICKET_CATEGORY_ID:
        category = interaction.guild.get_channel(TICKET_CATEGORY_ID)
        if not isinstance(category, discord.CategoryChannel):
            category = None

    # Build permission overwrites
    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        interaction.guild.default_role: discord.PermissionOverwrite(read_messages=False),
        interaction.user: discord.PermissionOverwrite(read_messages=True, send_messages=True),
        interaction.guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True),
    }

    # Add support roles
    for role_id in (SUPPORT_DISPATCH, MODERATOR_ROLE, OPS_CONTROL_ROLE):
        if role_id:
            role = interaction.guild.get_role(role_id)
            if role:
                overwrites[role] = discord.PermissionOverwrite(read_messages=True, send_messages=True)

    try:
        channel = await interaction.guild.create_text_channel(
            name=channel_name,
            category=category,
            overwrites=overwrites,
            reason=f"{ticket_type} ticket #{ticket_num} by {username}",
        )
        logger.info("Created ticket channel: %s", channel.name)
        return channel
    except Exception:
        logger.exception("Failed to create ticket channel")
        return None


async def _create_ticket_thread(
    interaction: discord.Interaction,
    ticket_num: int,
    username: str,
    subject: str,
) -> discord.Thread | None:
    """Open a private ticket thread under the ticket entry channel.

    The thread is private: the ticket creator, the bot and staff members are
    added as thread members. Staff roles with Manage Threads on the channel
    (Support Dispatch) can see it anyway. Returns the thread or None.
    """
    guild = interaction.guild
    if guild is None:
        return None
    parent = None
    if config.ticket_panel_channel_id:
        parent = guild.get_channel(config.ticket_panel_channel_id)
    if not isinstance(parent, discord.TextChannel):
        parent = interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None
    if parent is None:
        logger.error("Ticket entry channel not found; cannot open a ticket thread")
        return None

    name = ticket_thread_name(ticket_num, username, subject, fallback_id=interaction.user.id)
    try:
        thread = await parent.create_thread(
            name=name,
            type=discord.ChannelType.private_thread,
            auto_archive_duration=10080,
            invitable=False,
            reason=f"support ticket #{ticket_num} by {username}",
        )
        logger.info("Created private ticket thread: %s (%s)", thread.name, thread.id)
    except Exception:
        logger.exception("Failed to create ticket thread")
        return None

    creator = interaction.user if isinstance(interaction.user, discord.Member) else None
    if creator is not None:
        try:
            await thread.add_user(creator)
        except Exception:
            logger.exception("Failed to add ticket creator to thread %s", thread.id)

    # Let the ticket creator (and the Member role) send messages and attach
    # files and embeds IN THIS THREAD. The parent #submit-ticket denies Send
    # Messages to @everyone (it is a button panel), and a private thread
    # inherits that, so without this overwrite a member cannot post or attach
    # anything. Only this thread is changed; the parent and every other
    # channel stay as they are, and staff keep their existing access.
    try:
        await _grant_ticket_thread_send(thread, creator, creator.id if creator is not None else None, guild)
    except Exception:
        logger.exception("Failed to set send permissions on ticket thread %s", thread.id)

    # Add staff so the private thread is visible to the whole support team.
    staff_role_ids = {r for r in (SUPPORT_DISPATCH, MODERATOR_ROLE, OPS_CONTROL_ROLE) if r}
    bot_id = guild.me.id if guild.me else None
    for staff in getattr(guild, "members", []) or []:
        if staff.bot or staff.id == bot_id:
            continue
        if creator is not None and staff.id == creator.id:
            continue
        if not any(r.id in staff_role_ids for r in getattr(staff, "roles", [])):
            continue
        try:
            await thread.add_user(staff)
        except Exception:
            logger.debug("Could not add staff %s to thread %s", staff.id, thread.id)
    return thread


async def _grant_ticket_thread_send(thread: discord.Thread, creator, creator_id: int | None, guild) -> bool:
    """Allow the ticket creator to write and attach files in their ticket thread.

    Sets thread-level overwrites on the private thread only:
      * creator (member): view, send messages, attach files, embed links,
        add reactions and read history;
      * Member role (when configured): the same minus view, so any member
        added to the thread can also write and attach.
    Staff access comes from the parent channel role overwrites and is not
    changed. Returns True when every overwrite was applied.
    """
    perms = dict(
        send_messages=True,
        attach_files=True,
        embed_links=True,
        add_reactions=True,
        read_message_history=True,
    )
    targets: list[tuple[object, dict]] = []
    if creator is not None:
        targets.append((creator, {"view_channel": True, **perms}))
    elif creator_id:
        targets.append((discord.Object(id=int(creator_id)), {"view_channel": True, **perms}))
    member_role_id = int(getattr(config, "verify_member_role_id", 0) or 0)
    member_role = None
    if member_role_id and guild is not None and hasattr(guild, "get_role"):
        member_role = guild.get_role(member_role_id)
    if member_role is not None:
        targets.append((member_role, perms))
    ok = True
    for target, values in targets:
        try:
            await _apply_thread_overwrite(thread, target, values)
        except Exception:
            ok = False
            logger.exception(
                "Could not grant ticket thread permissions on %s for %s",
                getattr(thread, "id", "?"), getattr(target, "id", "?"),
            )
    return ok


async def _apply_thread_overwrite(thread: discord.Thread, target, values: dict) -> None:
    """Set one permission overwrite on a ticket thread (member or role).

    discord.py 2.7.1 removed/never had ``Thread.set_permissions`` (threads are
    channel objects in the Discord API, and the library only exposes the
    helper on guild channels). Calling it raised AttributeError on every new
    ticket, so the creator could not post. Use the channel permission
    overwrite endpoint directly when the helper is missing. The parent
    channel is never changed.
    """
    reason = "Ticket creator can send and attach files in the ticket thread"
    setter = getattr(thread, "set_permissions", None)
    if callable(setter):
        await setter(target, reason=reason, **values)
        return
    state = getattr(thread, "_state", None)
    http = getattr(state, "http", None)
    if http is None or not hasattr(http, "edit_channel_permissions"):
        raise RuntimeError("Thread permission API unavailable")
    allow = discord.Permissions(**{key: bool(value) for key, value in values.items()})
    overwrite_type = 1 if isinstance(target, discord.Member) else 0  # 1 = member, 0 = role
    await http.edit_channel_permissions(
        thread.id, target.id, allow.value, 0, overwrite_type, reason=reason
    )


async def _lock_and_archive_thread(thread: discord.Thread) -> bool:
    """Lock a closed ticket thread and archive it. History is kept."""
    try:
        await thread.edit(locked=True, archived=True, reason="Ticket closed")
        return True
    except Exception:
        logger.exception("Failed to lock/archive ticket thread %s", getattr(thread, "id", "?"))
        return False


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


STALE_CLOSE_REASON = "Closed automatically after {days} days with no reply"


async def close_stale_tickets(
    bot: commands.Bot,
    *,
    now: datetime | None = None,
    stale_days: int | None = None,
) -> list[int]:
    """Auto-close thread tickets with no reply for N days (default 7).

    Posts one friendly line in the thread, saves the transcript through the
    same path as a staff close, then locks and archives the thread. Returns
    the ticket ids that were closed. Legacy channel tickets are not touched.
    """
    days = int(stale_days if stale_days is not None else config.ticket_stale_days)
    if days <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    db = await get_db()
    cursor = await db.execute(
        """
        SELECT id, user_id, username, subject, priority, assigned_to, created_at,
               channel_id, last_activity_at
        FROM tickets
        WHERE status = 'open' AND is_thread = 1 AND channel_id IS NOT NULL
        """
    )
    rows = await cursor.fetchall()
    closed: list[int] = []
    for row in rows:
        last = _parse_iso(row["last_activity_at"] or row["created_at"])
        if last is not None and last > cutoff:
            continue
        ch_id = int(row["channel_id"])
        thread = bot.get_channel(ch_id)
        if thread is None:
            try:
                thread = await bot.fetch_channel(ch_id)
            except Exception:
                logger.warning("Stale ticket #%s: thread %s not found", row["id"], ch_id)
                continue
        if not isinstance(thread, discord.Thread):
            logger.warning("Stale ticket #%s: channel %s is not a thread; skipped", row["id"], ch_id)
            continue
        if thread.archived:
            try:
                await thread.edit(archived=False, reason="Auto-close stale ticket")
            except Exception:
                logger.exception("Could not unarchive stale ticket thread %s", ch_id)
                continue

        t_id = int(row["id"])
        try:
            await thread.send(
                f"This ticket has had no reply for {days} days, so the bot is closing it now. "
                "Open a new ticket if you still need help."
            )
        except Exception:
            logger.exception("Could not post stale notice in thread %s", ch_id)

        closer = None
        if bot.user is not None:
            try:
                closer = thread.guild.get_member(bot.user.id) if thread.guild else None
            except Exception:
                closer = None
            closer = closer or bot.user
        if closer is None:
            logger.warning("Stale ticket #%s: no closer available", t_id)
            continue

        assigned_name = None
        if row["assigned_to"] and thread.guild:
            staff = thread.guild.get_member(int(row["assigned_to"]))
            assigned_name = staff.display_name if staff else str(row["assigned_to"])

        result = await close_ticket_with_transcript(
            bot,
            thread,
            closer,  # type: ignore[arg-type]
            ticket_id=t_id,
            creator_user_id=int(row["user_id"]),
            creator_name=row["username"] or "user",
            subject=row["subject"] or "No subject",
            priority=row["priority"] or "Normal",
            assigned_staff=assigned_name,
            opened_at=row["created_at"] or "",
            ticket_number=t_id,
            close_reason=STALE_CLOSE_REASON.format(days=days),
        )
        if result.get("transcript_status") != "delivered":
            logger.warning("Stale ticket #%s transcript failed; thread kept for retry", t_id)
            continue
        try:
            await log_event(
                "ticket_closed",
                user_id=getattr(closer, "id", 0),
                username=getattr(closer, "display_name", "bot"),
                guild_id=thread.guild.id if thread.guild else None,
                channel_id=ch_id,
                detail=f"Ticket #{t_id} auto-closed after {days} days with no reply: {row['subject'] or 'No subject'}",
            )
        except Exception:
            logger.exception("Failed to log stale ticket close")
        await _lock_and_archive_thread(thread)
        closed.append(t_id)
    return closed


# ---------------------------------------------------------------------------
# Cog
# ---------------------------------------------------------------------------


class TicketSystemCog(commands.Cog):
    """Complete ticket system with support panel, modals, and private channels."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._stale_task: tasks.Loop | None = None

    async def cog_load(self) -> None:
        interval = max(60, int(config.ticket_poll_seconds))
        self._stale_task = tasks.loop(seconds=interval)(self._stale_loop)
        self._stale_task.start()

    async def cog_unload(self) -> None:
        if self._stale_task:
            self._stale_task.cancel()

    async def _stale_loop(self) -> None:
        try:
            closed = await close_stale_tickets(self.bot)
            if closed:
                logger.info("Auto-closed stale tickets: %s", closed)
        except Exception:
            logger.exception("Stale ticket check failed")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Track the last human reply time for open thread tickets."""
        try:
            if message.author.bot:
                return
            channel = message.channel
            if not isinstance(channel, discord.Thread):
                return
            db = await get_db()
            cursor = await db.execute(
                "UPDATE tickets SET last_activity_at = ? WHERE channel_id = ? AND status = 'open' AND is_thread = 1",
                (utc_now_iso(), channel.id),
            )
            await db.commit()
            if cursor.rowcount:
                logger.debug("Ticket thread %s activity recorded", channel.id)
        except Exception:
            logger.exception("Failed to record ticket thread activity")

    @app_commands.command(
        name="setup-support-panel",
        description="Create the persistent support panel in this channel.",
    )
    @app_commands.default_permissions(administrator=True)
    async def setup_support_panel(self, interaction: discord.Interaction) -> None:
        """Create a persistent support panel with buttons."""
        if not isinstance(interaction.user, discord.Member) or not _is_staff(interaction.user):
            await interaction.response.send_message(
                "You need Administrator permissions to set up the support panel.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="OPS ROOM Support",
            description=(
                "Need assistance? Create a ticket and our team will help you.\n\n"
                "**Create Support Ticket** - Opens a private thread that only you and the support team can see.\n"
                "**Report Bug** - Report a problem with OPS ROOM software."
            ),
            color=0x2563EB,
        )
        embed.set_footer(text="OPS ROOM Operations Platform")

        view = SupportPanelView()
        await interaction.channel.send(embed=embed, view=view)  # type: ignore[union-attr]

        await interaction.response.send_message(
            "Support panel created in this channel.",
            ephemeral=True,
        )

    @app_commands.command(
        name="support",
        description="Create a support ticket.",
    )
    async def support(self, interaction: discord.Interaction) -> None:
        """Open the support ticket modal."""
        await interaction.response.send_modal(SupportTicketModal())

    @app_commands.command(
        name="bug",
        description="Report a bug in OPS ROOM.",
    )
    async def bug(self, interaction: discord.Interaction) -> None:
        """Open the bug report modal."""
        await interaction.response.send_modal(BugReportModal())


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketSystemCog(bot))
    logger.info("Ticket system cog loaded.")
