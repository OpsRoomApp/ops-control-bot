"""
OPS CONTROL - Configuration Loader

Loads configuration from environment variables with sensible defaults.
All IDs and secrets come exclusively from environment variables.
"""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


_REQUIRED = object()


def _env_str(key: str, default: object = _REQUIRED) -> str:
    value = os.getenv(key)
    if value is None:
        if default is _REQUIRED:
            raise EnvironmentError(f"Missing required environment variable: {key}")
        return default  # type: ignore[return-value]
    return value


def _env_int(key: str, default: object = _REQUIRED) -> int:
    raw = _env_str(key, str(default) if default is not _REQUIRED else None)
    if raw is None or raw == "None":
        raise EnvironmentError(f"Missing required environment variable: {key}")
    try:
        return int(raw)
    except ValueError:
        return int(default) if default is not _REQUIRED else 0


def _env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    """Immutable application configuration loaded from the environment."""

    # -- Discord credentials --
    discord_token: str = field(
        default_factory=lambda: _env_str("DISCORD_TOKEN")
    )
    client_id: int = field(
        default_factory=lambda: _env_int("CLIENT_ID", 0)
    )

    # -- Discord IDs --
    guild_id: int = field(default_factory=lambda: _env_int("GUILD_ID"))
    owner_user_id: int = field(default_factory=lambda: _env_int("OWNER_USER_ID"))
    arrivals_channel_id: int = field(
        default_factory=lambda: _env_int("ARRIVALS_CHANNEL_ID")
    )

    # -- Time --
    timezone: str = field(default_factory=lambda: _env_str("TIMEZONE", "UTC"))

    # -- Paths --
    database_path: str = field(
        default_factory=lambda: _env_str("DATABASE_PATH", "data/ops-control.db")
    )
    log_path: str = field(
        default_factory=lambda: _env_str("LOG_PATH", "logs/ops-control.log")
    )
    log_level: str = field(
        default_factory=lambda: _env_str("LOG_LEVEL", "INFO")
    )

    # -- API URLs --
    noaa_api_url: str = field(
        default_factory=lambda: _env_str(
            "NOAA_API_URL", "https://aviationweather.gov/api/data"
        )
    )
    faa_notam_api_url: str = field(
        default_factory=lambda: _env_str("FAA_NOTAM_API_URL", "")
    )

    # -- OPS ROOM release tracking --
    github_repo: str = field(
        default_factory=lambda: _env_str(
            "GITHUB_REPO", "OpsRoomApp/ops-room-releases"
        )
    )
    opsroom_releases_api: str = field(
        default_factory=lambda: _env_str(
            "OPSROOM_RELEASES_API", "https://opsroom.live/api/update.json"
        )
    )
    # Website-primary release history (admin-panel catalog, markdown notes).
    # /latest and /changelog read this first, with GitHub + the manifest as
    # fallbacks, so release notes come from the same source as the website.
    opsroom_public_releases_api: str = field(
        default_factory=lambda: _env_str(
            "OPSROOM_PUBLIC_RELEASES_API",
            "https://opsroom.live/api/public/releases",
        )
    )
    # Website-primary roadmap (admin-panel managed). /roadmap reads this
    # first and falls back to the bundled snapshot when the site is down.
    opsroom_public_roadmap_api: str = field(
        default_factory=lambda: _env_str(
            "OPSROOM_PUBLIC_ROADMAP_API",
            "https://opsroom.live/api/public/roadmap",
        )
    )
    # /changelog hides anything older than this ("reset" the history from a
    # chosen version onward). Empty string = no filter.
    changelog_min_version: str = field(
        default_factory=lambda: _env_str("CHANGELOG_MIN_VERSION", "0.25.0")
    )
    # Channels the bot posts release announcements to, as itself (no webhooks
    # involved, so posts carry the bot's name and avatar).
    # 1522225470089855146 = #release-notes, 1522225534514499724 = #downloads.
    discord_release_channel_id: int = field(
        default_factory=lambda: _env_int("DISCORD_RELEASE_CHANNEL_ID", 1522225470089855146)
    )
    discord_downloads_channel_id: int = field(
        default_factory=lambda: _env_int("DISCORD_DOWNLOADS_CHANNEL_ID", 1522225534514499724)
    )
    # How often the bot polls the public releases endpoint for new releases.
    release_poll_seconds: int = field(
        default_factory=lambda: _env_int("RELEASE_POLL_SECONDS", 30)
    )
    # Channel the bot posts roadmap updates to, as itself (no webhooks).
    # 1538901155583889488 = roadmap channel.
    discord_roadmap_channel_id: int = field(
        default_factory=lambda: _env_int("DISCORD_ROADMAP_CHANNEL_ID", 1538901155583889488)
    )
    # Forum where feedback / feature requests land as threads.
    # 1522234516922433661 = feedback and feature requests forum.
    feedback_forum_channel_id: int = field(
        default_factory=lambda: _env_int("FEEDBACK_FORUM_CHANNEL_ID", 1522234516922433661)
    )

    # -- Channel IDs --
    bug_forum_channel_id: int = field(
        default_factory=lambda: _env_int("BUG_FORUM_CHANNEL_ID", 0)
    )
    support_forum_channel_id: int = field(
        default_factory=lambda: _env_int("SUPPORT_FORUM_CHANNEL_ID", 0)
    )
    discord_announcement_channel: int = field(
        default_factory=lambda: _env_int("DISCORD_ANNOUNCEMENT_CHANNEL", 0)
    )
    log_channel_id: int = field(
        default_factory=lambda: _env_int("LOG_CHANNEL_ID", 0)
    )
    bug_reports_channel_id: int = field(
        default_factory=lambda: _env_int("BUG_REPORTS_CHANNEL_ID", 0)
    )

    # -- Ticket System --
    support_category_id: int = field(
        default_factory=lambda: _env_int("SUPPORT_CATEGORY_ID", 0)
    )
    support_dispatch_role_id: int = field(
        default_factory=lambda: _env_int("SUPPORT_DISPATCH_ROLE_ID", 0)
    )
    moderator_role_id: int = field(
        default_factory=lambda: _env_int("MODERATOR_ROLE_ID", 0)
    )
    ops_control_role_id: int = field(
        default_factory=lambda: _env_int("OPS_CONTROL_ROLE_ID", 0)
    )
    developer_role_id: int = field(
        default_factory=lambda: _env_int("DEVELOPER_ROLE_ID", 0)
    )

    # -- Transcript archive --
    ticket_transcript_channel_id: int = field(
        default_factory=lambda: _env_int("TICKET_TRANSCRIPT_CHANNEL_ID", 0)
    )
    # Channel where tickets are opened as private threads (submit-ticket).
    ticket_panel_channel_id: int = field(
        default_factory=lambda: _env_int("TICKET_PANEL_CHANNEL_ID", 0)
    )
    # Tickets with no reply after this many days are closed automatically.
    ticket_stale_days: int = field(
        default_factory=lambda: _env_int("TICKET_STALE_DAYS", 7)
    )
    ticket_poll_seconds: int = field(
        default_factory=lambda: _env_int("TICKET_POLL_SECONDS", 1800)
    )

    # -- Dynamic roles (Now Flying, Streamer, Butter, Photographer of the Week) --
    now_flying_role_id: int = field(
        default_factory=lambda: _env_int("NOW_FLYING_ROLE_ID", 0)
    )
    butter_role_id: int = field(
        default_factory=lambda: _env_int("BUTTER_ROLE_ID", 0)
    )
    streamer_role_id: int = field(
        default_factory=lambda: _env_int("STREAMER_ROLE_ID", 0)
    )
    # Soft landing threshold: Butter is earned when the landing rate the app
    # reports is closer to zero than this many fpm (and is a real landing).
    butter_max_fpm: int = field(
        default_factory=lambda: _env_int("BUTTER_MAX_FPM", 100)
    )

    # -- Photo of the week --
    photo_channel_id: int = field(
        default_factory=lambda: _env_int("PHOTO_CHANNEL_ID", 0)
    )
    photographer_role_id: int = field(
        default_factory=lambda: _env_int("PHOTOGRAPHER_ROLE_ID", 0)
    )
    photo_poll_seconds: int = field(
        default_factory=lambda: _env_int("PHOTO_POLL_SECONDS", 300)
    )

    # -- Moderation / automod (B2) --
    mod_log_channel_id: int = field(
        default_factory=lambda: _env_int("MOD_LOG_CHANNEL_ID", 0)
    )
    muted_role_id: int = field(
        default_factory=lambda: _env_int("MUTED_ROLE_ID", 0)
    )
    verified_tester_role_id: int = field(
        default_factory=lambda: _env_int("VERIFIED_TESTER_ROLE_ID", 0)
    )
    public_beta_role_id: int = field(
        default_factory=lambda: _env_int("PUBLIC_BETA_ROLE_ID", 0)
    )
    beta_coordinator_role_id: int = field(
        default_factory=lambda: _env_int("BETA_COORDINATOR_ROLE_ID", 0)
    )

    # -- VATSIM events (B3) --
    vatsim_events_channel_id: int = field(
        default_factory=lambda: _env_int("VATSIM_EVENTS_CHANNEL_ID", 0)
    )
    vatsim_events_announce_minutes: int = field(
        default_factory=lambda: _env_int("VATSIM_EVENTS_ANNOUNCE_MINUTES", 90)
    )
    vatsim_events_reminder_minutes: int = field(
        default_factory=lambda: _env_int("VATSIM_EVENTS_REMINDER_MINUTES", 30)
    )

    # -- VATSIM flight tracker (auto takeoff/landing posts) --
    vatsim_tracker_channel_id: int = field(
        default_factory=lambda: _env_int(
            "VATSIM_TRACKER_CHANNEL_ID", 1533447716359639131
        )
    )
    vatsim_tracker_poll_seconds: int = field(
        default_factory=lambda: _env_int("VATSIM_TRACKER_POLL_SECONDS", 60)
    )

    # -- OPS ROOM community flight events (desktop app -> Discord) --
    # Channel the bot posts takeoff/landing flight events to. Shares the
    # default with the VATSIM tracker so both sources land in the same feed.
    flights_channel_id: int = field(
        default_factory=lambda: _env_int("FLIGHTS_CHANNEL_ID", 1533447716359639131)
    )
    # Master switch for the whole desktop-app community integration.
    community_enabled: bool = field(
        default_factory=lambda: _env_bool("COMMUNITY_ENABLED", True)
    )
    # Public community visibility (appears on the website map + leaderboard).
    community_public_by_default: bool = field(
        default_factory=lambda: _env_bool("COMMUNITY_PUBLIC_BY_DEFAULT", False)
    )

    # -- Admin API integration (B1 hosted transcripts, C4 appeals) --
    admin_api_base_url: str = field(
        default_factory=lambda: _env_str(
            "ADMIN_API_BASE_URL", "https://admin.opsroom.live"
        )
    )
    admin_api_token: str = field(
        default_factory=lambda: _env_str("ADMIN_API_TOKEN", "")
    )
    appeal_form_url: str = field(
        default_factory=lambda: _env_str(
            "APPEAL_FORM_URL", "https://opsroom.live/appeal"
        )
    )
    transcript_retention_days: int = field(
        default_factory=lambda: _env_int("TRANSCRIPT_RETENTION_DAYS", 14)
    )

    # -- Scambait channel --
    # Anyone (non-staff) who posts a message in this channel is automatically
    # soft-banned (timeout) and shown the appeal link.
    scambait_channel_id: int = field(
        default_factory=lambda: _env_int("SCAMBAIT_CHANNEL_ID", 0)
    )
    scambait_timeout_minutes: int = field(
        default_factory=lambda: _env_int("SCAMBAIT_TIMEOUT_MINUTES", 60)
    )

    # -- Member verification gate --
    # New members join with no (or the unverified) role; they click the Verify
    # button in the verify channel to receive the member role.
    verify_channel_id: int = field(
        default_factory=lambda: _env_int("VERIFY_CHANNEL_ID", 0)
    )
    verify_member_role_id: int = field(
        default_factory=lambda: _env_int("VERIFY_MEMBER_ROLE_ID", 0)
    )
    verify_unverified_role_id: int = field(
        default_factory=lambda: _env_int("VERIFY_UNVERIFIED_ROLE_ID", 0)
    )

    # -- FAA NMS-API NOTAM proxy (v0.25.60) --
    # Credentials for the FAA NMS-API itself live only on the VPS. The bot
    # talks to the opsroom.live proxy with a shared bearer token, falling
    # back to the admin API token when NMS_PROXY_TOKEN is not configured.
    nms_proxy_base_url: str = field(
        default_factory=lambda: _env_str(
            "NMS_PROXY_BASE_URL", "https://opsroom.live"
        )
    )
    nms_proxy_token: str = field(
        default_factory=lambda: _env_str("NMS_PROXY_TOKEN", "")
    )

    # -- NOTAM database (v0.25.63) --
    # The server-side NOTAM store is preferred (zero FAA quota per request);
    # the bot falls back to the NMS proxy when the DB is not deployed yet.
    notam_db_base_url: str = field(
        default_factory=lambda: _env_str("NOTAM_DB_BASE_URL", "")
    )
    notam_db_enabled: bool = field(
        default_factory=lambda: _env_bool("NOTAM_DB_ENABLED", True)
    )

    # -- Pending action dispatcher --
    pending_action_poll_seconds: int = field(
        default_factory=lambda: _env_int("PENDING_ACTION_POLL_SECONDS", 15)
    )
    pending_action_max_attempts: int = field(
        default_factory=lambda: _env_int("PENDING_ACTION_MAX_ATTEMPTS", 3)
    )
    # Live notifications (flight_event) older than this are expired, not sent.
    pending_action_max_age_seconds: int = field(
        default_factory=lambda: _env_int("PENDING_ACTION_MAX_AGE_SECONDS", 900)
    )

    # -- OPS ROOM Pro Discord role (Stripe purchase -> Pro role) --
    # Role granted to Pro buyers. Empty = resolve by name (PRO_ROLE_NAME).
    pro_role_id: int = field(default_factory=lambda: _env_int("PRO_ROLE_ID", 0))
    pro_role_name: str = field(default_factory=lambda: _env_str("PRO_ROLE_NAME", "Pro"))
    # Pro-only text channel. Empty = resolve by name (PRO_CHANNEL_NAME).
    pro_channel_id: int = field(default_factory=lambda: _env_int("PRO_CHANNEL_ID", 0))
    pro_channel_name: str = field(default_factory=lambda: _env_str("PRO_CHANNEL_NAME", "pro"))

    # -- Career ladder channel (rank-up posts with the rank card) --
    # Public read-only channel under LIVE OPERATIONS. Empty id = resolve by name.
    career_ladder_channel_id: int = field(default_factory=lambda: _env_int("CAREER_LADDER_CHANNEL_ID", 0))
    career_ladder_channel_name: str = field(
        default_factory=lambda: _env_str("CAREER_LADDER_CHANNEL_NAME", "career-ladder")
    )
    # Folder with the app airline logo catalog (ICAO.png). Empty = ASSETS_DIR/airline-logos.
    airline_logo_dir: str = field(default_factory=lambda: _env_str("AIRLINE_LOGO_DIR", ""))

    # -- Release auto-post (update.json / GitHub -> announcement channel) --
    release_autopost_enabled: bool = field(
        default_factory=lambda: _env_bool("RELEASE_AUTOPOST_ENABLED", True)
    )
    release_autopost_poll_seconds: int = field(
        default_factory=lambda: _env_int("RELEASE_AUTOPOST_POLL_SECONDS", 300)
    )

    # -- Round 3: feature voting, bug closure, milestones, auto-responder --
    # Text channel where the bot keeps the short Planned features list.
    # 0 = resolve by name (PLANNED_FEATURES_CHANNEL_NAME) in the guild.
    planned_features_channel_id: int = field(
        default_factory=lambda: _env_int("PLANNED_FEATURES_CHANNEL_ID", 0)
    )
    planned_features_channel_name: str = field(
        default_factory=lambda: _env_str("PLANNED_FEATURES_CHANNEL_NAME", "planned-features")
    )
    # Votes needed before a feature request joins the Planned list.
    feature_planned_votes: int = field(
        default_factory=lambda: _env_int("FEATURE_PLANNED_VOTES", 10)
    )
    # Channel that gets the one-time community flight milestone post (#general).
    milestone_channel_id: int = field(
        default_factory=lambda: _env_int("MILESTONE_CHANNEL_ID", 1522225570711077034)
    )
    milestone_thresholds: str = field(
        default_factory=lambda: _env_str("MILESTONE_THRESHOLDS", "1000,5000,10000")
    )
    milestone_poll_seconds: int = field(
        default_factory=lambda: _env_int("MILESTONE_POLL_SECONDS", 900)
    )
    # Auto-responder: matching phrases, no command. Allowed channels are the
    # public general/support channels only (never staff channels).
    auto_responder_enabled: bool = field(
        default_factory=lambda: _env_bool("AUTO_RESPONDER_ENABLED", True)
    )
    auto_responder_channel_ids: str = field(
        default_factory=lambda: _env_str(
            "AUTO_RESPONDER_CHANNEL_IDS",
            "1522225570711077034,1532821560535027823,1522234381157007450",
        )
    )
    auto_responder_cooldown_seconds: int = field(
        default_factory=lambda: _env_int("AUTO_RESPONDER_COOLDOWN_SECONDS", 20)
    )

    # -- SimBrief route-generation links (optional default account) --
    simbrief_user_id: str = field(
        default_factory=lambda: _env_str("SIMBRIEF_USER_ID", "")
    )
    simbrief_static_id: str = field(
        default_factory=lambda: _env_str("SIMBRIEF_STATIC_ID", "")
    )

    # -- Where2Fly route provider (pre-existing service, fields were missing) --
    where2fly_enabled: bool = field(
        default_factory=lambda: _env_bool("WHERE2FLY_ENABLED", False)
    )
    where2fly_api_base_url: str = field(
        default_factory=lambda: _env_str(
            "WHERE2FLY_API_BASE_URL", "https://where2fly.today"
        )
    )
    where2fly_api_token: str = field(
        default_factory=lambda: _env_str("WHERE2FLY_API_TOKEN", "")
    )
    where2fly_timeout_seconds: int = field(
        default_factory=lambda: _env_int("WHERE2FLY_TIMEOUT_SECONDS", 15)
    )


# Single shared configuration instance consumed across the codebase.
# Required env vars (DISCORD_TOKEN etc.) raise at startup if missing.
config = Config()
