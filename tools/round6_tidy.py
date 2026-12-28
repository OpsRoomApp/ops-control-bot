"""Round 6 server tidy: #career-ladder, Pro channels, reception rename, Streamer
role grouping and the ticket-thread permission fix for open threads.

Run inside the bot container (env has DISCORD_TOKEN and GUILD_ID):

    docker exec -i ops-control-bot python - snapshot < round6_tidy.py
    docker exec -i ops-control-bot python - apply    < round6_tidy.py
    docker exec -i ops-control-bot python - verify   < round6_tidy.py

It never deletes a channel, role or message.
"""

import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

TOKEN = os.environ["DISCORD_TOKEN"]
GUILD = os.environ["GUILD_ID"]
API = "https://discord.com/api/v10"
UA = "DiscordBot (https://opsroom.live, 1.0)"

# --- ids from the live server (checked again at runtime by name) -------------
CAT_LIVE_OPS = "1522223687716175942"
CAT_PRO = "1586763606933111004"
PRO_ROLE = "1586740511526359091"
MEMBER_ROLE = "1532769094011588850"
STREAMER_ROLE = "1522243190709682266"
SERVER_HUB = "1568039830376419361"
CAT_RECEPTION = "1522060679106920519"
CAREER_NAME = "career-ladder"
CAREER_TOPIC = "Career rank-ups posted automatically by OPS CONTROL. Every promotion at OPS ROOM appears here."
PRO_LOUNGE = ("pro-lounge", "Pro chat: talk with other Pro members.")
PRO_PREVIEW = ("pro-preview", "Early looks at upcoming builds and packs for Pro members.")
STREAMER_COLOR = 0x9146FF
DB_PATH = os.environ.get("OPS_DB_PATH", "/app/data/ops-control.db")


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bot " + TOKEN,
            "User-Agent": UA,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raise RuntimeError("%s %s -> %s %s" % (method, path, exc.code, exc.read().decode()[:400]))


def state():
    return {
        "channels": api("GET", "/guilds/%s/channels" % GUILD),
        "roles": api("GET", "/guilds/%s/roles" % GUILD),
    }


def overwrites(ch):
    return [dict(o) for o in ch.get("permission_overwrites", [])]


def same_name(chans, name, parent_id=None):
    for ch in chans:
        if ch.get("name") == name and (parent_id is None or ch.get("parent_id") == parent_id):
            return ch
    return None


def snapshot():
    return state()


def ensure_channel(chans, name, parent_id, topic, ow, out):
    existing = same_name(chans, name, parent_id)
    if existing is None:
        existing = same_name(chans, name)
    if existing is not None:
        out.append({"channel": name, "action": "exists", "id": existing["id"]})
        if topic and existing.get("topic") != topic:
            api("PATCH", "/channels/%s" % existing["id"], {"topic": topic})
        return existing
    created = api("POST", "/guilds/%s/channels" % GUILD, {
        "name": name,
        "type": 0,
        "parent_id": parent_id,
        "topic": topic,
        "permission_overwrites": [
            {"id": str(o["id"]), "type": int(o["type"]), "allow": str(o["allow"]), "deny": str(o["deny"])}
            for o in ow
        ],
    })
    out.append({"channel": name, "action": "created", "id": created["id"], "parent_id": parent_id})
    return created


def open_ticket_threads():
    if not os.path.isfile(DB_PATH):
        return []
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT id, channel_id, user_id, username FROM tickets "
            "WHERE status = 'open' AND is_thread = 1 AND channel_id IS NOT NULL"
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []
    finally:
        con.close()


THREAD_CREATOR_ALLOW = 1024 | 2048 | 32768 | 16384 | 64 | 65536  # view+send+attach+embed+react+history
THREAD_MEMBER_ALLOW = 2048 | 32768 | 16384 | 64 | 65536  # no view


def fix_open_threads(out):
    for row in open_ticket_threads():
        tid = str(row["channel_id"])
        uid = str(row["user_id"])
        for target, allow in ((uid, THREAD_CREATOR_ALLOW), (MEMBER_ROLE, THREAD_MEMBER_ALLOW)):
            rtype = 1 if target == uid else 0
            entry = {"thread": tid, "target": target, "type": rtype}
            try:
                api("PUT", "/channels/%s/permissions/%s" % (tid, target), {
                    "allow": str(allow), "deny": "0", "type": rtype,
                })
                entry["ok"] = True
            except RuntimeError as exc:
                entry["ok"] = False
                entry["error"] = str(exc)
            out.append(entry)


def apply():
    out = []
    st = snapshot()
    chans, roles = st["channels"], st["roles"]
    role_by_id = {r["id"]: r for r in roles}

    # 1. #career-ladder under 05 | LIVE OPERATIONS, read-only for members:
    #    copy the read-only overwrites of #release-notes (view only for
    #    @everyone, bot posts, staff can read but not post).
    release_notes = same_name(chans, "release-notes")
    if release_notes is None:
        raise RuntimeError("release-notes channel not found; cannot copy read-only overwrites")
    career_ow = overwrites(release_notes)
    career = ensure_channel(chans, CAREER_NAME, CAT_LIVE_OPS, CAREER_TOPIC, career_ow, out)

    # 2. #pro-lounge and #pro-preview in 02 | PRO, overwrites copied from the
    #    Pro category (Pro role views and sends; staff see; @everyone cannot view).
    pro_cat = next((c for c in chans if c["id"] == CAT_PRO), None)
    if pro_cat is None:
        raise RuntimeError("Pro category not found")
    pro_ow = overwrites(pro_cat)
    ensure_channel(chans, PRO_LOUNGE[0], CAT_PRO, PRO_LOUNGE[1], pro_ow, out)
    ensure_channel(chans, PRO_PREVIEW[0], CAT_PRO, PRO_PREVIEW[1], pro_ow, out)

    # 3. #server-hub -> #reception (name kept unique; category move is attempted
    #    but a type-20 channel may refuse a parent change).
    hub = next((c for c in chans if c["id"] == SERVER_HUB), None)
    if hub is not None:
        try:
            api("PATCH", "/channels/%s" % hub["id"], {"name": "reception", "parent_id": CAT_RECEPTION})
            out.append({"channel": "server-hub", "action": "renamed+parent", "id": hub["id"]})
        except RuntimeError as exc:
            try:
                api("PATCH", "/channels/%s" % hub["id"], {"name": "reception"})
                out.append({"channel": "server-hub", "action": "renamed", "id": hub["id"], "note": str(exc)[:160]})
            except RuntimeError as exc2:
                out.append({"channel": "server-hub", "action": "failed", "id": hub["id"], "error": str(exc2)})

    # 4. Streamer role: distinct colour + own member-list group (hoisted), placed
    #    with the other earned/dynamic roles.
    streamer = role_by_id.get(STREAMER_ROLE)
    if streamer is not None:
        anchor = role_by_id.get(PRO_ROLE)
        pos = int(anchor["position"]) if anchor else int(streamer["position"])
        body = {"color": STREAMER_COLOR, "hoist": True}
        try:
            api("PATCH", "/guilds/%s/roles/%s" % (GUILD, STREAMER_ROLE), {**body, "position": pos})
        except RuntimeError as exc:
            out.append({"role": "Streamer", "action": "position_failed", "error": str(exc)[:200]})
            api("PATCH", "/guilds/%s/roles/%s" % (GUILD, STREAMER_ROLE), body)
        out.append({"role": "Streamer", "action": "updated", "color": STREAMER_COLOR, "hoist": True})

    # 5. Open ticket threads created before the fix: grant creator send+attach.
    fix_open_threads(out)

    out.append({"career_ladder_id": career["id"]})
    return out


def verify():
    st = snapshot()
    chans, roles = st["channels"], st["roles"]
    role_by_id = {r["id"]: r for r in roles}
    checks = []

    def check(name, ok, detail=None):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    career = same_name(chans, CAREER_NAME, CAT_LIVE_OPS)
    check("career-ladder exists in 05 | LIVE OPERATIONS", career is not None,
          {"id": career["id"] if career else None, "topic": career.get("topic") if career else None})
    if career:
        ow = {o["id"]: (int(o["allow"]), int(o["deny"])) for o in career.get("permission_overwrites", [])}
        ev = ow.get(GUILD, (0, 0))  # @everyone overwrite id == guild id
        everyone_role = next(r for r in roles if r["name"] == "@everyone")
        ev = ow.get(everyone_role["id"], (0, 0))
        allow, deny = ev
        check("career-ladder @everyone can view, cannot send",
              bool(allow & 1024) and bool(deny & 2048) and not bool(allow & 2048), {"allow": allow, "deny": deny})
        bot_role = next((r for r in roles if r["name"] == "OPS CONTROL"), None)
        bot_ow = ow.get(bot_role["id"], (0, 0)) if bot_role else (0, 0)
        bot_perms = int(bot_role["permissions"]) if bot_role else 0
        can_attach = bool(bot_ow[0] & 32768) or bool(bot_perms & 32768)
        check("career-ladder bot can send and attach the rank card",
              bool(bot_ow[0] & 2048) and not (bot_ow[1] & 2048) and can_attach,
              {"overwrite_allow": bot_ow[0], "role_attach": bool(bot_perms & 32768),
               "role_admin": bool(bot_perms & 8)})
        staff_ok = True
        staff_detail = {}
        for rname in ("Moderator", "Support Dispatch", "Beta Coordinator"):
            rr = next((r for r in roles if r["name"] == rname), None)
            if rr:
                s_allow, s_deny = ow.get(rr["id"], (0, 0))
                staff_detail[rname] = {"allow": s_allow, "deny": s_deny}
                # Read-only channel like #release-notes: staff see it (view from
                # @everyone allow), posting stays with the bot; admins bypass.
                if (s_deny & 1024) or (s_deny & 65536):
                    staff_ok = False
        check("career-ladder staff can read the channel", staff_ok, staff_detail)

    for cname, topic in (PRO_LOUNGE, PRO_PREVIEW):
        ch = same_name(chans, cname, CAT_PRO)
        check("%s exists in 02 | PRO" % cname, ch is not None,
              {"id": ch["id"] if ch else None, "topic": ch.get("topic") if ch else None})
        if ch:
            ow = {o["id"]: (int(o["allow"]), int(o["deny"])) for o in ch.get("permission_overwrites", [])}
            everyone_role = next(r for r in roles if r["name"] == "@everyone")
            ev_a, ev_d = ow.get(everyone_role["id"], (0, 0))
            check("%s hidden from @everyone" % cname, bool(ev_d & 1024) and not bool(ev_a & 1024),
                  {"allow": ev_a, "deny": ev_d})
            pa, pd = ow.get(PRO_ROLE, (0, 0))
            check("%s Pro role can view and send" % cname,
                  bool(pa & 1024) and bool(pa & 2048) and bool(pa & 32768), {"allow": pa})
            staff_ok = True
            for rname in ("Moderator", "Support Dispatch", "OPS CONTROL"):
                rr = next((r for r in roles if r["name"] == rname), None)
                if rr:
                    sa, sd = ow.get(rr["id"], (0, 0))
                    if not (sa & 1024) or (sd & 1024):
                        staff_ok = False
            check("%s staff can see" % cname, staff_ok)

    hub = next((c for c in chans if c["id"] == SERVER_HUB), None)
    check("server-hub renamed to reception", hub is not None and hub.get("name") == "reception",
          {"name": hub.get("name") if hub else None, "parent_id": hub.get("parent_id") if hub else None,
           "type": hub.get("type") if hub else None})
    check("no channel named brefing", same_name(chans, "brefing") is None)

    streamer = role_by_id.get(STREAMER_ROLE)
    check("Streamer has its own colour and member-list group",
          streamer is not None and int(streamer["color"]) == STREAMER_COLOR and streamer["hoist"] is True,
          {"color": hex(int(streamer["color"])) if streamer else None,
           "hoist": streamer.get("hoist") if streamer else None,
           "position": streamer.get("position") if streamer else None})
    groups = {}
    for rname in ("Now Flying", "Streamer", "Butter", "Photographer of the Week"):
        rr = next((r for r in roles if r["name"] == rname), None)
        if rr:
            groups[rname] = {"color": hex(int(rr["color"])), "hoist": rr["hoist"], "position": rr["position"]}
    colours = [g["color"] for g in groups.values()]
    check("Now Flying / Streamer / Butter / Photographer have distinct colours",
          len(groups) == 4 and len(set(colours)) == 4, groups)
    check("Now Flying / Streamer / Butter / Photographer are hoisted",
          len(groups) == 4 and all(g["hoist"] for g in groups.values()))
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "verify"
    if mode == "snapshot":
        print(json.dumps(snapshot(), indent=1))
    elif mode == "apply":
        print(json.dumps({"out": apply(), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1))
    elif mode == "verify":
        print(json.dumps(verify(), indent=1))
    else:
        raise SystemExit("usage: snapshot | apply | verify")


if __name__ == "__main__":
    main()
