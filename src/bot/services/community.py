"""OPS CONTROL - Community Flight Events Service

Dispatches takeoff/landing events from the OPS ROOM desktop app to Discord,
mirrors them into ``flight_logs`` for the leaderboard, generates the
post-landing PIREP card, and emits personal-best / milestone pings.

Privacy: only flight data is handled (callsign, aircraft, route, landing
metrics). The Discord user is resolved by the admin API into ``discord_id``
before the action is enqueued; nothing personal is collected here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import discord

from bot.config import config
from bot.database import get_db
from bot.services.dynamic_roles import apply_butter_if_earned, apply_now_flying
from bot.utils.helpers import resolve_text_channel, utc_now_iso

if TYPE_CHECKING:
    from discord.ext import commands

logger = logging.getLogger("ops_control.services.community")

TAKEOFF_COLOR = 0x059669
LANDING_COLOR = 0x8B5CF6


def _f(value: Any) -> float | None:
    try:
        number = float(value)
        return number if number == number else None  # drop NaN
    except (TypeError, ValueError):
        return None


def _aircraft_label(payload: dict[str, Any]) -> str:
    aircraft = str(payload.get("aircraft") or "").strip()
    registration = str(payload.get("registration") or "").strip()
    if aircraft and registration:
        return f"{aircraft} · {registration}"
    return aircraft or registration or "N/A"


def _route_label(payload: dict[str, Any]) -> str:
    origin = str(payload.get("origin") or "").strip().upper()
    destination = str(payload.get("destination") or "").strip().upper()
    origin_name = str(payload.get("origin_name") or "").strip()
    destination_name = str(payload.get("destination_name") or "").strip()
    if origin and destination:
        label = f"{origin} → {destination}"
        if origin_name and origin_name not in ("N/A", ""):
            label = f"{origin} ({origin_name}) → {destination}"
        if destination_name and destination_name not in ("N/A", ""):
            label = f"{origin} ({origin_name}) → {destination} ({destination_name})"
        return label
    return str(payload.get("route") or "N/A")


async def _already_posted(flight_id: str, event_type: str) -> bool:
    """Return True if this flight+event already has a community_flights row."""
    if not flight_id:
        return False
    db = await get_db()
    cursor = await db.execute(
        "SELECT 1 FROM community_flights WHERE flight_id = ? AND event_type = ? LIMIT 1",
        (flight_id, event_type),
    )
    return await cursor.fetchone() is not None


async def _record_event(payload: dict[str, Any]) -> None:
    """Persist the event for de-duplication and analytics."""
    db = await get_db()
    await db.execute(
        """
        INSERT INTO community_flights
            (discord_id, flight_id, event_type, callsign, aircraft, registration,
             origin, origin_name, destination, destination_name, landing_rate,
             touchdown_g, touchdown_speed, duration_min, score, visibility, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(payload.get("discord_id") or 0),
            str(payload.get("flight_id") or ""),
            str(payload.get("event_type") or "unknown"),
            str(payload.get("callsign") or ""),
            str(payload.get("aircraft") or ""),
            str(payload.get("registration") or ""),
            str(payload.get("origin") or "").upper(),
            str(payload.get("origin_name") or ""),
            str(payload.get("destination") or "").upper(),
            str(payload.get("destination_name") or ""),
            _f(payload.get("landing_rate_fpm")),
            _f(payload.get("touchdown_g")),
            _f(payload.get("touchdown_speed_kts")),
            _f(payload.get("duration_min")),
            _f(payload.get("score")),
            str(payload.get("visibility") or "discord"),
            utc_now_iso(),
        ),
    )
    await db.commit()


async def _mirror_flight_log(payload: dict[str, Any]) -> int | None:
    """Mirror a landing into flight_logs (feeds /logbook + leaderboard)."""
    db = await get_db()
    username = str(payload.get("username") or "pilot")
    cursor = await db.execute(
        """
        INSERT INTO flight_logs
            (user_id, username, callsign, aircraft, departure, arrival, route,
             duration_min, landing_rate, score, registration, touchdown_g,
             visibility, submitted_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(payload.get("discord_id") or 0),
            username,
            str(payload.get("callsign") or ""),
            str(payload.get("aircraft") or ""),
            str(payload.get("origin") or "").upper(),
            str(payload.get("destination") or "").upper(),
            str(payload.get("route") or ""),
            _f(payload.get("duration_min")),
            _f(payload.get("landing_rate_fpm")),
            _f(payload.get("score")),
            str(payload.get("registration") or ""),
            _f(payload.get("touchdown_g")),
            str(payload.get("visibility") or "discord"),
            utc_now_iso(),
        ),
    )
    await db.commit()
    cursor = await db.execute("SELECT last_insert_rowid() AS id")
    row = await cursor.fetchone()
    return int(row["id"]) if row else None


async def _descent_briefing_dm(bot: commands.Bot, payload: dict[str, Any]) -> None:
    """#104: DM the user a compact destination briefing at top-of-descent.

    Best-effort: any missing data (NOAA down, no NOTAMs) degrades to whatever
    is available; nothing here can ever crash the dispatcher. METAR, TAF and
    NOTAMs are fetched independently so one failing source never blanks the
    others.
    """
    discord_id = int(payload.get("discord_id") or 0)
    destination = str(payload.get("destination") or "").strip().upper()
    callsign = str(payload.get("callsign") or "N/A")
    if discord_id <= 0 or len(destination) != 4:
        return
    try:
        user = await bot.fetch_user(discord_id)
    except Exception:
        return
    if user is None:
        return

    metar = taf = notams = None
    try:
        from bot.services.noaa_weather import fetch_noaa_metar

        metar = await fetch_noaa_metar(destination)
    except Exception:
        logger.exception("Descent briefing METAR fetch failed for %s", destination)
    try:
        from bot.services.noaa_weather import fetch_noaa_taf

        taf = await fetch_noaa_taf(destination)
    except Exception:
        logger.exception("Descent briefing TAF fetch failed for %s", destination)
    try:
        from bot.services.notam_service import fetch_notams

        notams = await fetch_notams(destination)
    except Exception:
        logger.debug("Descent briefing NOTAM fetch failed for %s", destination)
    # #118: ATIS - VATSIM live first, ATIS.guru real-world D-ATIS as fallback.
    atis = None
    try:
        from bot.api import fetch_vatsim_atis

        atis = await fetch_vatsim_atis(destination)
    except Exception:
        logger.debug("Descent briefing VATSIM ATIS fetch failed for %s", destination)
    if not atis or not atis.get("atis_message"):
        try:
            from bot.api.atisguru import fetch_atisguru_atis

            atis = await fetch_atisguru_atis(destination)
        except Exception:
            logger.debug("Descent briefing ATIS.guru fetch failed for %s", destination)

    lines: list[str] = []
    if atis and atis.get("atis_message"):
        atis_type = str(atis.get("atis_type") or "ATIS")
        atis_code = atis.get("atis_code")
        atis_head = f"**{atis_type} {destination}**"
        if atis_code:
            atis_head += f" - {atis_code}"
        lines.append(f"{atis_head}\n```{atis.get('atis_message')}```")
    else:
        lines.append(f"**ATIS {destination}** - unavailable")
    if metar and metar.get("raw_text"):
        lines.append(
            f"**METAR {destination}** {metar.get('flight_category') or ''}\n"
            f"```{metar.get('raw_text')}```"
        )
    else:
        lines.append(f"**METAR {destination}** - unavailable")
    if taf and taf.get("raw_text"):
        lines.append(f"**TAF {destination}**\n```{taf.get('raw_text')}```")
    else:
        lines.append(f"**TAF {destination}** - unavailable")
    if notams:
        # All sources (NOTAM DB / NMS proxy / FAA API) already return active
        # NOTAMs only, so keep any row that carries actual text. The row
        # normalizers store the body under "description" (never "text"), so
        # the old type-whitelist + "text" filter silently dropped everything.
        active = [
            n for n in notams
            if (str(n.get("description") or n.get("text") or "").strip()
                not in ("", "No NOTAM text returned."))
        ]
        active = active[:8]
        if active:
            notam_lines = []
            for n in active:
                text = str(n.get("description") or n.get("text") or n.get("notam") or "").strip()
                notam_lines.append(f"• {text[:160]}" if text else "• (no text)")
            lines.append(f"**NOTAMs {destination}** ({len(active)})\n" + "\n".join(notam_lines))
        else:
            lines.append(f"**NOTAMs {destination}** - none active")
    else:
        lines.append(f"**NOTAMs {destination}** - unavailable")

    embed = discord.Embed(
        title=f"📉 Descent briefing - {callsign}",
        description="\n\n".join(lines),
        color=0x38BDF8,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="OPS ROOM · Top of descent")
    try:
        await user.send(embed=embed)
    except Exception:
        logger.debug("Descent briefing DM to %s failed (DMs closed?)", discord_id)


async def dispatch_flight_event(bot: commands.Bot, payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatch a single takeoff/landing/descent event (idempotent)."""
    if not config.community_enabled:
        return {"ok": True, "skipped": "community disabled"}

    event_type = str(payload.get("event_type") or "").lower()
    if event_type not in ("takeoff", "landing", "descent"):
        raise ValueError(f"Unsupported flight event type: {event_type!r}")

    flight_id = str(payload.get("flight_id") or "")
    if await _already_posted(flight_id, event_type):
        logger.info("flight_event %s/%s already posted - skipping", flight_id, event_type)
        return {"ok": True, "skipped": "already_posted"}

    await _record_event(payload)

    # #104: descent events are a private DM briefing, not a channel post.
    if event_type == "descent":
        await _descent_briefing_dm(bot, payload)
        return {"ok": True, "event": event_type}

    # Post to the flights channel (or DM the user if no channel is set).
    channel = await resolve_text_channel(bot, config.flights_channel_id)

    if event_type == "takeoff":
        embed = _takeoff_embed(payload)
        target = channel
    else:
        embed = _landing_embed(payload)
        target = channel
        await _mirror_flight_log(payload)

    if target is not None:
        try:
            await target.send(embed=embed)
        except discord.Forbidden:
            logger.warning("Cannot send flight event to channel %s", target.id)
        except discord.HTTPException:
            logger.exception("Failed to send flight event embed")

    # Dynamic roles: Now Flying after the takeoff post, removed after the
    # landing post; Butter when the app reports a soft landing.
    discord_id = int(payload.get("discord_id") or 0)
    if discord_id > 0:
        if event_type == "takeoff":
            try:
                await apply_now_flying(bot, discord_id, True)
            except Exception:
                logger.exception("Now Flying role add failed for %s", discord_id)
        elif event_type == "landing":
            try:
                await apply_now_flying(bot, discord_id, False)
            except Exception:
                logger.exception("Now Flying role remove failed for %s", discord_id)
            try:
                await apply_butter_if_earned(bot, payload)
            except Exception:
                logger.exception("Butter role check failed for %s", discord_id)

    # Post-landing extras: PIREP card DM + milestone/personal-best ping.
    if event_type == "landing":
        await _send_pirep_dm(bot, payload)
        await _send_milestone_ping(bot, payload)

    return {"ok": True, "event": event_type}


def _takeoff_embed(payload: dict[str, Any]) -> discord.Embed:
    embed = discord.Embed(
        title=f"✈️ Takeoff - {str(payload.get('callsign') or 'N/A')}",
        color=TAKEOFF_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Route", value=_route_label(payload), inline=False)
    embed.add_field(name="Aircraft", value=_aircraft_label(payload), inline=True)
    if payload.get("origin") and payload.get("destination"):
        embed.add_field(
            name="Distance",
            value=f"{payload.get('distance_nm')} NM" if payload.get("distance_nm") else "-",
            inline=True,
        )
    embed.set_footer(text="OPS ROOM Flight Watch")
    return embed


def _landing_embed(payload: dict[str, Any]) -> discord.Embed:
    rate = _f(payload.get("landing_rate_fpm"))
    gforce = _f(payload.get("touchdown_g"))
    speed = _f(payload.get("touchdown_speed_kts"))

    lines = [
        f"**Route:** {_route_label(payload)}",
        f"**Aircraft:** {_aircraft_label(payload)}",
    ]
    metrics: list[str] = []
    if rate is not None:
        metrics.append(f"Landing rate **{rate:.0f} fpm**")
    if gforce is not None:
        metrics.append(f"{gforce:.2f} G")
    if speed is not None:
        metrics.append(f"{speed:.0f} kt")
    if metrics:
        lines.append("**" + " · ".join(metrics) + "**")

    embed = discord.Embed(
        title=f"🛬 Landing - {str(payload.get('callsign') or 'N/A')}",
        description="\n".join(lines),
        color=LANDING_COLOR,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="OPS ROOM Flight Watch")
    return embed


async def _send_pirep_dm(bot: commands.Bot, payload: dict[str, Any]) -> None:
    """DM the user a compact PIREP card after landing (best-effort)."""
    discord_id = int(payload.get("discord_id") or 0)
    if discord_id <= 0:
        return
    try:
        user = await bot.fetch_user(discord_id)
    except Exception:
        return
    if user is None:
        return
    try:
        await user.send(embed=_landing_embed(payload))
    except Exception:
        logger.debug("PIREP DM to %s failed (DMs closed?)", discord_id)


async def _send_milestone_ping(bot: commands.Bot, payload: dict[str, Any]) -> None:
    """Ping the user on milestone flight counts and personal-best landings."""
    discord_id = int(payload.get("discord_id") or 0)
    if discord_id <= 0:
        return

    db = await get_db()
    cursor = await db.execute(
        "SELECT COUNT(*) AS n FROM flight_logs WHERE user_id = ?", (discord_id,)
    )
    row = await cursor.fetchone()
    total = int(row["n"]) if row else 0

    rate = _f(payload.get("landing_rate_fpm"))
    milestone = None
    if total in (1, 5, 10, 25, 50, 100, 250, 500, 1000):
        milestone = f"🎖️ **{total}th flight logged!**"

    personal_best = None
    if rate is not None:
        # "best" = softest real touchdown = highest (closest to zero) fpm
        # value, but only genuine landings count (strictly negative, at
        # least 1 fpm) so parked v/s junk never sets a personal best.
        cursor = await db.execute(
            "SELECT MAX(landing_rate) AS best FROM flight_logs "
            "WHERE user_id = ? AND landing_rate IS NOT NULL AND landing_rate <= -1 "
            "AND id < (SELECT MAX(id) FROM flight_logs WHERE user_id = ?)",
            (discord_id, discord_id),
        )
        row = await cursor.fetchone()
        best = _f(row["best"]) if row else None
        if best is None or rate > best:
            personal_best = f"🟢 New personal best: **{rate:.0f} fpm**"

    if not milestone and not personal_best:
        return
    try:
        user = await bot.fetch_user(discord_id)
        if user:
            lines = [line for line in (milestone, personal_best) if line]
            await user.send("\n".join(lines))
    except Exception:
        logger.debug("Milestone ping to %s failed", discord_id)
