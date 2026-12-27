"""OPS CONTROL - Public auto-responder.

Matching phrases get one short automatic answer, no command from the member.
The pairs live in the bot database (``auto_responses``) and are seeded here
on startup. Every answer is 1-3 lines plus one link, grounded in the live
site docs (opsroom.live FAQ / getting started / Pro / packs) and the current
app.

Rules: allowed public general/support channels only, never staff channels;
messages from staff, mods, admins and bots are ignored; one reply per
message; a short per-channel cooldown prevents spam.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import discord
from discord.ext import commands

from bot.config import config
from bot.database import get_db
from bot.utils.helpers import utc_now_iso

logger = logging.getLogger("ops_control.services.auto_responder")

# 21 pairs: (slug, triggers, answer, link). Each answer is 1-3 lines with
# exactly one link. Grounded in opsroom.live and the current app.
AUTO_RESPONSE_PAIRS: list[dict[str, Any]] = [
    {
        "slug": "install-update",
        "triggers": [
            "how do i install", "how to install", "install ops room", "installing ops room",
            "installer", "how do i update", "how to update", "update ops room",
        ],
        "answer": "Download the installer or portable ZIP from the downloads page and run it. On first run pick App window, Browser, or Tray, then open OPS ROOM. For updates, use the in-app update notice or install the newest version from the same page.",
        "link": "https://opsroom.live/downloads",
    },
    {
        "slug": "system-requirements",
        "triggers": [
            "system requirements", "what do i need to run", "pc specs", "windows version",
            "will it run on my pc", "minimum specs", "supported windows",
        ],
        "answer": "OPS ROOM runs on Windows 10 or 11 and needs Microsoft Flight Simulator 2020/2024 or X-Plane 12 on the same PC. A standard user account is enough; Xbox and cloud streaming are not supported.",
        "link": "https://opsroom.live/getting-started",
    },
    {
        "slug": "simulator-support",
        "triggers": [
            "msfs 2024 support", "msfs 2020 support", "x-plane 12 support", "xplane 12",
            "does it support xplane", "which simulators", "supported simulators",
            "does it work with msfs", "does it work with x-plane",
        ],
        "answer": "OPS ROOM supports Microsoft Flight Simulator 2020 and 2024, and X-Plane 12 (12.1.1 or later). Pick your simulator in Settings › Simulator; X-Plane 12 connects through its local API.",
        "link": "https://opsroom.live/faq",
    },
    {
        "slug": "is-it-free",
        "triggers": [
            "is it free", "is ops room free", "does it cost", "do i have to pay",
            "price of ops room", "free trial", "how much does ops room cost",
        ],
        "answer": "OPS ROOM is free in public beta: VATSIM features, Black Box, EFB home, dispatch, briefing and local announcer voices stay free. Pro is optional and adds the extras on top.",
        "link": "https://opsroom.live/faq",
    },
    {
        "slug": "pro-cost-and-adds",
        "triggers": [
            "how much is pro", "pro price", "what does pro add", "what is pro",
            "cost of pro", "pro licence", "what does pro include", "is pro worth it",
        ],
        "answer": "Pro is €24.99 once, no subscription, and works on up to 6 PCs. It adds cloud neural voices, all 146 airline announcement packs and backgrounds, the pilot career and the cloud logbook.",
        "link": "https://opsroom.live/pro",
    },
    {
        "slug": "packs-free-or-pro",
        "triggers": [
            "are packs free", "which packs are free", "airline packs free", "do packs cost",
            "packs included", "are announcement packs free", "free packs",
        ],
        "answer": "Default announcements and the SimBrief airline background are free. Airline announcement packs and airline backgrounds need a Pro licence.",
        "link": "https://opsroom.live/airline-packs",
    },
    {
        "slug": "packs-auto-download",
        "triggers": [
            "how do packs download", "do i need to download packs", "packs download",
            "where are packs", "announcement packs download", "how do i get packs",
        ],
        "answer": "Packs download by themselves: OPS ROOM reads the airline from your SimBrief plan and fetches the matching pack in the background. New packs and updates need no new installer.",
        "link": "https://opsroom.live/airline-packs",
    },
    {
        "slug": "licence-new-pc",
        "triggers": [
            "new pc", "move pro to another pc", "move licence", "move license",
            "how do i activate pro", "where do i enter my licence", "where do i enter my license",
            "licence key", "license key", "transfer licence", "second pc", "activate pro",
        ],
        "answer": "Open Licence & Pro in OPS ROOM, paste your key and press ACTIVATE. To move Pro to a new PC, press DEACTIVATE THIS PC on the old PC first, then activate on the new one; one licence covers up to 6 PCs.",
        "link": "https://opsroom.live/pro",
    },
    {
        "slug": "no-fsuipc",
        "triggers": [
            "fsuipc", "xpuipc", "do i need fsuipc", "fsuipc needed", "xpuipc needed",
            "is fsuipc required",
        ],
        "answer": "X-Plane 12 needs no FSUIPC or XPUIPC; it uses the X-Plane local API. For MSFS, OPS ROOM uses SimConnect, and FSUIPC 7 or 8 gives the full telemetry and aircraft data.",
        "link": "https://opsroom.live/documentation",
    },
    {
        "slug": "connect-discord-app",
        "triggers": [
            "connect discord", "link discord", "how do i link discord", "discord in the app",
            "share flights to discord", "discord not connected",
        ],
        "answer": "In OPS ROOM open Settings and find DISCORD COMMUNITY, then press CONNECT DISCORD and approve in the browser. Turn on SHARE FLIGHTS TO DISCORD (OPT-IN) to post takeoffs and landings and appear on the leaderboard.",
        "link": "https://opsroom.live/discord",
    },
    {
        "slug": "open-a-ticket",
        "triggers": [
            "open a ticket", "how do i get help", "contact support", "need support",
            "report a bug", "where do i report a bug", "how do i report a bug",
        ],
        "answer": "Open a private support ticket with the Create Support Ticket button in #submit-ticket. For bugs, use Report Bug in #submit-ticket or make a new post in #bugs.",
        "link": "https://opsroom.live/support",
    },
    {
        "slug": "career-start",
        "triggers": [
            "how does career start", "start career", "career mode", "how do i start the career",
            "new career", "pilot career", "how does the career work",
        ],
        "answer": "Pro's pilot career starts you as a Cadet First Officer with the ATR 72 / Q400 rating and the regional turboprop contract. Rank, pay, reputation and type ratings grow flight by flight.",
        "link": "https://opsroom.live/pro",
    },
    {
        "slug": "push-to-talk",
        "triggers": [
            "push to talk", "push-to-talk", "how do i talk", "ptt", "ptt key",
            "talk to first officer", "voice key",
        ],
        "answer": "Use push-to-talk in the intercom card or the first officer briefing: hold the PTT key and speak. The default key is T, and you can change it in Settings.",
        "link": "https://opsroom.live/faq",
    },
    {
        "slug": "sim-not-detected",
        "triggers": [
            "simulator not detected", "sim not detected", "not connecting to msfs",
            "not connecting to xplane", "not connecting to x-plane", "status board empty",
            "no telemetry", "telemetry not working",
        ],
        "answer": "Load into a flight first, then start OPS ROOM. For MSFS check that FSUIPC 7 or 8 is installed and recognised; for X-Plane 12 check the local API port in Settings › Simulator and allow local traffic in the X-Plane Network settings.",
        "link": "https://opsroom.live/documentation",
    },
    {
        "slug": "defender-warning",
        "triggers": [
            "windows defender", "antivirus", "smart screen", "virus warning",
            "installer flagged", "is it safe",
        ],
        "answer": "Security tools sometimes warn about new or unsigned apps. Check that the installer hash matches the SHA-256 on the Downloads page; the source is public at github.com/OpsRoomApp.",
        "link": "https://opsroom.live/downloads",
    },
    {
        "slug": "app-window-no-open",
        "triggers": [
            "app window does not open", "app window won't open", "window won't open",
            "window does not open", "blank app", "black window", "install webview2",
        ],
        "answer": "Install the Microsoft WebView2 runtime, or open OPS ROOM in Browser mode from the tray icon. You can change the start mode any time in Settings › Startup & windows.",
        "link": "https://opsroom.live/getting-started",
    },
    {
        "slug": "low-telemetry-rate",
        "triggers": [
            "low telemetry", "telemetry rate", "single digit", "laggy telemetry", "updates slow",
        ],
        "answer": "OPS ROOM prefers exclusive FSUIPC access. Close other tools that share the FSUIPC offset table, then check the negotiated rate on the Status Board.",
        "link": "https://opsroom.live/documentation",
    },
    {
        "slug": "fenix-adapter-silent",
        "triggers": [
            "fenix adapter", "fenix not working", "fenix silent", "fenix telemetry",
        ],
        "answer": "Turn on telemetry export in the Fenix configuration page, then restart OPS ROOM. The Fenix adapter needs FSUIPC 7 or 8.",
        "link": "https://opsroom.live/documentation",
    },
    {
        "slug": "chartfox-missing",
        "triggers": [
            "chartfox", "charts missing", "no charts", "chartfox not working", "briefing charts",
        ],
        "answer": "Open Briefing › Charts and press CONNECT, then check Settings › Diagnostics › ChartFox. If a scope is missing, reconnect with that scope and the charts sync again.",
        "link": "https://opsroom.live/documentation",
    },
    {
        "slug": "cpdlc-hoppie",
        "triggers": [
            "cpdlc", "hoppie", "datalink logon", "acars", "cpdlc failing", "cpdlc not working",
        ],
        "answer": "Hoppie logon codes rotate. Put the current Hoppie logon code in Settings, and use only one Hoppie client per callsign.",
        "link": "https://opsroom.live/faq",
    },
    {
        "slug": "xplane-features",
        "triggers": [
            "xplane features", "x-plane features", "what works on x-plane", "what works on xplane",
            "msfs only features", "gsx on xplane", "efb on xplane",
        ],
        "answer": "On X-Plane 12 you get telemetry, Flight Watch, Black Box, logbook, dispatch, announcements and radio tuning. GSX, the MSFS 2024 EFB app, the toolbar panel and aircraft adapters are MSFS only.",
        "link": "https://opsroom.live/faq",
    },
]

STAFF_ROLE_NAMES = {
    "staff", "admin", "administrator", "moderator", "ops control", "support dispatch",
    "developer", "operations director", "system admin", "beta coordinator", "server admin",
}
STAFF_CHANNEL_WORDS = ("staff", "crew", "moderation", "mod-log", "moderation-log", "logs", "ticket", "admin")


async def seed_auto_responses() -> int:
    """Insert any missing pairs. Existing rows (and edits) are kept."""
    db = await get_db()
    now = utc_now_iso()
    inserted = 0
    for pair in AUTO_RESPONSE_PAIRS:
        cursor = await db.execute(
            "INSERT OR IGNORE INTO auto_responses (slug, triggers, answer, link, enabled, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            (
                pair["slug"],
                json.dumps(pair["triggers"]),
                pair["answer"],
                pair["link"],
                now,
            ),
        )
        inserted += int(cursor.rowcount or 0)
    await db.commit()
    if inserted:
        logger.info("Auto-responder seeded %d pair(s)", inserted)
    return inserted


def _normalise(text: str) -> str:
    text = str(text or "").lower().replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def match_pair(text: str, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the first pair whose trigger matches, or None."""
    norm = _normalise(text)
    if not norm:
        return None
    for row in rows:
        for trigger in row.get("triggers") or []:
            phrase = _normalise(trigger)
            if not phrase:
                continue
            pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
            if re.search(pattern, norm):
                return row
    return None


async def load_pairs() -> list[dict[str, Any]]:
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, slug, triggers, answer, link FROM auto_responses WHERE enabled = 1 ORDER BY id"
    )
    rows: list[dict[str, Any]] = []
    for row in await cursor.fetchall():
        try:
            triggers = json.loads(row["triggers"])
        except (TypeError, ValueError):
            triggers = []
        if not isinstance(triggers, list):
            triggers = []
        rows.append(
            {
                "id": int(row["id"]),
                "slug": row["slug"],
                "triggers": triggers,
                "answer": row["answer"],
                "link": row["link"],
            }
        )
    return rows


def allowed_channel_ids() -> set[int]:
    ids: set[int] = set()
    for chunk in str(config.auto_responder_channel_ids or "").split(","):
        chunk = chunk.strip()
        if chunk.isdigit():
            ids.add(int(chunk))
    return ids


def is_staff_member(member: Any) -> bool:
    """True for staff, mods, admins and the owner (their messages are ignored)."""
    if member is None or getattr(member, "bot", False):
        return True
    try:
        if int(getattr(member, "id", 0)) == int(config.owner_user_id or 0):
            return True
    except (TypeError, ValueError):
        pass
    perms = getattr(member, "guild_permissions", None)
    if perms is not None and (
        getattr(perms, "administrator", False)
        or getattr(perms, "manage_messages", False)
        or getattr(perms, "manage_guild", False)
    ):
        return True
    role_ids = {
        int(rid)
        for rid in (
            config.support_dispatch_role_id,
            config.moderator_role_id,
            config.ops_control_role_id,
            config.developer_role_id,
            config.beta_coordinator_role_id,
        )
        if rid
    }
    for role in getattr(member, "roles", []) or []:
        if int(getattr(role, "id", 0)) in role_ids:
            return True
        if str(getattr(role, "name", "")).strip().lower() in STAFF_ROLE_NAMES:
            return True
    return False


def is_allowed_channel(channel: Any) -> bool:
    """Public general/support channels only; threads inherit their parent."""
    if channel is None:
        return False
    root = channel
    if isinstance(channel, discord.Thread):
        root = channel.parent or channel
    allowed = allowed_channel_ids()
    try:
        root_id = int(getattr(root, "id", 0) or 0)
    except (TypeError, ValueError):
        return False
    if root_id not in allowed:
        return False
    # Never answer in staff channels (defence in depth, even if misconfigured).
    names = [str(getattr(channel, "name", "") or ""), str(getattr(root, "name", "") or "")]
    category = getattr(root, "category", None) or getattr(channel, "category", None)
    if category is not None:
        names.append(str(getattr(category, "name", "") or ""))
    joined = " ".join(names).lower()
    if category is not None:
        cat_name = str(getattr(category, "name", "") or "").lower()
        if "crew" in cat_name or "staff" in cat_name or "ticket" in cat_name:
            return False
    if str(getattr(root, "name", "") or "").strip().lower() in {
        "logs", "moderation-log", "staff-chat", "staff", "ticket-transcripts",
    }:
        return False
    # Regular support/general names are fine; the allowlist is the main gate.
    _ = joined
    return True


class AutoResponder:
    """Message handler shared by the cog and the live tests."""

    def __init__(self, bot: Any, *, cooldown_seconds: int | None = None, clock: Any = None) -> None:
        self.bot = bot
        self.cooldown_seconds = int(
            config.auto_responder_cooldown_seconds if cooldown_seconds is None else cooldown_seconds
        )
        self.clock = clock or time.monotonic
        self._last_reply: dict[int, float] = {}
        self._pairs: list[dict[str, Any]] | None = None

    async def pairs(self) -> list[dict[str, Any]]:
        if self._pairs is None:
            self._pairs = await load_pairs()
        return self._pairs

    def reset_cache(self) -> None:
        self._pairs = None

    async def maybe_reply(self, message: discord.Message) -> dict[str, Any] | None:
        """Reply once to a matching member message, or do nothing."""
        if not config.auto_responder_enabled:
            return None
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False) or getattr(message, "webhook_id", None):
            return None
        if not isinstance(author, discord.Member) or is_staff_member(author):
            return None
        content = str(getattr(message, "content", "") or "")
        if not content.strip() or content.lstrip().startswith("/"):
            return None
        channel = getattr(message, "channel", None)
        if not is_allowed_channel(channel):
            return None
        pair = match_pair(content, await self.pairs())
        if pair is None:
            return None
        root = channel.parent if isinstance(channel, discord.Thread) and channel.parent else channel
        key = int(getattr(root, "id", 0) or 0)
        now = self.clock()
        last = self._last_reply.get(key)
        if last is not None and (now - last) < self.cooldown_seconds:
            return None
        # Claim the channel slot before sending so two messages cannot both reply.
        self._last_reply[key] = now
        reply_text = f"{pair['answer']}\n{pair['link']}"
        try:
            await message.reply(
                content=reply_text,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            logger.exception("Auto-responder could not reply in channel %s", key)
            return None
        return {"slug": pair["slug"], "channel_id": key, "text": reply_text}


async def handle_message(bot: Any, message: discord.Message, responder: AutoResponder | None = None) -> dict[str, Any] | None:
    responder = responder or AutoResponder(bot)
    return await responder.maybe_reply(message)


async def setup(bot: commands.Bot) -> None:
    """No-op hook kept for symmetry (the cog calls seed_auto_responses)."""
    return None
