"""OPS CONTROL - Release Auto-Post Service

Posts a new OPS ROOM version once in the announcement channel.

Sources:
  * https://opsroom.live/api/update.json   (latest_version + notes)
  * GitHub latest release                   (tag + body)

The newest version wins. The changelog comes from update.json notes, then the
GitHub release body, then the website release history for that version.

De-duplication: the ``release_autopost`` table holds one row per handled
version. The first run records the current version as a baseline without
posting, so a restart never re-announces the release that is already live.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from bot.api import fetch_opsroom_public_releases, fetch_opsroom_releases_manifest
from bot.config import config
from bot.database import get_db
from bot.services.github_release import check_latest_release
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.services.release_autopost")

DOWNLOADS_URL = "https://opsroom.live/downloads"
NOTES_LIMIT = 3500


def _version_key(version: str) -> tuple[int, ...]:
    """Parse '0.25.1' / 'v0.25.1' into a comparable numeric tuple."""
    parts: list[int] = []
    for chunk in str(version or "").lstrip("v").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    parts += [0] * (3 - len(parts))
    return tuple(parts[:3])


def _clean_version(value: Any) -> str:
    return str(value or "").strip().lstrip("vV").strip()


def _format_notes(markdown: str, limit: int = NOTES_LIMIT) -> str:
    """Reuse the releases cog markdown converter (imported late: no cycle)."""
    try:
        from bot.cogs.releases import format_notes_for_discord

        return format_notes_for_discord(markdown or "", limit=limit)
    except Exception:
        text = (markdown or "").strip()
        return text[:limit] if len(text) <= limit else text[:limit].rstrip() + "\u2026"


async def get_recorded_versions() -> list[str]:
    """Versions already handled (baseline or posted), newest row last."""
    db = await get_db()
    cur = await db.execute("SELECT version FROM release_autopost")
    rows = await cur.fetchall()
    return [str(r["version"]) for r in rows if r["version"]]


async def _claim_version(version: str, channel_id: int, source: str) -> bool:
    """Insert the dedupe row before sending. False when already claimed."""
    db = await get_db()
    cur = await db.execute(
        "INSERT OR IGNORE INTO release_autopost (version, posted_at, channel_id, source) "
        "VALUES (?, ?, ?, ?)",
        (version, utc_now_iso(), channel_id, source),
    )
    await db.commit()
    return cur.rowcount > 0


async def _release_claim(version: str) -> None:
    db = await get_db()
    await db.execute("DELETE FROM release_autopost WHERE version = ?", (version,))
    await db.commit()


async def _save_message(version: str, channel_id: int, message_id: int) -> None:
    db = await get_db()
    await db.execute(
        "UPDATE release_autopost SET channel_id = ?, message_id = ? WHERE version = ?",
        (channel_id, message_id, version),
    )
    await db.commit()


async def _fetch_candidates() -> tuple[str, str, str, str, str]:
    """Return the newest release as (version, notes, github_url, download_url, source)."""
    manifest_version = ""
    manifest_notes = ""
    manifest_download = ""
    try:
        manifest = await fetch_opsroom_releases_manifest()
        if isinstance(manifest, dict):
            manifest_version = _clean_version(manifest.get("latest_version") or manifest.get("version"))
            manifest_notes = str(manifest.get("notes") or manifest.get("message") or "").strip()
            manifest_download = str(manifest.get("download_url") or manifest.get("url") or "").strip()
    except Exception as exc:
        logger.debug("Release auto-post: update.json fetch failed: %s", exc)

    github_version = ""
    github_notes = ""
    github_url = ""
    try:
        info = await check_latest_release()
        if info is not None and info.version:
            github_version = _clean_version(info.version)
            github_notes = str(info.body or "").strip()
            github_url = str(info.url or "").strip()
    except Exception as exc:
        logger.debug("Release auto-post: GitHub release fetch failed: %s", exc)

    if not manifest_version and not github_version:
        return "", "", "", "", ""
    if github_version and (not manifest_version or _version_key(github_version) > _version_key(manifest_version)):
        version = github_version
        notes = github_notes or manifest_notes
        source = "github"
    elif manifest_version and github_version and _version_key(manifest_version) == _version_key(github_version):
        version = manifest_version
        notes = manifest_notes or github_notes
        source = "both"
    else:
        version = manifest_version
        notes = manifest_notes or github_notes
        source = "update.json"

    if not notes:
        # Best effort: the website release history carries the full notes.
        try:
            data = await fetch_opsroom_public_releases()
            for entry in (data or {}).get("releases") or []:
                if _version_key(_clean_version(entry.get("version"))) == _version_key(version):
                    notes = str(entry.get("notes") or "").strip()
                    break
        except Exception as exc:
            logger.debug("Release auto-post: release history fetch failed: %s", exc)

    return version, notes, github_url, manifest_download, source


def _build_embed(version: str, notes: str, github_url: str, download_url: str) -> discord.Embed:
    description = _format_notes(notes) or "A new OPS ROOM release is available."
    embed = discord.Embed(
        title=f"OPS ROOM v{version} released",
        description=description,
        color=0x2563EB,
        url=DOWNLOADS_URL,
    )
    embed.add_field(name="Version", value=version, inline=True)
    embed.add_field(name="Download", value=f"[Download OPS ROOM]({DOWNLOADS_URL})", inline=True)
    if github_url:
        embed.add_field(name="Release page", value=f"[GitHub release]({github_url})", inline=False)
    if download_url:
        embed.add_field(name="Direct download", value=f"[Installer]({download_url})", inline=False)
    embed.set_footer(text="OPS ROOM Release System")
    return embed


class _ReleaseLinkView(discord.ui.View):
    """One link button under each release auto-post: the download page."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Button(
                label="Download / Update",
                style=discord.ButtonStyle.link,
                url=DOWNLOADS_URL,
            )
        )


def _find_pro_role(guild: Any) -> Any | None:
    if guild is None:
        return None
    getter = getattr(guild, "get_role", None)
    if config.pro_role_id and callable(getter):
        role = getter(config.pro_role_id)
        if role is not None:
            return role
    for role in getattr(guild, "roles", []) or []:
        if getattr(role, "name", None) == config.pro_role_name:
            return role
    return None


def _find_pro_channel(bot: Any, guild: Any) -> Any | None:
    getter = getattr(bot, "get_channel", None)
    if config.pro_channel_id and callable(getter):
        channel = getter(config.pro_channel_id)
        if isinstance(channel, discord.TextChannel):
            return channel
    for channel in getattr(guild, "text_channels", []) or []:
        if getattr(channel, "name", None) == config.pro_channel_name and isinstance(channel, discord.TextChannel):
            return channel
    return None


async def _ping_pro(bot: Any, embed: discord.Embed, version: str) -> None:
    """Best-effort Pro update ping in the Pro channel. Never fails the post."""
    try:
        guild = bot.get_guild(config.guild_id) if config.guild_id else None
        role = _find_pro_role(guild)
        channel = _find_pro_channel(bot, guild)
        if role is None or channel is None:
            return
        await channel.send(content=f"<@&{role.id}>", embed=embed)
        logger.info("Release auto-post: Pro ping for v%s sent in #%s", version, getattr(channel, "name", "?"))
    except Exception:
        logger.exception("Release auto-post: Pro ping failed (release post kept)")


async def check_and_announce(bot: Any) -> dict[str, Any]:
    """Post the newest release once. Safe to call on every poll and restart."""
    version, notes, github_url, download_url, source = await _fetch_candidates()
    if not version:
        return {"posted": False, "skipped": "no_data"}

    recorded = await get_recorded_versions()
    if not recorded:
        # First run: baseline the current version without announcing it.
        await _claim_version(version, config.discord_announcement_channel or 0, f"baseline:{source}")
        logger.info("Release auto-post: baseline recorded at v%s", version)
        return {"posted": False, "baseline": version}

    if version in recorded:
        return {"posted": False, "skipped": "already_posted", "version": version}
    highest = max(recorded, key=_version_key)
    if _version_key(version) <= _version_key(highest):
        return {"posted": False, "skipped": "older", "version": version}

    channel_id = config.discord_announcement_channel
    if not channel_id or not await _claim_version(version, channel_id, source):
        if not channel_id:
            return {"posted": False, "skipped": "no_channel_config"}
        return {"posted": False, "skipped": "already_posted", "version": version}

    channel = bot.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        await _release_claim(version)
        logger.warning("Release auto-post: announcement channel %s not found", channel_id)
        return {"posted": False, "skipped": "no_channel", "version": version}

    embed = _build_embed(version, notes, github_url, download_url)
    try:
        msg = await channel.send(embed=embed, view=_ReleaseLinkView())
    except Exception as exc:
        await _release_claim(version)
        logger.exception("Release auto-post: send failed for v%s", version)
        return {"posted": False, "error": str(exc), "version": version}

    await _save_message(version, channel_id, int(getattr(msg, "id", 0) or 0))
    logger.info("Release auto-post: v%s posted in #%s", version, getattr(channel, "name", channel_id))

    # Reply once to each bug tagged Fixed in the bug forum for this release.
    notified: list[int] = []
    try:
        from bot.services.bug_fixes import notify_fixed_bugs

        notified = await notify_fixed_bugs(bot, version)
    except Exception:
        logger.exception("Release auto-post: bug fix closure failed (release post kept)")

    await _ping_pro(bot, embed, version)
    return {
        "posted": True,
        "version": version,
        "message_id": int(getattr(msg, "id", 0) or 0),
        "bugs_notified": notified,
    }
