"""Live role tests for the server tidy round.

Calls the production chooser panel, verify button, /betatester command and
Pro role service against the live OPS ROOM server, using the bot's own
member as the test member. Every test role is removed afterwards.

Run inside the bot container:  python /tmp/live_role_tests.py
"""
import asyncio
import json
import os
import sqlite3
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest import mock

import discord

from bot.cogs import betatester as bt_module
from bot.cogs.betatester import BetaTesterCog
from bot.database import close_db
from bot.cogs.roles_cog import PersistentRolePanel
from bot.cogs.verify import VerifyView
from bot.config import config
from bot.services import pro as pro_service

API = "https://discord.com/api/v10"
TOKEN = os.environ["DISCORD_TOKEN"]
GID = int(config.guild_id)
BOT_ID = 1532784515418951721

CHOOSER_CHANNEL = 1532758789223219282
CHOOSER_MESSAGE = 1537244010836394055
BRIEFING_ROLE = 1522333693014839296
PRO_ROLE = 1586740511526359091
MEMBER_ROLE = 1532769094011588850
VERIFIED_TESTER = 1522240748420989169
PUBLIC_BETA = 1522240651368992918
OPS_CONTROL_ROLE = 1532786008926589008
MODERATOR_ROLE = 1522239890597745544
STAFF_IDS = {
    1522239628298424430,
    1522239714164478033,
    1522239775099322459,
    1522239890597745544,
    1522240043685646348,
    1522236548005892196,
    OPS_CONTROL_ROLE,
}
FORBIDDEN_IDS = STAFF_IDS | {PRO_ROLE, MEMBER_ROLE, VERIFIED_TESTER, PUBLIC_BETA, 1532761317876961400, GID}


def rest(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bot " + TOKEN)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "DiscordBot (https://opsroom.live, 1.0)")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:200]}") from e


def current_role_ids():
    _, member = rest("GET", f"/guilds/{GID}/members/{BOT_ID}")
    return {int(r) for r in member["roles"]}


_, roles_raw = rest("GET", f"/guilds/{GID}/roles")
_, member_raw = rest("GET", f"/guilds/{GID}/members/{BOT_ID}")
INITIAL_ROLES = {int(r) for r in member_raw["roles"]}


class LiveRole:
    def __init__(self, data):
        self.id = int(data["id"])
        self.name = data["name"]
        self.mention = f"<@&{self.id}>"

    def __repr__(self):
        return f"<Role {self.name} {self.id}>"


ROLES = {int(r["id"]): LiveRole(r) for r in roles_raw}


class LiveGuild:
    def __init__(self, bot_id):
        self.id = GID
        self.name = "OPS ROOM"
        self._bot_id = bot_id

    @property
    def roles(self):
        return list(ROLES.values())

    def get_role(self, rid):
        try:
            return ROLES.get(int(rid))
        except (TypeError, ValueError):
            return None

    def get_member(self, uid):
        return MEMBER if int(uid) == self._bot_id else None


GUILD = LiveGuild(BOT_ID)


def make_member():
    member = mock.Mock(spec=discord.Member)
    member.id = BOT_ID
    member.name = "OPS CONTROL"
    member.display_name = "OPS CONTROL"
    member.mention = f"<@{BOT_ID}>"
    member.bot = True
    member.guild_permissions = SimpleNamespace(administrator=True)
    member.roles = [ROLES[r] for r in current_role_ids() if r in ROLES]
    member.calls = []

    async def add_roles(*roles, reason=None):
        for role in roles:
            rest("PUT", f"/guilds/{GID}/members/{BOT_ID}/roles/{role.id}")
            if role not in member.roles:
                member.roles.append(role)
            member.calls.append(["add", role.id, role.name, reason])

    async def remove_roles(*roles, reason=None):
        for role in roles:
            rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{role.id}")
            member.roles = [r for r in member.roles if r.id != role.id]
            member.calls.append(["remove", role.id, role.name, reason])

    member.add_roles = add_roles
    member.remove_roles = remove_roles
    return member


MEMBER = make_member()


class Resp:
    def __init__(self):
        self.messages = []

    def is_done(self):
        return bool(self.messages)

    async def send_message(self, content=None, ephemeral=False, **kw):
        self.messages.append({"content": content, "ephemeral": ephemeral})


class Inter:
    def __init__(self, user, guild, channel_id=0):
        self.user = user
        self.guild = guild
        self.guild_id = guild.id
        self.channel_id = channel_id
        self.response = Resp()


class BotStub:
    def get_guild(self, gid):
        return GUILD if int(gid) == GID else None


async def main():
    result = {
        "member_id": BOT_ID,
        "initial_roles": sorted(ROLES[r].name for r in INITIAL_ROLES if r in ROLES),
        "tests": {},
    }

    # 0. Live chooser message as it now sits in #choose-roles.
    _, msg = rest("GET", f"/channels/{CHOOSER_CHANNEL}/messages/{CHOOSER_MESSAGE}")
    buttons = []
    for row in msg.get("components", []):
        for c in row.get("components", []):
            buttons.append({"label": c.get("label"), "custom_id": c.get("custom_id")})
    result["chooser_message"] = {
        "id": msg["id"],
        "channel_id": CHOOSER_CHANNEL,
        "title": msg["embeds"][0].get("title"),
        "description": msg["embeds"][0].get("description"),
        "buttons": buttons,
        "edited_at": msg.get("edited_timestamp"),
    }

    # 1. Chooser panel (production view).
    panel = PersistentRolePanel()
    offered = [(c.label, c.custom_id) for c in panel.children]
    ids = {int(c.custom_id.split(":")[-1]) for c in panel.children}
    missing = [rid for rid in ids if rid not in ROLES]
    forbidden_offered = sorted(ROLES[r].name for r in ids if r in FORBIDDEN_IDS)
    result["tests"]["chooser"] = {
        "offered": offered,
        "missing_live_roles": missing,
        "forbidden_offered": forbidden_offered,
    }
    member = make_member()
    btn = next(c for c in panel.children if c.custom_id == f"role:id:{BRIEFING_ROLE}")
    inter = Inter(member, GUILD)
    await btn.callback(inter)
    added_msg = inter.response.messages[0]["content"] if inter.response.messages else None
    has_after_add = BRIEFING_ROLE in current_role_ids()
    inter2 = Inter(member, GUILD)
    await btn.callback(inter2)
    removed_msg = inter2.response.messages[0]["content"] if inter2.response.messages else None
    has_after_remove = BRIEFING_ROLE in current_role_ids()
    inter3 = Inter(member, GUILD)
    await panel._toggle(inter3, PRO_ROLE, "Pro")
    guard_msg = inter3.response.messages[0]["content"] if inter3.response.messages else None
    pro_held = PRO_ROLE in current_role_ids()
    inter4 = Inter(member, GUILD)
    await panel._toggle(inter4, MODERATOR_ROLE, "Moderator")
    guard_msg2 = inter4.response.messages[0]["content"] if inter4.response.messages else None
    mod_held = MODERATOR_ROLE in current_role_ids()
    result["tests"]["chooser"].update(
        {
            "click_add": added_msg,
            "role_present_after_add": has_after_add,
            "click_again_remove": removed_msg,
            "role_present_after_remove": has_after_remove,
            "guard_pro": guard_msg,
            "pro_role_granted": pro_held,
            "guard_moderator": guard_msg2,
            "moderator_role_granted": mod_held,
        }
    )

    # 2. Verify button (production view, live config).
    member = make_member()
    view = VerifyView()
    inter = Inter(member, GUILD, channel_id=config.verify_channel_id)
    await view.children[0].callback(inter)
    verify_msg = inter.response.messages[0]["content"] if inter.response.messages else None
    member_added = MEMBER_ROLE in current_role_ids()
    rest("DELETE", f"/guilds/{GID}/members/{BOT_ID}/roles/{MEMBER_ROLE}")
    member_removed = MEMBER_ROLE not in current_role_ids()
    result["tests"]["verify"] = {
        "config_member_role_id": config.verify_member_role_id,
        "live_role_name": ROLES[config.verify_member_role_id].name if config.verify_member_role_id in ROLES else None,
        "response": verify_msg,
        "member_role_added": member_added,
        "member_role_removed_after_test": member_removed,
    }

    # 3. /betatester add + remove (production command).
    db_path = config.database_path
    con = sqlite3.connect(db_path)
    had_user_row = con.execute("SELECT 1 FROM users WHERE id=?", (BOT_ID,)).fetchone() is not None
    con.close()
    cog = BetaTesterCog(BotStub())
    patcher = mock.patch.object(bt_module, "send_log", new=mock.AsyncMock())
    patcher.start()
    try:
        member = make_member()
        inter = Inter(member, GUILD)
        await cog.betatester.callback(cog, inter, "add", member)
        add_msg = inter.response.messages[0]["content"] if inter.response.messages else None
        roles_after_add = current_role_ids()
        member2 = make_member()
        inter2 = Inter(member2, GUILD)
        await cog.betatester.callback(cog, inter2, "remove", member2)
        remove_msg = inter2.response.messages[0]["content"] if inter2.response.messages else None
        roles_after_remove = current_role_ids()
    finally:
        patcher.stop()
    if not had_user_row:
        con = sqlite3.connect(db_path)
        con.execute("DELETE FROM users WHERE id=?", (BOT_ID,))
        con.commit()
        con.close()
    result["tests"]["betatester"] = {
        "config_verified_tester_role_id": config.verified_tester_role_id,
        "config_public_beta_role_id": config.public_beta_role_id,
        "live_names": [
            ROLES[config.verified_tester_role_id].name,
            ROLES[config.public_beta_role_id].name,
        ],
        "add_response": add_msg,
        "verified_tester_added": VERIFIED_TESTER in roles_after_add,
        "public_beta_added": PUBLIC_BETA in roles_after_add,
        "remove_response": remove_msg,
        "verified_tester_removed": VERIFIED_TESTER not in roles_after_remove,
        "public_beta_removed": PUBLIC_BETA not in roles_after_remove,
    }

    # 4. Pro role add + remove (production Pro service).
    global MEMBER
    MEMBER = make_member()
    add_outcome = await pro_service.apply_pro_role(BotStub(), BOT_ID, True, reason="live role test")
    pro_added = PRO_ROLE in current_role_ids()
    remove_outcome = await pro_service.apply_pro_role(BotStub(), BOT_ID, False, reason="live role test cleanup")
    pro_removed = PRO_ROLE not in current_role_ids()
    result["tests"]["pro"] = {
        "config_pro_role_id": config.pro_role_id,
        "live_role_name": ROLES[config.pro_role_id].name if config.pro_role_id in ROLES else None,
        "add_outcome": add_outcome,
        "pro_role_added": pro_added,
        "remove_outcome": remove_outcome,
        "pro_role_removed": pro_removed,
    }

    final = current_role_ids()
    result["final_roles"] = sorted(ROLES[r].name for r in final if r in ROLES)
    result["roles_restored_to_initial"] = final == INITIAL_ROLES

    with open("/tmp/role_test_results.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)

    print("CHOOSER MESSAGE:", result["chooser_message"]["title"], "| buttons:", len(buttons))
    for key in ("chooser", "verify", "betatester", "pro"):
        print("---", key.upper())
        for kk, vv in result["tests"][key].items():
            if kk == "offered":
                print("  offered:", [x[0] for x in vv])
            else:
                print(f"  {kk}: {vv}")
    print("FINAL ROLES == INITIAL:", result["roles_restored_to_initial"], result["final_roles"])
    await close_db()


asyncio.run(main())
