"""Round 2 live tests against the OPS ROOM server (run inside the bot container).

Covers the production code paths with REST-backed fakes:
  * private-thread ticket open, staff close (transcript -> 07 | tickets, lock,
    archive) and stale auto-close after 7 days with no reply
  * Now Flying add/remove, Butter for a soft landing, Streamer presence role
    (including: a manual Streamer role is not removed)
  * Photo of the week: Monday vote message with reactions, Sunday winner
    announcement, temporary Photographer of the Week role, pinned winners post

Every test artefact (threads, messages, roles, DB rows) is removed afterwards.
Results are written to /tmp/round2_live_results.json.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import discord

from bot.cogs import photo_of_week as photo_mod
from bot.cogs import ticket_system
from bot.cogs.photo_of_week import NUMBER_EMOJIS, PhotoOfWeekCog
from bot.cogs.ticket_system import TicketActionView, _create_ticket_thread, close_stale_tickets
from bot.config import config
from bot.services import dynamic_roles as dr
from bot.services import ticket_transcript

API = "https://discord.com/api/v10"
TOKEN = os.environ["DISCORD_TOKEN"]
GID = int(config.guild_id)
BOT_ID = 1532784515418951721
PANEL_CHANNEL = 1522225886282121447       # #submit-ticket
TRANSCRIPT_CHANNEL = 1532835195844038666  # 07 | tickets (existing transcript archive)
PHOTO_CHANNEL = 1586775030325313773
SUPPORT_DISPATCH = 1522239775099322459
MODERATOR = 1522239890597745544
NOW_FLYING_ROLE = 1586775033559257159
BUTTER_ROLE = 1586775040102244493
PHOTOGRAPHER_ROLE = 1586775041352138867
STREAMER_ROLE = 1522243190709682266
DB_PATH = config.database_path
RESULT_PATH = "/tmp/round2_live_results.json"


def rest_raw(method, path, data=None, headers=None):
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bot " + TOKEN)
    req.add_header("User-Agent", "DiscordBot (https://opsroom.live, 1.0)")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{method} {path} -> {exc.code}: {exc.read().decode()[:300]}") from exc


def rest(method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    return rest_raw(method, path, data, headers)[1]


def member_role_ids():
    member = rest("GET", f"/guilds/{GID}/members/{BOT_ID}")
    return {int(r) for r in member["roles"]}


def multipart_body(payload: dict, file: discord.File) -> tuple[bytes, str]:
    boundary = "----opsroomround2testboundary"
    file.fp.seek(0)
    file_bytes = file.fp.read()
    parts = []
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(b'Content-Disposition: form-data; name="payload_json"\r\n')
    parts.append(b"Content-Type: application/json\r\n\r\n")
    parts.append(json.dumps(payload).encode("utf-8"))
    parts.append(b"\r\n")
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        f'Content-Disposition: form-data; name="files[0]"; filename="{file.filename}"\r\n'.encode()
    )
    parts.append(b"Content-Type: text/html\r\n\r\n")
    parts.append(file_bytes)
    parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class LiveMessage:
    def __init__(self, channel, data: dict):
        self.channel = channel
        self.id = int(data["id"])
        self.data = data
        self.content = data.get("content") or ""
        self.embeds = [SimpleNamespace(title=e.get("title"), description=e.get("description")) for e in data.get("embeds", [])]
        self.reactions = []

    @property
    def created_at(self):
        return datetime.fromisoformat(self.data["timestamp"].replace("Z", "+00:00"))

    @property
    def author(self):
        a = self.data["author"]
        return SimpleNamespace(display_name=a.get("global_name") or a["username"], name=a["username"], id=int(a["id"]))

    @property
    def attachments(self):
        return [SimpleNamespace(url=x["url"]) for x in self.data.get("attachments", [])]

    async def add_reaction(self, emoji):
        from urllib.parse import quote
        rest("PUT", f"/channels/{self.channel.id}/messages/{self.id}/reactions/{quote(emoji)}/@me")

    async def pin(self):
        rest("PUT", f"/channels/{self.channel.id}/pins/{self.id}")

    async def edit(self, **kwargs):
        payload = {}
        if "embed" in kwargs and kwargs["embed"] is not None:
            payload["embeds"] = [kwargs["embed"].to_dict()]
        if kwargs.get("content") is not None:
            payload["content"] = kwargs["content"]
        data = rest("PATCH", f"/channels/{self.channel.id}/messages/{self.id}", payload)
        self.data = data
        self.embeds = [SimpleNamespace(title=e.get("title"), description=e.get("description")) for e in data.get("embeds", [])]
        self.content = data.get("content") or ""

    async def delete(self):
        try:
            rest("DELETE", f"/channels/{self.channel.id}/messages/{self.id}")
        except RuntimeError:
            pass

    async def reply(self, content=None, mention_author=False):
        return await self.channel.send(content=content)


class _ChannelBase:
    """REST-backed channel mixin that passes discord.py isinstance checks."""

    def __init__(self, cid: int, name: str = ""):
        self._id = int(cid)
        self._name = name
        self._guild = None

    @property
    def id(self):
        return self._id

    @id.setter
    def id(self, value):
        self._id = int(value)

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        self._name = value

    @property
    def guild(self):
        return self._guild

    @guild.setter
    def guild(self, value):
        self._guild = value

    async def send(self, content=None, *, embed=None, embeds=None, file=None, allowed_mentions=None, view=None):
        all_embeds = list(embeds or [])
        if embed is not None:
            all_embeds.append(embed)
        payload = {}
        if content is not None:
            payload["content"] = content
        if all_embeds:
            payload["embeds"] = [e.to_dict() if hasattr(e, "to_dict") else e for e in all_embeds]
        if allowed_mentions is not None:
            payload["allowed_mentions"] = allowed_mentions.to_dict()
        if file is not None:
            body, ctype = multipart_body(payload, file)
            _, data = rest_raw(
                "POST", f"/channels/{self.id}/messages", body,
                {"Content-Type": ctype},
            )
        else:
            data = rest("POST", f"/channels/{self.id}/messages", payload)
        return LiveMessage(self, data)

    async def fetch_message(self, mid: int):
        data = rest("GET", f"/channels/{self.id}/messages/{int(mid)}")
        return LiveMessage(self, data)

    async def history(self, limit=100, oldest_first=True):
        msgs = rest("GET", f"/channels/{self.id}/messages?limit={min(int(limit), 100)}")
        if oldest_first:
            msgs = list(reversed(msgs))
        for m in msgs:
            yield LiveMessage(self, m)

    async def delete(self):
        try:
            rest("DELETE", f"/channels/{self.id}")
        except RuntimeError:
            pass


class LiveChannel(_ChannelBase, discord.TextChannel):
    def __init__(self, cid: int, name: str = ""):
        _ChannelBase.__init__(self, cid, name)


class LiveThread(_ChannelBase, discord.Thread):
    def __init__(self, data: dict):
        _ChannelBase.__init__(self, int(data["id"]), data.get("name", ""))
        self._raw = data
        self._channel_type = data.get("type")
        self._parent_id = int(data["parent_id"])
        self._archived = bool(data.get("thread_metadata", {}).get("archived"))
        self._locked = bool(data.get("thread_metadata", {}).get("locked"))

    @property
    def type(self):
        return self._channel_type

    @property
    def parent_id(self):
        return self._parent_id

    @property
    def archived(self):
        return self._archived

    @archived.setter
    def archived(self, value):
        self._archived = bool(value)

    @property
    def locked(self):
        return self._locked

    @locked.setter
    def locked(self, value):
        self._locked = bool(value)

    async def add_user(self, member):
        rest("PUT", f"/channels/{self.id}/thread-members/{int(member.id)}")

    async def edit(self, **kwargs):
        payload = {}
        for key in ("archived", "locked", "auto_archive_duration", "name", "invitable"):
            if key in kwargs:
                payload[key] = kwargs[key]
        data = rest("PATCH", f"/channels/{self.id}", payload)
        self._raw = data
        self._archived = bool(data.get("thread_metadata", {}).get("archived"))
        self._locked = bool(data.get("thread_metadata", {}).get("locked"))

    async def delete(self):
        try:
            rest("DELETE", f"/channels/{self.id}")
        except RuntimeError:
            pass


def make_parent():
    parent = mock.Mock(spec=discord.TextChannel)
    parent.id = PANEL_CHANNEL
    parent.name = "submit-ticket"
    parent.guild = None
    created: list[LiveThread] = []

    async def create_thread(*, name, type=None, auto_archive_duration=10080, invitable=False, reason=None):
        data = rest(
            "POST",
            f"/channels/{PANEL_CHANNEL}/threads",
            {"name": name, "type": 12, "auto_archive_duration": auto_archive_duration, "invitable": invitable},
        )
        thread = LiveThread(data)
        thread.guild = parent.guild
        created.append(thread)
        return thread

    parent.create_thread = create_thread
    parent.created = created
    return parent


def make_mock_member(uid, name, guild):
    member = mock.Mock(spec=discord.Member)
    member.id = uid
    member.name = name
    member.display_name = name
    member.mention = f"<@{uid}>"
    member.bot = False
    member.guild = guild
    member.roles = [SimpleNamespace(id=r) for r in member_role_ids()]
    member.guild_permissions = SimpleNamespace(administrator=True)

    async def add_roles(*roles, reason=None):
        for role in roles:
            rest("PUT", f"/guilds/{GID}/members/{uid}/roles/{role.id}")
            member.roles.append(SimpleNamespace(id=role.id))

    async def remove_roles(*roles, reason=None):
        for role in roles:
            rest("DELETE", f"/guilds/{GID}/members/{uid}/roles/{role.id}")
            member.roles = [r for r in member.roles if r.id != role.id]

    member.add_roles = add_roles
    member.remove_roles = remove_roles
    return member


async def test_tickets(result: dict) -> None:
    details = {}
    created_threads: list[LiveThread] = []
    transcript_message_ids: list[int] = []
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    ticket_row_ids: list[int] = []

    parent = make_parent()
    bot_member = make_mock_member(BOT_ID, "OPS CONTROL", None)
    closer_member = make_mock_member(BOT_ID, "OPS CONTROL", None)
    archive_channel = LiveChannel(TRANSCRIPT_CHANNEL, "tickets")

    class FakeGuild:
        id = GID
        members = []
        me = SimpleNamespace(id=BOT_ID)

        def get_channel(self, cid):
            return parent if int(cid) == PANEL_CHANNEL else None

        def get_member(self, uid):
            return closer_member if int(uid) == BOT_ID else None

    guild = FakeGuild()
    parent.guild = guild
    bot_member.guild = guild
    closer_member.guild = guild
    archive_channel.guild = guild

    thread_map: dict[int, LiveThread] = {}

    class BotStub:
        user = closer_member

        def get_channel(self, cid):
            cid = int(cid)
            if cid == TRANSCRIPT_CHANNEL:
                return archive_channel
            return thread_map.get(cid)

        def get_guild(self, gid):
            return guild if int(gid) == GID else None

        def get_user(self, uid):
            return None

    bot = BotStub()

    # Support Dispatch can see private threads in #submit-ticket (Manage Threads).
    ch = rest("GET", f"/channels/{PANEL_CHANNEL}")
    sd_ow = next((o for o in ch.get("permission_overwrites", []) if int(o["id"]) == SUPPORT_DISPATCH), None)
    details["support_dispatch_manage_threads_on_submit_ticket"] = bool(sd_ow and (int(sd_ow["allow"]) & (1 << 34)))
    details["support_dispatch_view_channel"] = bool(sd_ow and (int(sd_ow["allow"]) & (1 << 10)))

    async def make_ticket(ticket_num: int, subject: str, last_activity: str):
        interaction = SimpleNamespace(guild=guild, user=bot_member, channel=parent, channel_id=PANEL_CHANNEL)
        thread = await _create_ticket_thread(interaction, ticket_num, "OPS CONTROL", subject)
        if thread is None:
            raise RuntimeError("ticket thread was not created")
        thread.guild = guild
        created_threads.append(thread)
        thread_map[thread.id] = thread
        embed = discord.Embed(title=f"Support Ticket #{ticket_num}", color=0x8B5CF6)
        embed.add_field(name="Created by", value=f"{bot_member.mention} (OPS CONTROL)", inline=False)
        embed.add_field(name="Subject", value=subject, inline=False)
        view = TicketActionView(ticket_num)
        allowed = discord.AllowedMentions(
            users=[bot_member], roles=[discord.Object(SUPPORT_DISPATCH)], everyone=False, replied_user=False
        )
        ping = await thread.send(
            content=f"{bot_member.mention} <@&{SUPPORT_DISPATCH}>", embed=embed, view=view, allowed_mentions=allowed
        )
        await thread.send(content="Hello, I need help with a live test of private thread tickets.")
        now = datetime.now(timezone.utc).isoformat()
        cur = db.execute(
            "INSERT INTO tickets (user_id, username, category, priority, description, subject, channel_id,"
            " created_at, is_thread, last_activity_at, status) VALUES (?,?,?,?,?,?,?,?,1,?,?)",
            (BOT_ID, "OPS CONTROL", "support", "Normal", "live test", subject, thread.id, now, last_activity, "open"),
        )
        db.commit()
        ticket_row_ids.append(cur.lastrowid)
        return thread, ping, cur.lastrowid

    try:
        thread_a, ping_a, row_a = await make_ticket(9001, "Live staff close test", datetime.now(timezone.utc).isoformat())
        details["thread_a"] = {
            "id": str(thread_a.id),
            "name": thread_a.name,
            "type": thread_a.type,
            "private_thread_type_12": thread_a.type == 12,
            "parent_id": str(thread_a.parent_id),
            "name_has_member_and_subject": "ops-control" in thread_a.name and "live-staff-close-test" in thread_a.name,
            "ping_content": ping_a.content,
            "ping_mentions_support_dispatch_once": ping_a.content.count(f"<@&{SUPPORT_DISPATCH}>") == 1,
            "creator_added_to_thread": None,
        }
        members = rest("GET", f"/channels/{thread_a.id}/thread-members")
        details["thread_a"]["creator_added_to_thread"] = any(int(m["user_id"]) == BOT_ID for m in members)

        archive_channel.guild = guild
        with mock.patch.object(ticket_transcript, "_post_transcript_to_admin_api",
                               new=mock.AsyncMock(return_value=(False, "live test: skip hosted copy", None))), \
             mock.patch.object(ticket_transcript, "log_event", new=mock.AsyncMock()), \
             mock.patch.object(ticket_system, "log_event", new=mock.AsyncMock()), \
             mock.patch.object(ticket_system, "log_ticket_closed", new=mock.AsyncMock()), \
             mock.patch.object(ticket_system, "_disable_ticket_controls", new=mock.AsyncMock()):
            close_interaction = SimpleNamespace(
                channel_id=thread_a.id,
                channel=thread_a,
                user=closer_member,
                guild=guild,
                guild_id=GID,
                client=bot,
                followup=SimpleNamespace(send=mock.AsyncMock()),
            )
            view = TicketActionView(ticket_num=9001)
            await view._close_with_reason(close_interaction, "Solved in live test")

        after_a = rest("GET", f"/channels/{thread_a.id}")
        meta_a = after_a.get("thread_metadata", {})
        archive_msgs = rest("GET", f"/channels/{TRANSCRIPT_CHANNEL}/messages?limit=10")
        transcript_a = next(
            (m for m in archive_msgs if any(e.get("title") == "Ticket #9001 Closed" for e in m.get("embeds", []))),
            None,
        )
        row = db.execute("SELECT status, transcript_status, transcript_filename, transcript_channel_id FROM tickets WHERE id=?", (row_a,)).fetchone()
        details["staff_close"] = {
            "thread_archived": bool(meta_a.get("archived")),
            "thread_locked": bool(meta_a.get("locked")),
            "transcript_in_07_tickets": transcript_a is not None,
            "transcript_channel_id": str(TRANSCRIPT_CHANNEL),
            "transcript_embed_title": transcript_a["embeds"][0]["title"] if transcript_a else None,
            "transcript_filename": (transcript_a.get("attachments") or [{}])[0].get("filename") if transcript_a else None,
            "transcript_file_uploaded": bool(transcript_a and transcript_a.get("attachments")),
            "db_status": row["status"],
            "db_transcript_status": row["transcript_status"],
            "db_transcript_channel_id": row["transcript_channel_id"],
            "db_transcript_filename": row["transcript_filename"],
        }
        if transcript_a:
            transcript_message_ids.append(int(transcript_a["id"]))

        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        thread_b, _ping_b, row_b = await make_ticket(9002, "Live stale close test", old)
        with mock.patch.object(ticket_transcript, "_post_transcript_to_admin_api",
                               new=mock.AsyncMock(return_value=(False, "live test: skip hosted copy", None))), \
             mock.patch.object(ticket_transcript, "log_event", new=mock.AsyncMock()), \
             mock.patch.object(ticket_system, "log_event", new=mock.AsyncMock()):
            closed_ids = await close_stale_tickets(bot, stale_days=7)
        after_b = rest("GET", f"/channels/{thread_b.id}")
        meta_b = after_b.get("thread_metadata", {})
        b_msgs = rest("GET", f"/channels/{thread_b.id}/messages?limit=20")
        friendly = [m for m in b_msgs if "no reply for 7 days" in (m.get("content") or "")]
        archive_msgs = rest("GET", f"/channels/{TRANSCRIPT_CHANNEL}/messages?limit=10")
        transcript_b = next(
            (m for m in archive_msgs if any(e.get("title") == f"Ticket #{row_b} Closed" for e in m.get("embeds", []))),
            None,
        )
        rowb = db.execute("SELECT status, transcript_status FROM tickets WHERE id=?", (row_b,)).fetchone()
        details["stale_close"] = {
            "auto_closed_ids": closed_ids,
            "our_ticket_closed": row_b in closed_ids,
            "friendly_line_in_thread": friendly[0]["content"] if friendly else None,
            "thread_archived": bool(meta_b.get("archived")),
            "thread_locked": bool(meta_b.get("locked")),
            "transcript_in_07_tickets": transcript_b is not None,
            "transcript_embed_title": transcript_b["embeds"][0]["title"] if transcript_b else None,
            "db_status": rowb["status"],
            "db_transcript_status": rowb["transcript_status"],
        }
        if transcript_b:
            transcript_message_ids.append(int(transcript_b["id"]))
    finally:
        for mid in transcript_message_ids:
            try:
                rest("DELETE", f"/channels/{TRANSCRIPT_CHANNEL}/messages/{mid}")
            except RuntimeError:
                pass
        for thread in created_threads:
            await thread.delete()
        if ticket_row_ids:
            db.executemany("DELETE FROM tickets WHERE id=?", [(tid,) for tid in ticket_row_ids])
            db.commit()
        db.close()
    result["tickets"] = details


async def test_dynamic_roles(result: dict) -> None:
    details = {}
    initial = member_role_ids()
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("DELETE FROM auto_roles WHERE discord_id=?", (BOT_ID,))
    db.commit()

    guild_holder = {}

    class Guild:
        id = GID

        def __init__(self):
            self.roles = {
                int(r["id"]): SimpleNamespace(id=int(r["id"]), name=r["name"])
                for r in rest("GET", f"/guilds/{GID}/roles")
            }

        def get_role(self, rid):
            return self.roles.get(int(rid))

        def get_member(self, uid):
            return guild_holder["member"] if int(uid) == BOT_ID else None

    class Bot:
        guilds = []

        def get_guild(self, gid):
            return guild_holder["guild"] if int(gid) == GID else None

    guild = Guild()
    bot = Bot()
    guild_holder["guild"] = guild

    def new_member():
        m = mock.Mock(spec=discord.Member)
        m.id = BOT_ID
        m.name = "OPS CONTROL"
        m.display_name = "OPS CONTROL"
        m.mention = f"<@{BOT_ID}>"
        m.bot = True
        m.guild = guild
        m.roles = [guild.get_role(r) for r in member_role_ids() if guild.get_role(r)]
        m.guild_permissions = SimpleNamespace(administrator=True)

        async def add_roles(*roles, reason=None):
            for role in roles:
                rest("PUT", f"/guilds/{GID}/members/{BOT_ID}/roles/{role.id}")
                if role not in m.roles:
                    m.roles.append(role)

        async def remove_roles(*roles, reason=None):
            for role in roles:
                rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{role.id}")
                m.roles = [r for r in m.roles if r.id != role.id]

        m.add_roles = add_roles
        m.remove_roles = remove_roles
        return m

    try:
        # Now Flying
        m = new_member()
        guild_holder["member"] = m
        added = await dr.apply_now_flying(bot, BOT_ID, True)
        held_after_takeoff = NOW_FLYING_ROLE in member_role_ids()
        added_again = await dr.apply_now_flying(bot, BOT_ID, True)
        removed = await dr.apply_now_flying(bot, BOT_ID, False)
        held_after_landing = NOW_FLYING_ROLE in member_role_ids()
        details["now_flying"] = {
            "role_id": str(NOW_FLYING_ROLE),
            "added_after_takeoff": added,
            "held_after_takeoff": held_after_takeoff,
            "second_add_was_noop": added_again is False,
            "removed_after_landing": removed,
            "held_after_landing": held_after_landing,
        }

        # Butter
        m = new_member()
        guild_holder["member"] = m
        hard = await dr.apply_butter_if_earned(bot, {"discord_id": BOT_ID, "landing_rate_fpm": -180})
        held_after_hard = BUTTER_ROLE in member_role_ids()
        soft = await dr.apply_butter_if_earned(bot, {"discord_id": BOT_ID, "landing_rate_fpm": -64})
        held_after_soft = BUTTER_ROLE in member_role_ids()
        kept = await dr.apply_butter_if_earned(bot, {"discord_id": BOT_ID, "landing_rate_fpm": -250})
        still_held = BUTTER_ROLE in member_role_ids()
        rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{BUTTER_ROLE}")
        details["butter"] = {
            "role_id": str(BUTTER_ROLE),
            "threshold": "-100 < landing_rate_fpm < 0 (under 100 fpm, real landing)",
            "hard_landing_-180_added": hard,
            "held_after_hard": held_after_hard,
            "soft_landing_-64_added": soft,
            "held_after_soft": held_after_soft,
            "kept_after_next_hard_landing": still_held,
            "cleaned_up": BUTTER_ROLE not in member_role_ids(),
        }

        # Streamer (presence path)
        m = new_member()
        guild_holder["member"] = m
        auto_added = await dr.set_streamer_role(m, True)
        held_streaming = STREAMER_ROLE in member_role_ids()
        auto_row = db.execute("SELECT 1 FROM auto_roles WHERE discord_id=? AND role_id=?", (BOT_ID, STREAMER_ROLE)).fetchone() is not None
        auto_removed = await dr.set_streamer_role(m, False)
        held_stopped = STREAMER_ROLE in member_role_ids()
        # Manual Streamer role (picked in #choose-roles) is not removed.
        rest("PUT", f"/guilds/{GID}/members/{BOT_ID}/roles/{STREAMER_ROLE}")
        m2 = make_mock_member(BOT_ID, "OPS CONTROL", guild)
        manual_result = await dr.set_streamer_role(m2, False)
        manual_held = STREAMER_ROLE in member_role_ids()
        rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{STREAMER_ROLE}")
        role = rest("GET", f"/guilds/{GID}/roles/{STREAMER_ROLE}")
        details["streamer"] = {
            "role_id": str(STREAMER_ROLE),
            "live_name": role.get("name"),
            "added_while_streaming": auto_added,
            "held_while_streaming": held_streaming,
            "auto_role_row_recorded": auto_row,
            "removed_when_stream_stopped": auto_removed,
            "held_after_stop": held_stopped,
            "manual_role_not_removed": manual_result is None and manual_held,
            "cleaned_up": STREAMER_ROLE not in member_role_ids(),
        }
    finally:
        for rid in (NOW_FLYING_ROLE, BUTTER_ROLE, STREAMER_ROLE):
            if rid in member_role_ids():
                rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{rid}")
        db.execute("DELETE FROM auto_roles WHERE discord_id=?", (BOT_ID,))
        db.commit()
        db.close()

    final = member_role_ids()
    details["roles_restored"] = final == initial
    details["final_roles"] = sorted(final)
    result["dynamic_roles"] = details


async def test_photo(result: dict) -> None:
    details = {}
    guild_data = rest("GET", f"/guilds/{GID}")
    icon = guild_data.get("icon")
    image_url = f"https://cdn.discordapp.com/icons/{GID}/{icon}.png" if icon else "https://cdn.discordapp.com/embed/avatars/0.png"
    test_week = "2099-01-04"
    skip_week = "2099-01-12"
    initial_roles = member_role_ids()
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    created_message_ids: list[int] = []
    channel = LiveChannel(PHOTO_CHANNEL, "photo-of-the-week")
    archive_holder = {}

    class Guild:
        id = GID

        def __init__(self):
            self.roles = {
                int(r["id"]): SimpleNamespace(id=int(r["id"]), name=r["name"])
                for r in rest("GET", f"/guilds/{GID}/roles")
            }

        def get_role(self, rid):
            return self.roles.get(int(rid))

        def get_member(self, uid):
            return member if int(uid) == BOT_ID else None

        async def fetch_member(self, uid):
            return member

    class Bot:
        def get_channel(self, cid):
            return channel if int(cid) == PHOTO_CHANNEL else None

        def get_guild(self, gid):
            return guild if int(gid) == GID else None

    guild = Guild()
    bot = Bot()
    member = make_mock_member(BOT_ID, "OPS CONTROL", guild)
    archive_holder["m"] = member

    # Snapshot settings/winners to restore later.
    before_settings = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM photo_settings")}
    before_winners = db.execute("SELECT COUNT(*) AS n FROM photo_winners").fetchone()["n"]
    before_msgs = {int(m["id"]) for m in rest("GET", f"/channels/{PHOTO_CHANNEL}/messages?limit=10")}

    cog = PhotoOfWeekCog(bot)
    try:
        # Monday vote message with two entries.
        for uid, name in ((BOT_ID, "OPS CONTROL"), (900000000000000002, "Test Pilot B")):
            db.execute(
                "INSERT INTO photo_entries (week_start, user_id, username, message_id, channel_id, image_url, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (test_week, uid, name, uid, PHOTO_CHANNEL, image_url, "2099-01-05T10:00:00+00:00"),
            )
        db.commit()
        entries = [dict(r) for r in db.execute("SELECT * FROM photo_entries WHERE week_start=? ORDER BY id", (test_week,))]
        sent_count = await cog.post_vote(test_week, entries)
        db.execute("INSERT OR REPLACE INTO photo_weeks (week_start, status, opened_at) VALUES (?, 'voting', ?)", (test_week, "2099-01-12T00:00:00+00:00"))
        db.commit()
        vote_msgs = rest("GET", f"/channels/{PHOTO_CHANNEL}/messages?limit=5")
        vote_msg = vote_msgs[0]
        created_message_ids.append(int(vote_msg["id"]))
        details["monday_vote"] = {
            "week": test_week,
            "messages_sent": sent_count,
            "embeds": [e.get("title") for e in vote_msg.get("embeds", [])],
            "reactions": [r["emoji"]["name"] for r in vote_msg.get("reactions", [])],
            "expected_reactions": [NUMBER_EMOJIS[0], NUMBER_EMOJIS[1]],
            "content": vote_msg.get("content"),
        }

        # Sunday close: votes come from the unit-tested tally; live run covers
        # announcement, role grant, pinned winners post and DB updates.
        votes = {int(entries[0]["id"]): 2, int(entries[1]["id"]): 0}
        async def fake_tally(week):
            list_entries = [dict(e) for e in entries]
            for e in list_entries:
                e["id"] = int(e["id"])
            return list_entries, votes

        cog._tally = fake_tally
        closed = await cog.finish_vote(test_week, datetime(2099, 1, 18, 23, 59, tzinfo=timezone.utc))
        channel_msgs = rest("GET", f"/channels/{PHOTO_CHANNEL}/messages?limit=10")
        announce = next((m for m in channel_msgs if m["id"] != str(vote_msg["id"]) and m.get("content", "").startswith(f"<@{BOT_ID}>")), None)
        if announce:
            created_message_ids.append(int(announce["id"]))
        settings = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM photo_settings")}
        pinned_id = settings.get("winners_message_id")
        pinned = next((m for m in channel_msgs if pinned_id and m["id"] == str(pinned_id)), None)
        if pinned and int(pinned["id"]) not in created_message_ids:
            created_message_ids.append(int(pinned["id"]))
        week_row = db.execute("SELECT status, winner_id, winner_name, winner_votes FROM photo_weeks WHERE week_start=?", (test_week,)).fetchone()
        details["sunday_close"] = {
            "votes_used": votes,
            "closed": closed,
            "announcement_content": announce.get("content") if announce else None,
            "announcement_title": announce["embeds"][0]["title"] if announce and announce.get("embeds") else None,
            "announcement_description": announce["embeds"][0]["description"] if announce and announce.get("embeds") else None,
            "photographer_role_given": PHOTOGRAPHER_ROLE in member_role_ids(),
            "photographer_role_id": str(PHOTOGRAPHER_ROLE),
            "pinned_winners_message": bool(pinned),
            "pinned_flag": bool(pinned.get("pinned")) if pinned else None,
            "pinned_description": pinned["embeds"][0]["description"] if pinned and pinned.get("embeds") else None,
            "db_week": dict(week_row) if week_row else None,
            "winners_rows_added": db.execute("SELECT COUNT(*) AS n FROM photo_winners").fetchone()["n"] - before_winners,
        }

        # No entries -> next Monday skips quietly.
        sent_skip = await cog.open_previous_week(datetime(2099, 1, 19, 9, 0, tzinfo=timezone.utc))
        skip_row = db.execute("SELECT status FROM photo_weeks WHERE week_start=?", (skip_week,)).fetchone()
        details["empty_week_skip"] = {
            "votes_sent": sent_skip,
            "week_status": skip_row["status"] if skip_row else None,
        }
    finally:
        for mid in created_message_ids:
            try:
                rest("DELETE", f"/channels/{PHOTO_CHANNEL}/messages/{mid}")
            except RuntimeError:
                pass
        try:
            for m in rest("GET", f"/channels/{PHOTO_CHANNEL}/messages?limit=20"):
                if int(m["id"]) not in before_msgs:
                    rest("DELETE", f"/channels/{PHOTO_CHANNEL}/messages/{m['id']}")
        except RuntimeError:
            pass
        if PHOTOGRAPHER_ROLE in member_role_ids():
            rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{PHOTOGRAPHER_ROLE}")
        db.execute("DELETE FROM photo_entries WHERE week_start IN (?,?)", (test_week, skip_week))
        db.execute("DELETE FROM photo_vote_messages WHERE week_start IN (?,?)", (test_week, skip_week))
        db.execute("DELETE FROM photo_weeks WHERE week_start IN (?,?)", (test_week, skip_week))
        db.execute("DELETE FROM photo_winners WHERE week_start IN (?,?)", (test_week, skip_week))
        db.execute("DELETE FROM photo_settings")
        for key, value in before_settings.items():
            db.execute("INSERT INTO photo_settings (key, value) VALUES (?, ?)", (key, value))
        db.commit()
        db.close()

    after_msgs = {int(m["id"]) for m in rest("GET", f"/channels/{PHOTO_CHANNEL}/messages?limit=10")}
    details["cleanup"] = {
        "roles_restored": member_role_ids() == initial_roles,
        "no_test_messages_left": after_msgs <= before_msgs,
        "channel_messages_now": len(after_msgs),
    }
    result["photo_of_week"] = details


async def main() -> None:
    result = {"started_at": datetime.now(timezone.utc).isoformat()}
    for name, fn in (("tickets", test_tickets), ("dynamic_roles", test_dynamic_roles), ("photo_of_week", test_photo)):
        try:
            await fn(result)
        except Exception as exc:  # keep going so one failure does not hide the rest
            result[name] = {"error": f"{type(exc).__name__}: {exc}"}
    with open(RESULT_PATH, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(json.dumps(result, indent=2))
    import sys as _sys
    _sys.stdout.flush()
    os._exit(0)


asyncio.run(main())
