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

import asyncio
import logging
import time
from typing import Any

import aiohttp

from bot.config import config
from bot.database import get_db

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
            try:
                await send_pro_welcome(bot, uid)
            except Exception:
                logger.exception("Pro welcome failed for %s", uid)
    if result["checked"]:
        logger.info(
            "Pro role sync: %s active, %s role(s) added, %s failed",
            result["checked"],
            result["added"],
            result["failed"],
        )
    return result


# ---------------------------------------------------------------------------
# Pro channel messages: welcome and career rank-up
# ---------------------------------------------------------------------------

PRO_WELCOME = "Welcome to Pro, {mention}."
# Minimum seconds between Pro channel posts. A startup role sync burst is
# spread out instead of posting many welcomes at once.
PRO_POST_MIN_INTERVAL_SECONDS = 2.0
_post_lock: asyncio.Lock | None = None
_last_post_at = 0.0
# Rank-up posts go to #career-ladder (public, read-only for members), never to
# #pro. The Pro welcome stays in #pro. See services/career.py and rank_card.py.


def resolve_pro_channel(bot):
    """Return the Pro text channel by configured ID or name. No permissions work."""
    guild = bot.get_guild(config.guild_id)
    channel = None
    channel_id = int(getattr(config, "pro_channel_id", 0) or 0)
    if channel_id:
        if hasattr(bot, "get_channel"):
            channel = bot.get_channel(channel_id)
        if channel is None and guild is not None and hasattr(guild, "get_channel"):
            channel = guild.get_channel(channel_id)
    if channel is None and guild is not None:
        pro_name = str(getattr(config, "pro_channel_name", "pro") or "pro")
        for candidate in list(getattr(guild, "text_channels", []) or []):
            if getattr(candidate, "name", None) == pro_name:
                channel = candidate
                break
    return channel


def resolve_career_channel(bot):
    """Return the career ladder text channel by configured ID or name. No permissions work."""
    guild = bot.get_guild(config.guild_id)
    channel = None
    channel_id = int(getattr(config, "career_ladder_channel_id", 0) or 0)
    if channel_id:
        if hasattr(bot, "get_channel"):
            channel = bot.get_channel(channel_id)
        if channel is None and guild is not None and hasattr(guild, "get_channel"):
            channel = guild.get_channel(channel_id)
    if channel is None and guild is not None:
        want = str(getattr(config, "career_ladder_channel_name", "career-ladder") or "career-ladder")
        for candidate in list(getattr(guild, "text_channels", []) or []):
            if getattr(candidate, "name", None) == want:
                channel = candidate
                break
    return channel


async def _pro_send(channel, message: str = None, **kwargs):
    """Send one channel message, keeping a gap between posts.

    Accepts the normal channel.send keyword arguments (file, allowed_mentions).
    """
    global _post_lock, _last_post_at
    interval = float(PRO_POST_MIN_INTERVAL_SECONDS or 0)
    payload: dict[str, Any] = dict(kwargs)
    if message is not None:
        payload["content"] = message
    if interval <= 0:
        return await channel.send(**payload)
    if _post_lock is None:
        _post_lock = asyncio.Lock()
    async with _post_lock:
        wait = interval - (time.monotonic() - _last_post_at)
        if wait > 0:
            await asyncio.sleep(wait)
        sent = await channel.send(**payload)
        _last_post_at = time.monotonic()
        return sent


async def _ensure_pro_welcome_table(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS pro_welcomes (
            discord_id INTEGER PRIMARY KEY,
            welcomed_at TEXT NOT NULL
        )
        """
    )
    await db.commit()


async def send_pro_welcome(bot, discord_id: int) -> dict[str, Any]:
    """Post one welcome message in the Pro channel the first time a member gets Pro.

    Idempotent per Discord ID via the bot DB (pro_welcomes). Never raises:
    a missing channel or Discord error is logged and returned as skipped.
    """
    try:
        uid = int(discord_id)
    except (TypeError, ValueError):
        return {"ok": False, "skipped": "bad_discord_id"}
    if uid <= 0:
        return {"ok": False, "skipped": "bad_discord_id"}

    channel = resolve_pro_channel(bot)
    if channel is None or not hasattr(channel, "send"):
        logger.warning("Pro welcome for %s skipped: Pro channel not found", uid)
        return {"ok": False, "skipped": "no_pro_channel", "discord_id": uid}

    db = await get_db()
    try:
        await _ensure_pro_welcome_table(db)
        cur = await db.execute("SELECT 1 FROM pro_welcomes WHERE discord_id = ?", (uid,))
        if await cur.fetchone() is not None:
            return {"ok": True, "skipped": "already_welcomed", "discord_id": uid}
        message = PRO_WELCOME.format(mention=f"<@{uid}>")
        try:
            sent = await _pro_send(channel, message)
        except Exception as exc:
            logger.warning("Pro welcome for %s failed: %s", uid, exc.__class__.__name__)
            return {"ok": False, "skipped": "send_failed", "discord_id": uid}
        from bot.utils.helpers import utc_now_iso

        await db.execute(
            "INSERT OR IGNORE INTO pro_welcomes(discord_id, welcomed_at) VALUES (?, ?)",
            (uid, utc_now_iso()),
        )
        await db.commit()
        logger.info("Pro welcome posted in #%s for %s", getattr(channel, "name", "pro"), uid)
        return {"ok": True, "sent": True, "discord_id": uid, "message_id": getattr(sent, "id", None)}
    except Exception as exc:
        logger.warning("Pro welcome for %s skipped: %s", uid, exc.__class__.__name__)
        return {"ok": False, "skipped": "error", "discord_id": uid}


CAREER_PUBLIC_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS career_public (
    discord_id INTEGER PRIMARY KEY,
    rank_id TEXT NOT NULL,
    airline TEXT NOT NULL DEFAULT '',
    airline_code TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
)
"""


async def _ensure_career_table(db) -> None:
    await db.execute(CAREER_PUBLIC_TABLE_SQL)
    await db.commit()


async def get_public_rank(db, discord_id: int) -> str:
    """Highest rank already posted for this member ("" when none)."""
    await _ensure_career_table(db)
    cur = await db.execute("SELECT rank_id FROM career_public WHERE discord_id = ?", (int(discord_id),))
    row = await cur.fetchone()
    return str(row["rank_id"]) if row is not None else ""


def _career_candidates(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect career profiles from a career_rank payload.

    Supported shapes (old admin-api and new):
      * {"profiles": [{rank_id, airline, airline_code, progress}, ...]}
      * {"to_rank": ..., "airline": ..., "airline_code": ..., "progress": ...}
      * {"profile": {rank_id, airline, ...}}
      * legacy {"from_rank": ..., "to_rank": ...}  (no airline: cannot post)
    """
    candidates: list[dict[str, Any]] = []
    raw_profiles = payload.get("profiles")
    if isinstance(raw_profiles, list):
        candidates.extend(item for item in raw_profiles if isinstance(item, dict))
    nested = payload.get("profile")
    if isinstance(nested, dict):
        candidates.append(nested)
    single = {
        key: payload.get(key)
        for key in (
            "rank_id", "rank", "to_rank", "new_rank_id", "contract_rank",
            "airline", "airline_name", "airline_code", "airline_icao",
            "progress", "percent", "profile_id", "profile_name",
        )
        if payload.get(key) is not None
    }
    if single:
        candidates.append(single)
    return candidates


async def post_career_rank_up(bot, payload: dict[str, Any]) -> dict[str, Any]:
    """Post one career rank-up in #career-ladder with the rank card.

    The public rank is the HIGHEST rank across all career profiles in the
    payload (or the single new rank when no profile list is sent). It is never
    lowered by a new profile: the highest rank already posted for the member is
    kept in the bot DB (career_public) and any lower or equal rank is skipped.
    The airline named is the airline where that rank was earned.

    Raises ValueError for an unusable payload or a missing channel, so the
    pending action retries cleanly. A lower/equal rank is not an error.
    """
    from io import BytesIO

    import discord

    from bot.services import career as career_service
    from bot.services import rank_card

    try:
        uid = int(payload.get("discord_id", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("Invalid discord_id in career_rank payload")
    if uid <= 0:
        raise ValueError("Missing discord_id in career_rank payload")

    best = career_service.select_highest_profile(_career_candidates(payload))
    if best is None:
        raise ValueError("Unsupported career_rank payload: no known career rank")
    if not best.get("airline"):
        raise ValueError("Career rank-up has no airline (send airline or airline_code in the payload)")

    db = await get_db()
    public_rank = await get_public_rank(db, uid)
    new_index = career_service.rank_index(best["rank_id"])
    if public_rank:
        old_index = career_service.rank_index(public_rank)
        if new_index <= old_index:
            logger.info(
                "Career rank-up for %s skipped: %s is not above the public rank %s",
                uid, best["rank_id"], public_rank,
            )
            return {
                "ok": True, "sent": False, "skipped": "not_higher",
                "discord_id": uid, "to_rank": best["rank_id"], "public_rank": public_rank,
            }

    channel = resolve_career_channel(bot)
    if channel is None or not hasattr(channel, "send"):
        raise ValueError("Career ladder channel not found")

    message = career_service.build_rank_message(f"<@{uid}>", best)
    logo_path = career_service.find_airline_logo(best.get("airline_code") or "")
    png = rank_card.render_rank_card(best, logo_path)
    file = discord.File(BytesIO(png), filename=f"career-{best['rank_id']}.png")
    allowed = discord.AllowedMentions(
        users=[discord.Object(id=uid)], roles=[], everyone=False, replied_user=False,
    )
    sent = await _pro_send(channel, message, file=file, allowed_mentions=allowed)

    from bot.utils.helpers import utc_now_iso

    await db.execute(
        "INSERT INTO career_public(discord_id, rank_id, airline, airline_code, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(discord_id) DO UPDATE SET rank_id = excluded.rank_id, "
        "airline = excluded.airline, airline_code = excluded.airline_code, updated_at = excluded.updated_at",
        (uid, best["rank_id"], best.get("airline") or "", best.get("airline_code") or "", utc_now_iso()),
    )
    await db.commit()
    logger.info(
        "Career rank-up posted in #%s for %s (%s at %s, logo %s)",
        getattr(channel, "name", "career-ladder"), uid, best["rank_id"], best.get("airline"),
        "yes" if logo_path else "missing",
    )
    return {
        "ok": True,
        "sent": True,
        "discord_id": uid,
        "to_rank": best["rank_id"],
        "airline": best.get("airline"),
        "airline_code": best.get("airline_code"),
        "message_id": getattr(sent, "id", None),
    }


# ---------------------------------------------------------------------------
# Round 5: gift Pro to current Discord members (prepared, owner runs it)
# ---------------------------------------------------------------------------

GIFT_SOURCE = "gift_members_2026_12"
GIFT_DM_TEXT = (
    "OPS ROOM Pro is our gift to members of the Discord server.\n"
    "Your licence key: {key}\n"
    "Activate it in OPS ROOM under Licence & Pro. It works on up to 6 PCs."
)
GIFT_DM_INTERVAL_SECONDS = 1.0
_gift_dm_lock: asyncio.Lock | None = None
_last_gift_dm_at = 0.0


def is_staff_member(member) -> bool:
    """Staff = owner, administrator, manage-messages permission, or moderator role."""
    uid = int(getattr(member, "id", 0) or 0)
    if uid and uid == int(getattr(config, "owner_user_id", 0) or 0):
        return True
    perms = getattr(member, "guild_permissions", None)
    if getattr(perms, "administrator", False) or getattr(perms, "manage_messages", False):
        return True
    mod_id = int(getattr(config, "moderator_role_id", 0) or 0)
    if mod_id:
        for role in list(getattr(member, "roles", []) or []):
            if int(getattr(role, "id", 0) or 0) == mod_id:
                return True
    return False


def gift_candidates(guild, skip_staff: bool = False) -> list[dict[str, Any]]:
    """Human members of the guild, bots removed, staff optional. Sorted by name/id."""
    out: list[dict[str, Any]] = []
    for member in list(getattr(guild, "members", []) or []):
        if getattr(member, "bot", False):
            continue
        if skip_staff and is_staff_member(member):
            continue
        uid = int(getattr(member, "id", 0) or 0)
        if uid <= 0:
            continue
        name = str(getattr(member, "display_name", None) or getattr(member, "name", "") or "").strip()[:100]
        out.append({"discord_id": uid, "name": name})
    out.sort(key=lambda m: (m["name"].lower(), m["discord_id"]))
    return out


async def dry_run_gift_members(members: list[dict[str, Any]]) -> dict[str, Any]:
    """Ask admin-api who would get a gift key. Writes nothing."""
    return await _request_json("POST", "/api/pro/gift/dry-run", body={"members": members})


async def apply_gift_members(members: list[dict[str, Any]]) -> dict[str, Any]:
    """Ask admin-api to mint and link gift licences. Idempotent; returns keys once."""
    return await _request_json(
        "POST",
        "/api/pro/gift/apply",
        body={"members": members, "source": GIFT_SOURCE},
    )


async def send_gift_dm(member, key: str):
    """Send the one short gift DM with the key, spaced out for bursts."""
    global _gift_dm_lock, _last_gift_dm_at
    text = GIFT_DM_TEXT.format(key=key)
    interval = float(GIFT_DM_INTERVAL_SECONDS or 0)
    if interval <= 0:
        return await member.send(text)
    if _gift_dm_lock is None:
        _gift_dm_lock = asyncio.Lock()
    async with _gift_dm_lock:
        wait = interval - (time.monotonic() - _last_gift_dm_at)
        if wait > 0:
            await asyncio.sleep(wait)
        sent = await member.send(text)
        _last_gift_dm_at = time.monotonic()
        return sent
