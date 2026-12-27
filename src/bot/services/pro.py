"""OPS CONTROL - OPS ROOM Pro Discord access service.

Links a paid OPS ROOM Pro order to a Discord account and keeps the Pro role
in sync:

    /pro redeem <licence key> -> admin-api /api/stripe/discord/redeem
        (verifies the Stripe payment, binds the Discord ID to the order)
        -> Pro role is added here.

    Refund / chargeback -> admin-api webhook marks the order revoked and
        enqueues pending_actions 'pro_role' {discord_id, action: 'remove'}
        -> the dispatcher calls apply_pro_role(..., add=False).

The licence key is sent to the admin-api only. It is never logged or stored
in the bot database.
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from bot.config import config

logger = logging.getLogger("ops_control.services.pro")

PRO_ROLE_COLOR = 0xE8B44A  # calm gold: stands out next to the member name
_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)


class ProApiError(Exception):
    """The admin-api could not be reached or returned an unusable reply."""


class ProRoleSetupError(Exception):
    """The Discord server is not ready for the Pro role / channel yet."""


# ---------------------------------------------------------------------------
# admin-api calls (shared bearer token: ADMIN_API_TOKEN)
# ---------------------------------------------------------------------------


def _base_url() -> str:
    return (config.admin_api_base_url or "https://admin.opsroom.live").rstrip("/")


async def _request_json(method: str, path: str, *, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call the admin-api with the shared bot token. Raises ProApiError."""
    token = (config.admin_api_token or "").strip()
    if not token:
        raise ProApiError("ADMIN_API_TOKEN is not configured")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    url = _base_url() + path
    try:
        async with aiohttp.ClientSession(timeout=_HTTP_TIMEOUT) as session:
            async with session.request(method, url, json=body, headers=headers) as resp:
                if resp.status >= 500:
                    raise ProApiError(f"admin-api HTTP {resp.status}")
                if resp.status == 401:
                    raise ProApiError("admin-api rejected the bot token")
                data = await resp.json(content_type=None)
    except ProApiError:
        raise
    except Exception as exc:  # network / JSON errors
        raise ProApiError(f"admin-api request failed: {exc.__class__.__name__}") from exc
    if not isinstance(data, dict):
        raise ProApiError("admin-api returned an unexpected body")
    return data


async def redeem_key(discord_id: int, key: str) -> dict[str, Any]:
    """Ask the admin-api to verify and bind a licence key to this Discord ID."""
    if not (config.admin_api_token or "").strip():
        return {"ok": False, "error": "not_configured"}
    return await _request_json(
        "POST",
        "/api/stripe/discord/redeem",
        body={"key": (key or "").strip().upper(), "discord_id": int(discord_id)},
    )


async def fetch_status(discord_id: int) -> dict[str, Any]:
    """Return the caller's Pro state from the admin-api."""
    if not (config.admin_api_token or "").strip():
        raise ProApiError("ADMIN_API_TOKEN is not configured")
    return await _request_json("GET", f"/api/stripe/discord/status?discord_id={int(discord_id)}")


async def fetch_pro_members() -> list[int]:
    """Return the Discord IDs that currently hold an active Pro order."""
    data = await _request_json("GET", "/api/stripe/discord/members")
    ids: list[int] = []
    for raw in data.get("discord_ids") or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            ids.append(value)
    return ids


# ---------------------------------------------------------------------------
# Discord role / channel setup
# ---------------------------------------------------------------------------


def _get_guild(bot):
    guild = bot.get_guild(config.guild_id)
    if guild is None:
        raise ProRoleSetupError(
            f"Discord server {config.guild_id} not found. Check GUILD_ID and that the bot is in the server."
        )
    return guild


def resolve_pro_role(guild):
    """Find the Pro role by configured ID, else by name (PRO_ROLE_NAME)."""
    role_id = int(getattr(config, "pro_role_id", 0) or 0)
    if role_id and hasattr(guild, "get_role"):
        role = guild.get_role(role_id)
        if role is not None:
            return role
    name = str(getattr(config, "pro_role_name", "Pro") or "Pro")
    for role in list(getattr(guild, "roles", []) or []):
        if getattr(role, "name", None) == name:
            return role
    return None


def _role_setup_help() -> str:
    name = str(getattr(config, "pro_role_name", "Pro") or "Pro")
    return (
        f"No usable Pro role. In Discord, create a role named \"{name}\", give the bot the "
        f"Manage Roles permission, and move the bot's role above \"{name}\" "
        f"(or set PRO_ROLE_ID to the role ID)."
    )


async def ensure_pro_role(bot):
    """Return the Pro role, creating it when the bot has Manage Roles."""
    guild = _get_guild(bot)
    role = resolve_pro_role(guild)
    if role is not None:
        return role
    me = getattr(guild, "me", None)
    perms = getattr(me, "guild_permissions", None)
    if not getattr(perms, "manage_roles", False):
        raise ProRoleSetupError(_role_setup_help())
    try:
        role = await guild.create_role(
            name=str(getattr(config, "pro_role_name", "Pro") or "Pro"),
            colour=discord_colour(PRO_ROLE_COLOR),
            hoist=True,
            mentionable=True,
            reason="OPS ROOM Pro role",
        )
    except Exception as exc:
        raise ProRoleSetupError(_role_setup_help() + f" ({exc.__class__.__name__})") from exc
    logger.info("Created Discord Pro role %r (id %s)", getattr(role, "name", "?"), getattr(role, "id", "?"))
    return role


def discord_colour(value: int):
    import discord

    return discord.Colour(value)


async def apply_pro_role(bot, discord_id: int, add: bool, reason: str = "OPS ROOM Pro") -> dict[str, Any]:
    """Add or remove the Pro role for one member (idempotent).

    Returns a small result dict. Raises ProRoleSetupError when the role
    cannot be created or managed (missing permission / role position).
    """
    try:
        uid = int(discord_id)
    except (TypeError, ValueError):
        return {"ok": False, "skipped": "bad_discord_id"}
    if uid <= 0:
        return {"ok": False, "skipped": "bad_discord_id"}

    guild = _get_guild(bot)
    member = guild.get_member(uid) if hasattr(guild, "get_member") else None
    if member is None:
        try:
            member = await guild.fetch_member(uid)
        except Exception:
            member = None
    if member is None:
        return {"ok": False, "skipped": "not_in_guild", "discord_id": uid}

    role = resolve_pro_role(guild)
    if role is None:
        if not add:
            return {"ok": True, "changed": False, "skipped": "no_role", "discord_id": uid}
        role = await ensure_pro_role(bot)

    held = role in list(getattr(member, "roles", []) or [])
    if add and held:
        return {"ok": True, "changed": False, "role_id": getattr(role, "id", None), "discord_id": uid, "action": "add"}
    if not add and not held:
        return {"ok": True, "changed": False, "role_id": getattr(role, "id", None), "discord_id": uid, "action": "remove"}

    try:
        if add:
            await member.add_roles(role, reason=reason)
        else:
            await member.remove_roles(role, reason=reason)
    except Exception as exc:
        import discord

        if isinstance(exc, discord.Forbidden):
            raise ProRoleSetupError(
                "The bot cannot change the Pro role. Give the bot Manage Roles and move its role "
                f"above \"{getattr(config, 'pro_role_name', 'Pro')}\"."
            ) from exc
        raise
    logger.info(
        "%s Pro role %r %s %s",
        "Added" if add else "Removed",
        getattr(role, "name", "?"),
        "to" if add else "from",
        uid,
    )
    return {"ok": True, "changed": True, "role_id": getattr(role, "id", None), "discord_id": uid, "action": "add" if add else "remove"}


async def ensure_pro_channel(bot):
    """Make the Pro-only text channel exist and be limited to the Pro role.

    Returns the channel when available, else None (logs exactly what the
    owner must create). Never raises for missing permissions.
    """
    guild = bot.get_guild(config.guild_id)
    if guild is None:
        return None
    pro_name = str(getattr(config, "pro_channel_name", "pro") or "pro")
    channel = None
    channel_id = int(getattr(config, "pro_channel_id", 0) or 0)
    if channel_id:
        channel = guild.get_channel(channel_id) if hasattr(guild, "get_channel") else None
        if channel is None:
            channel = bot.get_channel(channel_id)
    if channel is None:
        for candidate in list(getattr(guild, "text_channels", []) or []):
            if getattr(candidate, "name", None) == pro_name:
                channel = candidate
                break

    role = resolve_pro_role(guild)
    default_role = getattr(guild, "default_role", None)
    me = getattr(guild, "me", None)
    perms = getattr(me, "guild_permissions", None)

    if channel is None:
        if role is None or not getattr(perms, "manage_channels", False):
            logger.warning(
                "Pro channel not created. In Discord, create a text channel named %r that only the Pro role can see "
                "(and set PRO_CHANNEL_ID), or give the bot Manage Channels and Manage Roles.",
                pro_name,
            )
            return None
        try:
            import discord

            overwrites = {}
            if default_role is not None:
                overwrites[default_role] = discord.PermissionOverwrite(view_channel=False)
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, add_reactions=True
            )
            channel = await guild.create_text_channel(
                pro_name, overwrites=overwrites, reason="OPS ROOM Pro channel"
            )
            logger.info("Created Pro-only channel #%s (id %s)", pro_name, getattr(channel, "id", "?"))
        except Exception as exc:
            logger.warning(
                "Could not create the Pro channel #%s (%s). Create it in Discord and allow only the Pro role, "
                "or set PRO_CHANNEL_ID.",
                pro_name,
                exc.__class__.__name__,
            )
            return None
        return channel

    if role is None:
        logger.warning(
            "Pro channel #%s exists but there is no Pro role yet. %s",
            getattr(channel, "name", pro_name),
            _role_setup_help(),
        )
        return channel
    if not getattr(perms, "manage_channels", False):
        logger.warning(
            "Pro channel #%s exists but the bot cannot manage its permissions. Make sure @everyone cannot view it "
            "and the Pro role can. Give the bot Manage Channels to let it keep this in sync.",
            getattr(channel, "name", pro_name),
        )
        return channel
    try:
        import discord

        overwrites = dict(getattr(channel, "overwrites", {}) or {})
        changed = False
        if default_role is not None:
            current = overwrites.get(default_role)
            if current is None or getattr(current, "view_channel", None) is not False:
                await channel.set_permissions(default_role, view_channel=False, reason="OPS ROOM Pro channel")
                changed = True
        current = overwrites.get(role)
        if (
            current is None
            or getattr(current, "view_channel", None) is not True
            or getattr(current, "send_messages", None) is not True
            or getattr(current, "read_message_history", None) is not True
        ):
            await channel.set_permissions(
                role,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                add_reactions=True,
                reason="OPS ROOM Pro channel",
            )
            changed = True
        if changed:
            logger.info("Updated permissions on Pro channel #%s", getattr(channel, "name", pro_name))
        else:
            logger.info("Pro channel #%s ready (Pro role only)", getattr(channel, "name", pro_name))
    except Exception as exc:
        logger.warning(
            "Could not update permissions on Pro channel #%s (%s). Check that @everyone cannot view it and the Pro role can.",
            getattr(channel, "name", pro_name),
            exc.__class__.__name__,
        )
    return channel


async def reconcile_pro_roles(bot) -> dict[str, Any]:
    """Startup sync: make sure active Pro members in the guild hold the role.

    Add-only: roles granted by hand or by another system are never removed
    here. Refunds and chargebacks remove roles through pending_actions.
    """
    result = {"checked": 0, "added": 0, "failed": 0}
    try:
        member_ids = await fetch_pro_members()
    except ProApiError as exc:
        logger.debug("Pro member sync skipped: %s", exc)
        return result
    for uid in member_ids:
        result["checked"] += 1
        try:
            outcome = await apply_pro_role(bot, uid, True, reason="OPS ROOM Pro sync")
        except ProRoleSetupError as exc:
            result["failed"] += 1
            logger.warning("%s", exc)
            break
        except Exception:
            result["failed"] += 1
            logger.exception("Pro role sync failed for %s", uid)
            continue
        if outcome.get("changed"):
            result["added"] += 1
    if result["checked"]:
        logger.info(
            "Pro role sync: %s active, %s role(s) added, %s failed",
            result["checked"],
            result["added"],
            result["failed"],
        )
    return result
