"""Round 3 live tests against the OPS ROOM server (run inside the bot container).

Covers the production code paths with REST-backed fakes:
  * live forum/tag/chooser/guide state and the registered slash commands
  * bug report goes to the #bugs forum with the Open tag (public thread)
  * release bug-fix closure: one Fixed-tag reply, reporter pinged once, never twice
  * feature voting: vote reaction, 10 votes -> Planned tag + Planned list,
    staff Shipped -> voters pinged once + Shipped tag; Rejected tag
  * community milestone: real count below 1000 -> no post (never faked)
  * auto-responder: 21 seeded DB pairs, matching, one reply, staff ignored
  * staff quick replies: 5 answers, commands installed

Every test artefact (threads, messages, DB rows) is removed afterwards.
Results are written to /tmp/round3_live_results.json.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import discord

from bot.cogs import quick_replies as qr
from bot.cogs import ticket_system as ts
from bot.config import config
from bot.database import close_db, get_db
from bot.services import auto_responder as ar
from bot.services import bug_fixes as bf
from bot.services import feature_votes as fv
from bot.services import milestones as ms

API = "https://discord.com/api/v10"
TOKEN = os.environ["DISCORD_TOKEN"]
GID = int(config.guild_id)
BOT_ID = 1532784515418951721
BUGS_FORUM = 1522234428515156028
FEEDBACK_FORUM = 1522234516922433661
PLANNED_CHANNEL = int(os.environ.get("PLANNED_FEATURES_CHANNEL_ID") or 1586787091650445362)
BETA_FORUM = 1586787088295010370
GENERAL = 1522225570711077034
SUPPORT_GENERAL = 1532821560535027823
GUIDE_NEW_THREAD = 1586787264288129105
GUIDE_OLD_THREAD = 1535274956907089981
RESULT_PATH = "/tmp/round3_live_results.json"
DB_PATH = config.database_path
FAKE_VOTERS = [SimpleNamespace(id=880000000000000000 + i, bot=False) for i in range(1, 11)]


def rest_raw(method, path, data=None, headers=None, allow_404=False):
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bot " + TOKEN)
    req.add_header("User-Agent", "DiscordBot (https://opsroom.live, 1.0)")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return 404, None
        raise RuntimeError(f"{method} {path} -> {exc.code}: {exc.read().decode()[:300]}") from exc


def rest(method, path, body=None, allow_404=False):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    status, out = rest_raw(method, path, data, headers, allow_404=allow_404)
    return out


def channel(cid):
    return rest("GET", f"/channels/{cid}")


def tag_map(ch):
    return {t["name"]: t["id"] for t in ch.get("available_tags", [])}


class LiveMsg:
    def __init__(self, channel_id, data):
        self.channel_id = int(channel_id)
        self.data = data or {}
        self.id = int(self.data.get("id", 0))
        self.content = self.data.get("content") or ""

    @property
    def author(self):
        a = self.data.get("author", {})
        return SimpleNamespace(id=int(a.get("id", 0)), bot=bool(a.get("bot")))

    @property
    def pinned(self):
        return bool(self.data.get("pinned"))

    async def pin(self):
        rest("PUT", f"/channels/{self.channel_id}/pins/{self.id}")

    async def edit(self, content=None, **kwargs):
        payload = {}
        if content is not None:
            payload["content"] = content
        data = rest("PATCH", f"/channels/{self.channel_id}/messages/{self.id}", payload)
        self.data = data
        self.content = data.get("content") or ""

    async def delete(self):
        rest("DELETE", f"/channels/{self.channel_id}/messages/{self.id}", allow_404=True)


class _Base:
    def __init__(self, cid, name=""):
        self._id = int(cid)
        self._name = name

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


class LiveTextChannel(_Base, discord.TextChannel):
    """Passes isinstance(TextChannel) and uses REST for messages."""

    def __init__(self, channel_id, name=""):
        _Base.__init__(self, channel_id, name or (channel(channel_id).get("name") or ""))
        self.sent = []

    async def send(self, content=None, **kwargs):
        payload = {}
        if content is not None:
            payload["content"] = content
        data = rest("POST", f"/channels/{self.id}/messages", payload)
        msg = LiveMsg(self.id, data)
        self.sent.append({"content": content, "msg": msg, "kwargs": kwargs})
        return msg

    async def fetch_message(self, mid):
        status, data = rest_raw("GET", f"/channels/{self.id}/messages/{mid}", allow_404=True)
        if status == 404 or data is None:
            raise RuntimeError("not found")
        return LiveMsg(self.id, data)

    def history(self, limit=50):
        async def gen():
            for m in rest("GET", f"/channels/{self.id}/messages?limit={int(limit)}"):
                yield LiveMsg(self.id, m)

        return gen()


class LiveThread(_Base, discord.Thread):
    """Passes isinstance(discord.Thread) with REST-backed methods."""

    def __init__(self, raw, parent=None, guild=None):
        _Base.__init__(self, int(raw["id"]), raw.get("name", ""))
        self._raw = raw
        self._parent_id = int(raw.get("parent_id") or raw["id"])
        self.parent = parent
        self.guild = guild
        self._archived = bool(raw.get("thread_metadata", {}).get("archived"))
        self.sent = []
        self.edits = []
        self.owner_id = int(raw.get("owner_id") or 0)
        tags = getattr(parent, "available_tags", None) or []
        by_id = {int(t.id): t for t in tags}
        self._tags = [by_id.get(int(tid), SimpleNamespace(id=int(tid), name=str(tid))) for tid in raw.get("applied_tags", [])]
        self._starter_message = None

    @property
    def starter_message(self):
        return self._starter_message

    @starter_message.setter
    def starter_message(self, value):
        self._starter_message = value

    @property
    def applied_tags(self):
        return self._tags

    @applied_tags.setter
    def applied_tags(self, value):
        self._tags = list(value or [])

    @property
    def parent(self):
        return getattr(self, "_parent", None)

    @parent.setter
    def parent(self, value):
        self._parent = value

    @property
    def guild(self):
        return getattr(self, "_guild", None)

    @guild.setter
    def guild(self, value):
        self._guild = value

    @property
    def parent_id(self):
        return self._parent_id

    @property
    def archived(self):
        return self._archived

    @archived.setter
    def archived(self, value):
        self._archived = bool(value)

    async def fetch_message(self, mid):
        data = rest("GET", f"/channels/{self.id}/messages/{mid}")
        return LiveMsg(self.id, data)

    async def send(self, content=None, **kwargs):
        payload = {}
        if content is not None:
            payload["content"] = content
        allowed = kwargs.get("allowed_mentions")
        if allowed is not None:
            payload["allowed_mentions"] = allowed.to_dict()
        data = rest("POST", f"/channels/{self.id}/messages", payload)
        msg = LiveMsg(self.id, data)
        self.sent.append({"content": content, "msg": msg, "kwargs": kwargs})
        return msg

    async def edit(self, **kwargs):
        payload = {}
        if "archived" in kwargs:
            payload["archived"] = kwargs["archived"]
        if "applied_tags" in kwargs:
            payload["applied_tags"] = [
                str(getattr(t, "id", t)) for t in kwargs["applied_tags"]
            ]
        if payload:
            self._raw = rest("PATCH", f"/channels/{self.id}", payload)
            self._archived = bool(self._raw.get("thread_metadata", {}).get("archived"))
        self.edits.append(kwargs)

    async def delete(self):
        rest("DELETE", f"/channels/{self.id}", allow_404=True)


class FakeStarter:
    def __init__(self, mid):
        self.id = int(mid)
        self.reactions = []
        self.added = []

    async def add_reaction(self, emoji):
        from urllib.parse import quote

        rest("PUT", f"/channels/{self.id}/messages/{self.id}/reactions/{quote(str(emoji))}/@me")
        self.added.append(str(emoji))
        self.reactions.append(SimpleNamespace(emoji=str(emoji), users=lambda: _users([SimpleNamespace(id=BOT_ID, bot=True)])))


def _users(items):
    async def gen():
        for u in items:
            yield u

    return gen()


class FakeReaction:
    def __init__(self, emoji, users):
        self.emoji = emoji
        self._users = users

    def users(self):
        return _users(self._users)


def fake_forum(forum_id, tags):
    forum = mock.Mock(spec=discord.ForumChannel)
    forum.id = int(forum_id)
    forum.available_tags = [SimpleNamespace(id=int(t["id"]), name=t["name"]) for t in tags]
    return forum


async def test_state_and_commands(result):
    details = {}
    bugs = channel(BUGS_FORUM)
    feedback = channel(FEEDBACK_FORUM)
    beta = channel(BETA_FORUM)
    details["bugs_tags"] = [t["name"] for t in bugs.get("available_tags", [])]
    details["bugs_topic"] = bugs.get("topic")
    details["feedback_tags"] = [t["name"] for t in feedback.get("available_tags", [])]
    details["beta_forum_tags"] = [t["name"] for t in beta.get("available_tags", [])]
    details["beta_forum_parent_ok"] = str(beta.get("parent_id")) == "1522223597282922657"
    old_beta = channel(1522235025712742471)
    details["old_beta_kept"] = old_beta.get("type") == 0 and (old_beta.get("parent_id") == "1522223597282922657")
    planned = channel(PLANNED_CHANNEL)
    details["planned_channel"] = {
        "name": planned.get("name"),
        "type": planned.get("type"),
        "parent_id": planned.get("parent_id"),
    }
    chooser = rest("GET", f"/channels/1532758789223219282/messages/1537244010836394055")
    labels = [c.get("label") for row in chooser.get("components", []) for c in row.get("components", []) if c.get("type") == 2]
    ids = [c.get("custom_id") for row in chooser.get("components", []) for c in row.get("components", []) if c.get("type") == 2]
    details["chooser"] = {"labels": labels, "button_count": len(labels), "has_streamer": ("Streamer" in labels) or any("1522243190709682266" in (i or "") for i in ids)}
    old_guide = channel(GUIDE_OLD_THREAD)
    new_guide = rest("GET", f"/channels/{GUIDE_NEW_THREAD}/messages/{GUIDE_NEW_THREAD}")
    details["guide"] = {
        "old_archived": bool(old_guide.get("thread_metadata", {}).get("archived")),
        "new_pinned": bool(new_guide.get("pinned")),
        "new_archived": bool(channel(GUIDE_NEW_THREAD).get("thread_metadata", {}).get("archived")),
        "new_length": len(new_guide.get("content") or ""),
        "new_has_credit": "Guide by trashimgame" in (new_guide.get("content") or ""),
    }
    app = rest("GET", "/oauth2/applications/@me")
    cmds = rest("GET", f"/applications/{app['id']}/guilds/{GID}/commands")
    by_name = {c["name"]: c for c in cmds}
    details["commands"] = {
        "top_level": sorted(by_name),
        "install": "install" in by_name,
        "xplane": "xplane" in by_name,
        "licence": "licence" in by_name,
        "vatsim_sub": [o["name"] for o in by_name.get("vatsim", {}).get("options", []) if o.get("type") == 1],
        "pro_sub": [o["name"] for o in by_name.get("pro", {}).get("options", []) if o.get("type") == 1],
        "install_default_perms": by_name.get("install", {}).get("default_member_permissions"),
        "pro_info_perms": next((o.get("default_member_permissions") for o in by_name.get("pro", {}).get("options", []) if o.get("name") == "info"), None),
    }
    # Checks
    checks = {
        "bugs_tags": details["bugs_tags"] == ["Open", "Confirmed", "Fixed", "Duplicate"],
        "bugs_template": "Template" in (details["bugs_topic"] or "") and "What you expected" in (details["bugs_topic"] or ""),
        "feedback_tags": details["feedback_tags"] == ["Under Review", "Planned", "Shipped", "Rejected"],
        "beta_tags": details["beta_forum_tags"] == ["MSFS 2020", "MSFS 2024", "X-Plane 12"],
        "beta_parent": details["beta_forum_parent_ok"] and details["old_beta_kept"],
        "planned_channel": details["planned_channel"]["name"] == "planned-features" and details["planned_channel"]["type"] == 0,
        "chooser": len(labels) == 11 and not details["chooser"]["has_streamer"],
        "guide": details["guide"]["old_archived"] and details["guide"]["new_pinned"] and not details["guide"]["new_archived"] and details["guide"]["new_has_credit"],
        "install_cmd": details["commands"]["install"] and details["commands"]["xplane"] and details["commands"]["licence"],
        "vatsim_setup_cmd": "setup" in details["commands"]["vatsim_sub"],
        "pro_info_cmd": "info" in details["commands"]["pro_sub"] and "redeem" in details["commands"]["pro_sub"],
        "staff_command_perms": details["commands"]["install_default_perms"] not in (None, "0"),
    }
    details["checks"] = checks
    details["ok"] = all(checks.values())
    result["state_and_commands"] = details


async def test_bug_report_forum(result):
    details = {}
    bugs = channel(BUGS_FORUM)
    tags = tag_map(bugs)
    open_id = tags["Open"]
    forum = fake_forum(BUGS_FORUM, bugs["available_tags"])
    created = []

    async def create_thread(**kwargs):
        embeds = [kwargs["embed"].to_dict()] if kwargs.get("embed") is not None else []
        payload = {
            "name": kwargs["name"],
            "message": {"content": kwargs.get("content") or "", "embeds": embeds},
            "applied_tags": [str(t.id) for t in kwargs.get("applied_tags", [])],
        }
        data = rest("POST", f"/channels/{BUGS_FORUM}/threads", payload)
        created.append(int(data["id"]))
        return SimpleNamespace(id=int(data["id"]))

    forum.create_thread = create_thread
    guild = SimpleNamespace(id=GID, get_channel=lambda cid: forum if int(cid) == BUGS_FORUM else None)
    cfg = SimpleNamespace(owner_user_id=0, bug_forum_channel_id=BUGS_FORUM, developer_role_id=0, bug_reports_channel_id=BUGS_FORUM)
    with mock.patch.object(ts, "config", cfg), mock.patch.object(ts, "BUG_REPORTS_CHANNEL", BUGS_FORUM), mock.patch.object(ts, "DEVELOPER_ROLE", 0):
        tid = await ts._notify_bug_report(
            guild,
            ticket_num=9901,
            bug_db_id=9901,
            reporter_mention=f"<@{BOT_ID}>",
            reporter_id=BOT_ID,
            title="OPS CONTROL round3 live test bug",
            description="Temporary test post; removed by the test.",
            version="0.25.1",
            module="OPS CONTROL",
            steps="Test step",
        )
    details["thread_id"] = tid
    if tid:
        raw = rest("GET", f"/channels/{tid}")
        msg = rest("GET", f"/channels/{tid}/messages/{tid}")
        details["applied_tags"] = raw.get("applied_tags", [])
        details["has_open_tag"] = str(open_id) in [str(x) for x in raw.get("applied_tags", [])]
        details["embed_title"] = (msg.get("embeds") or [{}])[0].get("title")
        details["content"] = msg.get("content")
        details["is_public"] = raw.get("type") in (11, 15) and raw.get("parent_id") == str(BUGS_FORUM)
        # Clean up the test post.
        rest("DELETE", f"/channels/{tid}", allow_404=True)
        details["cleaned"] = rest_raw("GET", f"/channels/{tid}", allow_404=True)[0] == 404
    details["ok"] = bool(details.get("has_open_tag") and details.get("embed_title") == "New Bug Report" and details.get("cleaned") and details.get("is_public"))
    result["bug_report_forum"] = details


async def test_bug_fix_closure(result):
    details = {}
    bugs = channel(BUGS_FORUM)
    tags = tag_map(bugs)
    payload = {
        "name": "OPS CONTROL round3 bug closure test",
        "message": {"content": "Temporary test bug for closure; removed by the test."},
        "applied_tags": [str(tags["Open"]), str(tags["Fixed"])],
    }
    raw_thread = rest("POST", f"/channels/{BUGS_FORUM}/threads", payload)
    tid = int(raw_thread["id"])
    details["thread_id"] = tid
    db = sqlite3.connect(DB_PATH)
    cur = db.execute(
        "INSERT INTO bugs (reporter_id, reporter_name, version, module, description, title, thread_id, channel_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)",
        (BOT_ID, "ops-control", "0.25.1", "OPS CONTROL", "round3 live test", "round3 bug closure test", tid, tid, datetime.now(timezone.utc).isoformat()),
    )
    bug_id = cur.lastrowid
    db.commit()
    db.close()
    details["bug_id"] = bug_id

    thread = LiveThread(raw_thread, parent=fake_forum(BUGS_FORUM, bugs["available_tags"]))
    forum = mock.Mock(spec=discord.ForumChannel)
    forum.id = BUGS_FORUM
    forum.threads = [thread]

    def archived_threads(limit=100, private=False):
        async def gen():
            if False:
                yield None

        return gen()

    forum.archived_threads = archived_threads
    guild = SimpleNamespace(get_channel=lambda cid: forum if int(cid) == BUGS_FORUM else None)
    bot = mock.Mock()
    bot.get_guild = lambda gid: guild if int(gid) == GID else None
    bot.get_channel = lambda cid: forum if int(cid) == BUGS_FORUM else None
    cfg = SimpleNamespace(guild_id=GID, bug_reports_channel_id=BUGS_FORUM, bug_forum_channel_id=0, owner_user_id=0)
    with mock.patch.object(bf, "config", cfg):
        first = await bf.notify_fixed_bugs(bot, "v0.99.9-test")
        second = await bf.notify_fixed_bugs(bot, "v0.99.9-test")
        third = await bf.notify_fixed_bugs(bot, "v0.99.10-test")
    msgs = rest("GET", f"/channels/{tid}/messages")
    details["first_notified"] = first
    details["second_notified"] = second
    details["third_notified"] = third
    details["thread_messages"] = [{"id": m["id"], "content": m.get("content"), "mentions": m.get("mentions")} for m in msgs]
    details["reply_count"] = len(msgs)
    details["reply_content"] = msgs[0].get("content") if msgs else None
    details["ok"] = (
        first == [bug_id]
        and second == []
        and third == []
        and len([m for m in msgs if m["id"] != str(tid)]) == 1
        and msgs[0].get("content") == f"<@{BOT_ID}> Fixed in v0.99.9-test."
    )
    # Clean up.
    rest("DELETE", f"/channels/{tid}", allow_404=True)
    db = sqlite3.connect(DB_PATH)
    db.execute("DELETE FROM bug_fix_notices WHERE bug_id = ?", (bug_id,))
    db.execute("DELETE FROM bugs WHERE id = ?", (bug_id,))
    db.commit()
    db.close()
    details["cleaned"] = rest_raw("GET", f"/channels/{tid}", allow_404=True)[0] == 404
    result["bug_fix_closure"] = details


async def test_feature_voting(result):
    details = {}
    feedback = channel(FEEDBACK_FORUM)
    tags = tag_map(feedback)
    raw_thread = rest(
        "POST",
        f"/channels/{FEEDBACK_FORUM}/threads",
        {"name": "[Feature Request] OPS CONTROL round3 live test", "message": {"content": "Temporary feature request test; removed by the test."}},
    )
    tid = int(raw_thread["id"])
    details["thread_id"] = tid

    db = sqlite3.connect(DB_PATH)
    pre_rows = db.execute("SELECT key, value FROM feature_settings").fetchall()
    pre_settings = {k: v for k, v in pre_rows}
    pre_msg_content = None
    pre_msg_id = pre_settings.get("planned_list_message_id")
    if pre_msg_id:
        try:
            pre_msg_content = rest("GET", f"/channels/{PLANNED_CHANNEL}/messages/{pre_msg_id}").get("content")
        except Exception:
            pre_msg_id = None
    db.execute("DELETE FROM feature_requests WHERE thread_id = ?", (tid,))
    db.execute("DELETE FROM feature_votes WHERE thread_id = ?", (tid,))
    db.commit()
    db.close()

    forum = fake_forum(FEEDBACK_FORUM, feedback["available_tags"])
    guild = SimpleNamespace(id=GID, get_channel=lambda cid: forum if int(cid) == FEEDBACK_FORUM else None, text_channels=[])
    thread = LiveThread(raw_thread, parent=forum, guild=guild)
    starter = FakeStarter(tid)
    starter.reactions = [FakeReaction("👍", FAKE_VOTERS)]
    thread.starter_message = starter
    planned = LiveTextChannel(PLANNED_CHANNEL, "planned-features")
    guild.text_channels = [planned]
    bot = mock.Mock()
    bot.user = SimpleNamespace(id=BOT_ID)
    bot.get_channel = lambda cid: planned if int(cid) == PLANNED_CHANNEL else None
    bot.get_guild = lambda gid: guild if int(gid) == GID else None
    cfg = SimpleNamespace(
        feedback_forum_channel_id=FEEDBACK_FORUM,
        planned_features_channel_id=PLANNED_CHANNEL,
        planned_features_channel_name="planned-features",
        feature_planned_votes=10,
        guild_id=GID,
    )
    with mock.patch.object(fv, "config", cfg):
        await fv.register_feature_request(thread, title="OPS CONTROL round3 live test")
        count = await fv.recount_votes(bot, thread)
        raw_after_planned = rest("GET", f"/channels/{tid}")
        planned_msgs = rest("GET", f"/channels/{PLANNED_CHANNEL}/messages?limit=10")
        planned_list_msg = next((m for m in planned_msgs if f"<#{tid}>" in (m.get("content") or "")), None)
        details["votes_count"] = count
        details["planned_tag_applied"] = str(tags["Planned"]) in [str(x) for x in raw_after_planned.get("applied_tags", [])]
        details["planned_list_mentions_request"] = planned_list_msg is not None
        details["planned_list_content"] = (planned_list_msg or {}).get("content")

        shipped = await fv.set_status(bot, thread, "Shipped", "in round3 live test")
        raw_after_shipped = rest("GET", f"/channels/{tid}")
        msgs_after_ship = rest("GET", f"/channels/{tid}/messages?limit=10")
        shipped_reply = next((m for m in msgs_after_ship if "Shipped in OPS ROOM." in (m.get("content") or "")), None)
        details["shipped_result"] = shipped
        details["shipped_tag_applied"] = str(tags["Shipped"]) in [str(x) for x in raw_after_shipped.get("applied_tags", [])]
        details["shipped_reply_content"] = (shipped_reply or {}).get("content")
        shipped_twice = await fv.set_status(bot, thread, "Shipped", "again")
        msgs_after_twice = rest("GET", f"/channels/{tid}/messages?limit=10")
        shipped_replies = [m for m in msgs_after_twice if "Shipped in OPS ROOM." in (m.get("content") or "")]
        details["shipped_twice"] = shipped_twice
        details["shipped_reply_count"] = len(shipped_replies)
        # Rejected on a second temp thread (tag only, no ping).
        raw_rej = rest(
            "POST",
            f"/channels/{FEEDBACK_FORUM}/threads",
            {"name": "[Feature Request] OPS CONTROL round3 rejected test", "message": {"content": "Temporary rejected test; removed by the test."}},
        )
        rej_tid = int(raw_rej["id"])
        details["rejected_thread_id"] = rej_tid
        rej_thread = LiveThread(raw_rej, parent=forum, guild=guild)
        rej_thread.starter_message = FakeStarter(rej_tid)
        rejected = await fv.set_status(bot, rej_thread, "Rejected")
        raw_after_rej = rest("GET", f"/channels/{rej_tid}")
        msgs_after_rej = rest("GET", f"/channels/{rej_tid}/messages?limit=5")
        details["rejected_result"] = rejected
        details["rejected_tag_applied"] = str(tags["Rejected"]) in [str(x) for x in raw_after_rej.get("applied_tags", [])]
        details["rejected_replies"] = len(msgs_after_rej)
        rest("DELETE", f"/channels/{rej_tid}", allow_404=True)

    mentions_all = all(f"<@{u.id}>" in ((shipped_reply or {}).get("content") or "") for u in FAKE_VOTERS)
    details["ok"] = bool(
        count == 10
        and details.get("planned_tag_applied")
        and details.get("planned_list_mentions_request")
        and shipped.get("pinged") == 10
        and details.get("shipped_tag_applied")
        and mentions_all
        and details.get("shipped_reply_count") == 1
        and shipped_twice.get("pinged") == 0
        and details.get("rejected_tag_applied")
        and details.get("rejected_replies") == 1
    )

    # Cleanup: delete the thread, DB rows, and restore/remove the Planned list.
    rest("DELETE", f"/channels/{tid}", allow_404=True)
    db = sqlite3.connect(DB_PATH)
    db.execute("DELETE FROM feature_requests WHERE thread_id = ?", (tid,))
    db.execute("DELETE FROM feature_votes WHERE thread_id = ?", (tid,))
    db.commit()
    db.close()
    async with _db_ctx() as conn:
        text = await fv.planned_list_text(conn)
    current_setting = pre_settings.get("planned_list_message_id")
    if current_setting and pre_msg_id:
        await _edit_message(PLANNED_CHANNEL, int(pre_msg_id), pre_msg_content or text)
    elif current_setting and not pre_msg_id:
        await _delete_message(PLANNED_CHANNEL, int(current_setting))
        db = sqlite3.connect(DB_PATH)
        db.execute("DELETE FROM feature_settings WHERE key IN ('planned_list_message_id','planned_list_channel_id')")
        db.commit()
        db.close()
    elif pre_msg_id:
        await _edit_message(PLANNED_CHANNEL, int(pre_msg_id), pre_msg_content or text)
    details["cleaned"] = rest_raw("GET", f"/channels/{tid}", allow_404=True)[0] == 404
    result["feature_voting"] = details


class _db_ctx:
    async def __aenter__(self):
        return await get_db()

    async def __aexit__(self, *exc):
        return False


async def _edit_message(channel_id, message_id, content):
    try:
        rest("PATCH", f"/channels/{channel_id}/messages/{message_id}", {"content": content})
    except Exception:
        pass


async def _delete_message(channel_id, message_id):
    try:
        rest("DELETE", f"/channels/{channel_id}/messages/{message_id}", allow_404=True)
    except Exception:
        pass


async def test_milestone(result):
    details = {}
    general = channel(GENERAL)
    before_last = rest("GET", f"/channels/{GENERAL}/messages?limit=1")
    before_id = before_last[0]["id"] if before_last else None
    cfg = SimpleNamespace(guild_id=GID, milestone_channel_id=GENERAL, milestone_thresholds="1000,5000,10000")
    sent = []

    class FailChannel:
        name = "general"
        id = GENERAL

    with mock.patch.object(ms, "config", cfg):
        count = await ms.count_logged_flights()
        bot = mock.Mock()
        bot.get_channel = lambda cid: FailChannel()
        res = await ms.check_community_milestones(bot)
    after_last = rest("GET", f"/channels/{GENERAL}/messages?limit=1")
    after_id = after_last[0]["id"] if after_last else None
    details["logged_flights"] = count
    details["result"] = res
    details["general_last_message_unchanged"] = before_id == after_id
    details["would_post"] = res.get("post")
    details["ok"] = count < 1000 and res.get("post") is None and before_id == after_id
    result["milestone"] = details


async def test_auto_responder_live(result):
    details = {}
    await init_db_for_live()
    pairs = await ar.load_pairs()
    details["pair_count"] = len(pairs)
    details["slugs"] = [p["slug"] for p in pairs]
    details["seed_again"] = await ar.seed_auto_responses()
    allowed = ar.allowed_channel_ids()
    details["allowed_channels"] = sorted(allowed)
    details["allowed_ok"] = GENERAL in allowed and SUPPORT_GENERAL in allowed and 1522234381157007450 in allowed
    details["matches"] = {
        "install": (ar.match_pair("How do I install OPS ROOM?", pairs) or {}).get("slug"),
        "free": (ar.match_pair("is it free?", pairs) or {}).get("slug"),
        "fsuipc": (ar.match_pair("Do I need FSUIPC?", pairs) or {}).get("slug"),
        "xplane": (ar.match_pair("x-plane 12 support", pairs) or {}).get("slug"),
        "new_pc": (ar.match_pair("moving to a new PC, licence?", pairs) or {}).get("slug"),
    }
    now = [1000.0]
    responder = ar.AutoResponder(None, cooldown_seconds=20, clock=lambda: now[0])
    cfg = SimpleNamespace(
        auto_responder_enabled=True,
        auto_responder_channel_ids=str(GENERAL) + "," + str(SUPPORT_GENERAL) + ",1522234381157007450",
        auto_responder_cooldown_seconds=20,
        owner_user_id=int(config.owner_user_id or 0),
        support_dispatch_role_id=int(config.support_dispatch_role_id or 0),
        moderator_role_id=int(config.moderator_role_id or 0),
        ops_control_role_id=int(config.ops_control_role_id or 0),
        developer_role_id=int(config.developer_role_id or 0),
        beta_coordinator_role_id=int(config.beta_coordinator_role_id or 0),
    )
    ch = mock.Mock(spec=discord.TextChannel)
    ch.id = GENERAL
    ch.name = "general"
    ch.category = SimpleNamespace(name="01 | PUBLIC OPS FLOOR")
    member = mock.Mock(spec=discord.Member)
    member.id = 123456789012345678
    member.bot = False
    member.roles = []
    member.guild_permissions = SimpleNamespace(administrator=False, manage_messages=False, manage_guild=False)
    staff = mock.Mock(spec=discord.Member)
    staff.id = 123456789012345679
    staff.bot = False
    staff.roles = [SimpleNamespace(id=0, name="Moderator")]
    staff.guild_permissions = SimpleNamespace(administrator=False, manage_messages=False, manage_guild=False)

    def make_msg(author, content):
        msg = mock.Mock()
        msg.author = author
        msg.content = content
        msg.channel = ch
        msg.webhook_id = None
        msg.replies = []

        async def reply(content=None, **kwargs):
            msg.replies.append(content)
            return SimpleNamespace(id=1)

        msg.reply = reply
        return msg

    with mock.patch.object(ar, "config", cfg):
        m1 = make_msg(member, "how do I install this?")
        r1 = await responder.maybe_reply(m1)
        m2 = make_msg(member, "is it free?")
        r2 = await responder.maybe_reply(m2)
        now[0] += 25
        m3 = make_msg(staff, "how do I install this?")
        r3 = await responder.maybe_reply(m3)
        now[0] += 1
        m4 = make_msg(member, "is it free?")
        r4 = await responder.maybe_reply(m4)
    details["auto_flow"] = {
        "first": (r1 or {}).get("slug"),
        "cooldown_blocked": r2 is None,
        "staff_ignored": r3 is None,
        "after_cooldown": (r4 or {}).get("slug"),
        "reply_has_link": bool(m1.replies and "https://opsroom.live/" in m1.replies[0]),
    }
    details["ok"] = bool(
        15 <= len(pairs) <= 25
        and details["seed_again"] == 0
        and details["allowed_ok"]
        and details["matches"] == {"install": "install-update", "free": "is-it-free", "fsuipc": "no-fsuipc", "xplane": "simulator-support", "new_pc": "licence-new-pc"}
        and details["auto_flow"]["first"] == "install-update"
        and details["auto_flow"]["cooldown_blocked"]
        and details["auto_flow"]["staff_ignored"]
        and details["auto_flow"]["after_cooldown"] == "is-it-free"
        and details["auto_flow"]["reply_has_link"]
    )
    result["auto_responder"] = details


async def test_quick_replies_live(result):
    details = {"keys": sorted(qr.QUICK_REPLIES), "answers": {k: {"text": v[0], "link": v[1]} for k, v in qr.QUICK_REPLIES.items()}}
    checks = []
    for key, (text, link) in qr.QUICK_REPLIES.items():
        checks.append(link.startswith("https://") and (text + " " + link).count("http") == 1 and text.count("\n") <= 2)
    details["shape_ok"] = all(checks) and len(qr.QUICK_REPLIES) == 5
    details["ok"] = details["shape_ok"]
    result["quick_replies"] = details


async def init_db_for_live():
    # The bot already created the tables; just make sure the connection is open.
    await get_db()


async def main() -> None:
    result = {"started_at": datetime.now(timezone.utc).isoformat()}
    for name, fn in (
        ("state_and_commands", test_state_and_commands),
        ("bug_report_forum", test_bug_report_forum),
        ("bug_fix_closure", test_bug_fix_closure),
        ("feature_voting", test_feature_voting),
        ("milestone", test_milestone),
        ("auto_responder", test_auto_responder_live),
        ("quick_replies", test_quick_replies_live),
    ):
        try:
            await fn(result)
        except Exception as exc:
            result[name] = {"error": f"{type(exc).__name__}: {exc}", "ok": False}
    result["ok"] = all(bool(result.get(k, {}).get("ok")) for k in (
        "state_and_commands", "bug_report_forum", "bug_fix_closure",
        "feature_voting", "milestone", "auto_responder", "quick_replies",
    ))
    try:
        await close_db()
    except Exception:
        pass
    with open(RESULT_PATH, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(json.dumps(result, indent=2))
    import sys as _sys

    _sys.stdout.flush()
    os._exit(0)


asyncio.run(main())
