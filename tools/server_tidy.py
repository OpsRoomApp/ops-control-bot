"""OPS ROOM server tidy round (2026-12-27): snapshot / apply / verify.

Stdlib only. Reads DISCORD_TOKEN and GUILD_ID from the environment, or from
--env-file (KEY=VALUE lines) when present.

    python tools/server_tidy.py dump
    python tools/server_tidy.py apply --before before.json
    python tools/server_tidy.py verify --before before.json --out after.json --report report.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://discord.com/api/v10"
CATEGORY = 4

# Category renames and final order: (old name, new name, position)
CATEGORY_PLAN = [
    ("00 | RECEPTION", "00 | RECEPTION", 0),
    ("01 | PUBLIC OPS FLOOR", "01 | PUBLIC OPS FLOOR", 1),
    ("07 | PRO", "02 | PRO", 2),
    ("02 | SUPPORT DESK", "03 | SUPPORT DESK", 3),
    ("03 | PUBLIC BETA", "04 | PUBLIC BETA", 4),
    ("04 | LIVE OPERATIONS", "05 | LIVE OPERATIONS", 5),
    ("VOICE | OPERATIONS", "VOICE | OPERATIONS", 6),
    ("06 | CREW AREA", "06 | CREW AREA", 7),
    # Kept: still holds the ticket transcript channel used by the bot.
    ("05 | Tickets and Support", "07 | TICKETS AND SUPPORT", 8),
]
ARCHIVE_CATEGORY = "99 | ARCHIVE"
ARCHIVE_POSITION = 9

# Channels moved to 99 | ARCHIVE, in order.
ARCHIVE_CHANNELS = [
    (1532859145202565220, "support"),
    (1532835252970586213, "bug-reports"),
    (1522235656158445589, "support-log"),
    (1543820096722567218, "ticket-13-valor"),
]
SERVER_HUB_ID = 1568039830376419361

# Role rename: fix the misspelled Briefing role name.
ROLE_RENAMES = {1522333693014839296: "Briefing"}

# Channel topics for channels that have none (text, announcement and forum).
TOPICS = {
    1536709558704283800: "Bait channel for scammers. Any message here gets a timeout.",
    1522222613991260403: "Welcome posts for new members.",
    1522225386719809718: "Server rules and how to appeal.",
    1522225431242080377: "Official OPS ROOM announcements.",
    1522225534514499724: "OPS ROOM download links.",
    1522225470089855146: "Release notes for each OPS ROOM version.",
    1538901155583889488: "What is in progress and what comes next.",
    1538004661741822023: "Guides, links and useful resources.",
    1532758789223219282: "Pick your simulator and role labels here.",
    1536723890259099839: "Click Verify Me to unlock the server.",
    1522225570711077034: "General chat about OPS ROOM and flight sim.",
    1522225608468463627: "Chat about Microsoft Flight Simulator.",
    1522225708892688506: "VATSIM flights, events and online ATC talk.",
    1522225757806526585: "Share screenshots and your simulator setup.",
    1522225823053119559: "Share clips and streams. No spam.",
    1522225886282121447: "Open a support ticket with the buttons below.",
    1532821560535027823: "Ask quick support questions here.",
    1522225913847353484: "Known issues and current workarounds.",
    1522234381157007450: "Help with installing and updating OPS ROOM.",
    1522234516922433661: "Share feedback and suggest new features.",
    1522234428515156028: "Report bugs in OPS ROOM. One thread per bug.",
    1522234994775294143: "Notices for public beta testers.",
    1522235025712742471: "Feedback from public beta testers.",
    1522235073787859156: "Test results and reports from the beta.",
    1522235254587261119: "Talk about the latest beta updates.",
    1522235203182002217: "Report what works and what breaks with sims and addons.",
    1522235406819786782: "Live ATIS, METAR and NOTAM posts.",
    1533396716873842868: "VATSIM events posted by the bot.",
    1533447716359639131: "Takeoff and landing posts from the community.",
    1522235575090806784: "Notes and tasks for staff.",
    1522235620397678632: "Moderation actions and automod warnings.",
    1522235656158445589: "Old support log, kept for history.",
    1522235694620344381: "Staff notes about support tickets.",
    1522235736479502456: "Planning and discussion for the next release.",
    1532756714468675584: "Staff-only moderation notes and alerts.",
    1532821757181034568: "Bot logs: starts, stops, joins and leaves.",
    1532835195844038666: "Transcripts of closed support tickets.",
    1532835252970586213: "Old bug report feed, kept for history.",
    1543820096722567218: "Old support ticket channel, kept for history.",
    1532859145202565220: "Archived support forum, kept for history.",
}

STAFF_NAMES = (
    "System Admin",
    "Developer",
    "Support Dispatch",
    "Moderator",
    "Beta Coordinator",
    "Operations Director",
)
STAFF_ALLOW = 1024 | (1 << 20)  # same allow value staff roles have in 06 | CREW AREA
BOT_ALLOW = 274877910016
VIEW_CHANNEL = 1024

CHOOSE_ROLES_CHANNEL_ID = 1532758789223219282
CHOOSE_ROLES_MESSAGE_ID = 1537244010836394055
CHOOSE_ROLES_BUTTONS = [
    (1522242332051902495, "MSFS 2020"),
    (1522242451816054814, "MSFS 2024"),
    (1522243082488385556, "VATSIM Pilot"),
    (1522243190709682266, "Streamer"),
    (1522335128137891892, "OBS Tools"),
    (1522334893349015752, "Camera and Charts"),
    (1522334774746812558, "Performance"),
    (1522334694484738130, "Ground Control"),
    (1522333870526169221, "VATSIM FIDS"),
    (1522333693014839296, "Briefing"),
    (1522243311417426045, "Dispatch"),
    (1522335332140454069, "Live Map"),
]


def load_env(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def token() -> str:
    tok = (os.environ.get("DISCORD_TOKEN") or "").strip()
    if not tok:
        raise SystemExit("DISCORD_TOKEN is not set")
    return tok


def guild_id() -> str:
    gid = (os.environ.get("GUILD_ID") or "").strip()
    if not gid:
        raise SystemExit("GUILD_ID is not set")
    return gid


def api(method: str, path: str, body: object | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bot " + token())
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "DiscordBot (https://opsroom.live, 1.0)")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise SystemExit(f"Discord API {method} {path} -> HTTP {exc.code}: {detail}") from exc


def overwrite_view(overwrites: list[dict]) -> list[dict]:
    out = []
    for ow in overwrites or []:
        out.append(
            {
                "id": str(ow.get("id")),
                "type": ow.get("type"),
                "allow": int(ow.get("allow", 0)),
                "deny": int(ow.get("deny", 0)),
            }
        )
    return sorted(out, key=lambda o: (o["type"], o["id"]))


def snapshot() -> dict:
    gid = guild_id()
    guild = api("GET", f"/guilds/{gid}")
    roles = api("GET", f"/guilds/{gid}/roles")
    channels = api("GET", f"/guilds/{gid}/channels")
    role_by_id = {str(r["id"]): r for r in roles}

    def ow_label(ow: dict) -> dict:
        rid = str(ow["id"])
        role = role_by_id.get(rid)
        if role is not None:
            name = "@everyone" if rid == gid else role.get("name", rid)
        else:
            name = f"member:{rid}"
        return {**ow, "name": name}

    cats = sorted([c for c in channels if c.get("type") == CATEGORY], key=lambda c: c.get("position", 0))
    cat_by_id = {str(c["id"]): c for c in cats}
    result = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "guild": {"id": str(guild["id"]), "name": guild.get("name")},
        "roles": [
            {
                "id": str(r["id"]),
                "name": r.get("name"),
                "position": r.get("position"),
                "color": r.get("color"),
                "hoist": r.get("hoist"),
                "mentionable": r.get("mentionable"),
                "managed": r.get("managed"),
                "permissions": str(r.get("permissions", "0")),
            }
            for r in sorted(roles, key=lambda r: r.get("position", 0))
        ],
        "categories": [],
    }
    for cat in cats:
        result["categories"].append(
            {
                "id": str(cat["id"]),
                "name": cat.get("name"),
                "position": cat.get("position"),
                "overwrites": [ow_label(o) for o in overwrite_view(cat.get("permission_overwrites", []))],
                "channels": [],
            }
        )
    out_cat = {c["id"]: c for c in result["categories"]}
    uncategorized = []
    others = sorted([c for c in channels if c.get("type") != CATEGORY], key=lambda c: c.get("position", 0))
    for ch in others:
        parent = str(ch.get("parent_id")) if ch.get("parent_id") else None
        entry = {
            "id": str(ch["id"]),
            "name": ch.get("name"),
            "type": ch.get("type"),
            "position": ch.get("position"),
            "parent_id": parent,
            "topic": ch.get("topic"),
            "overwrites": [ow_label(o) for o in overwrite_view(ch.get("permission_overwrites", []))],
        }
        if parent and parent in out_cat:
            out_cat[parent]["channels"].append(entry)
        else:
            uncategorized.append(entry)
    for cat in result["categories"]:
        cat["channels"].sort(key=lambda c: c.get("position", 0))
    result["uncategorized"] = uncategorized
    return result


def _ctx(before: dict) -> dict:
    role_by_name = {r["name"]: r for r in before["roles"]}
    gid = before["guild"]["id"]
    cat_by_name = {c["name"]: c for c in before["categories"]}
    channels = {}
    for cat in before["categories"]:
        for ch in cat["channels"]:
            channels[int(ch["id"])] = ch
    for ch in before["uncategorized"]:
        channels[int(ch["id"])] = ch
    return {"gid": gid, "role_by_name": role_by_name, "cat_by_name": cat_by_name, "channels": channels}


def archive_overwrites(before: dict) -> list[dict]:
    ctx = _ctx(before)
    rows = [{"id": ctx["gid"], "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)}]
    for name in STAFF_NAMES:
        role = ctx["role_by_name"].get(name)
        if role is None:
            raise SystemExit(f"missing staff role {name!r}")
        rows.append({"id": role["id"], "type": 0, "allow": str(STAFF_ALLOW), "deny": "0"})
    bot = ctx["role_by_name"].get("OPS CONTROL")
    if bot is not None:
        rows.append({"id": bot["id"], "type": 0, "allow": str(BOT_ALLOW), "deny": "0"})
    return rows


def cmd_dump(args: argparse.Namespace) -> None:
    data = snapshot()
    text = json.dumps(data, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)


def cmd_apply(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    ctx = _ctx(before)
    gid = ctx["gid"]
    if ARCHIVE_CATEGORY in ctx["cat_by_name"]:
        raise SystemExit(f"category {ARCHIVE_CATEGORY!r} already exists; nothing to do")

    # 1. Rename categories (old high numbers first, so no name is reused mid-way).
    for old, new, _pos in sorted(CATEGORY_PLAN, key=lambda x: -x[2]):
        if old == new:
            continue
        cat_id = ctx["cat_by_name"][old]["id"]
        api("PATCH", f"/channels/{cat_id}", {"name": new})
        print(f"renamed category {old!r} -> {new!r}")

    # 2. New staff-only archive category.
    overwrites = archive_overwrites(before)
    archive = api(
        "POST",
        f"/guilds/{gid}/channels",
        {
            "name": ARCHIVE_CATEGORY,
            "type": CATEGORY,
            "position": ARCHIVE_POSITION,
            "permission_overwrites": overwrites,
        },
    )
    archive_id = str(archive["id"])
    print(f"created category {ARCHIVE_CATEGORY!r} id={archive_id}")

    # 3. Move archive channels (history kept; overwrites synced to the category).
    for pos, (cid, name) in enumerate(ARCHIVE_CHANNELS):
        api(
            "PATCH",
            f"/channels/{cid}",
            {
                "parent_id": archive_id,
                "position": pos,
                "permission_overwrites": overwrites,
                "lock_permissions": True,
            },
        )
        print(f"archived #{name} id={cid}")

    # 4. server-hub into 00 | RECEPTION. Discord channel type 20 (server hub)
    #    ignores parent_id, so this is best effort and reported either way.
    reception_id = ctx["cat_by_name"]["00 | RECEPTION"]["id"]
    hub = api("PATCH", f"/channels/{SERVER_HUB_ID}", {"parent_id": reception_id, "position": 10})
    if str(hub.get("parent_id") or "") == reception_id:
        print(f"moved server-hub id={SERVER_HUB_ID} into 00 | RECEPTION")
    else:
        print("server-hub: Discord kept it outside categories (channel type 20)")

    # 5. Final category order (bulk position update).
    name_to_id = {old: ctx["cat_by_name"][old]["id"] for old, _new, _pos in CATEGORY_PLAN}
    positions = []
    for old, new, pos in CATEGORY_PLAN:
        positions.append({"id": name_to_id[old], "position": pos})
    positions.append({"id": archive_id, "position": ARCHIVE_POSITION})
    api("PATCH", f"/guilds/{gid}/channels", positions)
    print("category order set:", ", ".join(new for _old, new, _p in CATEGORY_PLAN) + ", " + ARCHIVE_CATEGORY)

    # 6. Topics on channels that have none.
    current = snapshot()
    by_id = {}
    for cat in current["categories"]:
        for ch in cat["channels"]:
            by_id[int(ch["id"])] = ch
    for ch in current["uncategorized"]:
        by_id[int(ch["id"])] = ch
    filled = 0
    for cid, topic in TOPICS.items():
        ch = by_id.get(cid)
        if ch is None:
            raise SystemExit(f"topic target channel {cid} not found")
        if ch.get("topic"):
            continue
        api("PATCH", f"/channels/{cid}", {"topic": topic})
        filled += 1
    print(f"topics set on {filled} channel(s)")

    # 7. Role rename: Brefing -> Briefing.
    for rid, new_name in ROLE_RENAMES.items():
        api("PATCH", f"/guilds/{gid}/roles/{rid}", {"name": new_name})
        print(f"renamed role {rid} -> {new_name!r}")


def cmd_chooser(args: argparse.Namespace) -> None:
    """Rewrite the choose-roles panel message with the live self-assignable roles."""
    rows = []
    for start in range(0, len(CHOOSE_ROLES_BUTTONS), 4):
        chunk = CHOOSE_ROLES_BUTTONS[start:start + 4]
        rows.append(
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": 2,
                        "label": label,
                        "custom_id": f"role:id:{role_id}",
                    }
                    for role_id, label in chunk
                ],
            }
        )
    payload = {
        "embeds": [
            {
                "title": "OPS ROOM - Select Your Roles",
                "description": (
                    "Click a button to add a role. Click it again to remove it.\n\n"
                    "**Simulators:** MSFS 2020 | MSFS 2024\n"
                    "**Role labels:** VATSIM Pilot, Streamer, OBS Tools, Camera and Charts, "
                    "Performance, Ground Control, VATSIM FIDS, Briefing, Dispatch, Live Map"
                ),
                "color": 0x6366F1,
                "footer": {"text": "OPS ROOM Role Panel"},
            }
        ],
        "components": rows,
    }
    result = api(
        "PATCH",
        f"/channels/{CHOOSE_ROLES_CHANNEL_ID}/messages/{CHOOSE_ROLES_MESSAGE_ID}",
        payload,
    )
    print(f"updated choose-roles message {result['id']} with {len(CHOOSE_ROLES_BUTTONS)} buttons")


def _bits(n: int) -> list[int]:
    return [i for i in range(53) if n & (1 << i)]


def cmd_verify(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    after = snapshot()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(after, indent=2) + "\n")

    failures: list[str] = []
    expected_cat = {new: pos for _old, new, pos in CATEGORY_PLAN}
    expected_cat[ARCHIVE_CATEGORY] = ARCHIVE_POSITION
    before_cat_by_id = {c["id"]: c for c in before["categories"]}
    after_cat_by_id = {c["id"]: c for c in after["categories"]}
    if len(after_cat_by_id) != len(before_cat_by_id) + 1:
        failures.append("category count is not before + 1")

    # 1. Categories: same ids, expected names/positions; existing overwrites untouched.
    seen_names = {}
    for c in after["categories"]:
        seen_names[c["name"]] = c
        if expected_cat.get(c["name"]) != c["position"]:
            failures.append(f"category order: {c['name']} at {c['position']}")
    for name, pos in expected_cat.items():
        if name not in seen_names:
            failures.append(f"missing category {name}")
    for cid, bcat in before_cat_by_id.items():
        acat = after_cat_by_id.get(cid)
        if acat is None:
            failures.append(f"category id changed/missing: {bcat['name']}")
            continue
        if acat["overwrites"] != bcat["overwrites"]:
            failures.append(f"category overwrites changed: {acat['name']}")
        if bcat["name"] == "07 | PRO" and acat["name"] != "02 | PRO":
            failures.append("Pro category not renamed to 02 | PRO")

    # 2. Channels: ids, names, types unchanged; parents/topics only where planned.
    before_ch = {}
    for c in before["categories"]:
        for ch in c["channels"]:
            before_ch[ch["id"]] = (c["id"], ch)
    for ch in before["uncategorized"]:
        before_ch[ch["id"]] = (None, ch)
    after_ch = {}
    for c in after["categories"]:
        for ch in c["channels"]:
            after_ch[ch["id"]] = (c["id"], ch)
    for ch in after["uncategorized"]:
        after_ch[ch["id"]] = (None, ch)

    archive_id = seen_names[ARCHIVE_CATEGORY]["id"] if ARCHIVE_CATEGORY in seen_names else None
    moved_parent = {str(cid): archive_id for cid, _n in ARCHIVE_CHANNELS}
    archive_ids = {str(cid) for cid, _n in ARCHIVE_CHANNELS}
    archive_ow = overwrite_view(archive_overwrites(before))

    def norm(overwrites: list[dict]) -> list[dict]:
        return sorted(
            [{"id": o["id"], "type": o["type"], "allow": o["allow"], "deny": o["deny"]} for o in overwrites],
            key=lambda o: (o["type"], o["id"]),
        )

    if before_ch.keys() != after_ch.keys():
        failures.append("channel id set changed")
    for cid, (bparent, bch) in before_ch.items():
        if cid not in after_ch:
            continue
        aparent, ach = after_ch[cid]
        if ach["name"] != bch["name"]:
            failures.append(f"channel renamed: {bch['name']} -> {ach['name']}")
        if ach["type"] != bch["type"]:
            failures.append(f"channel type changed: {bch['name']}")
        if cid in moved_parent:
            if aparent != moved_parent[cid]:
                failures.append(f"channel {bch['name']} parent id {aparent} expected {moved_parent[cid]}")
        elif cid == str(SERVER_HUB_ID):
            # Type 20 server-hub channel: Discord keeps it outside categories.
            if aparent is not None:
                failures.append("server-hub parent changed unexpectedly")
        elif aparent != bparent:
            failures.append(f"channel moved unexpectedly: {bch['name']} {bparent} -> {aparent}")
        if cid in archive_ids:
            if norm(ach["overwrites"]) != archive_ow:
                failures.append(f"archived channel overwrites not synced: {bch['name']}")
        elif norm(ach["overwrites"]) != norm(bch["overwrites"]):
            failures.append(f"channel overwrites changed: {bch['name']}")
        if bch.get("topic"):
            if ach.get("topic") != bch["topic"]:
                failures.append(f"existing topic changed: #{bch['name']}")
        elif bch["type"] in (0, 5, 15):
            if not ach.get("topic"):
                failures.append(f"missing topic: #{bch['name']}")
    leftover = [c["name"] for c in after["uncategorized"] if c["id"] != str(SERVER_HUB_ID)]
    if leftover:
        failures.append(f"uncategorized channels left: {leftover}")
    if str(SERVER_HUB_ID) not in {c["id"] for c in after["uncategorized"]}:
        hub_parent = after_cat_by_id[after_ch[str(SERVER_HUB_ID)][0]]["name"]
        if hub_parent != "00 | RECEPTION":
            failures.append(f"server-hub parent {hub_parent} expected 00 | RECEPTION")

    # 3. Roles: only the Briefing rename.
    before_roles = {r["id"]: r for r in before["roles"]}
    after_roles = {r["id"]: r for r in after["roles"]}
    if before_roles.keys() != after_roles.keys():
        failures.append("role id set changed")
    for rid, br in before_roles.items():
        ar = after_roles.get(rid)
        if ar is None:
            continue
        if rid in {str(k) for k in ROLE_RENAMES}:
            if ar["name"] != ROLE_RENAMES[int(rid)]:
                failures.append(f"role {rid} not renamed to Briefing")
            b2 = dict(br)
            a2 = dict(ar)
            b2["name"] = a2["name"]
            if b2 != a2:
                failures.append(f"role settings changed on rename: {rid}")
        elif ar != br:
            failures.append(f"role changed: {br['name']}")

    # 4. Archive permission check from live data.
    archive = seen_names.get(ARCHIVE_CATEGORY)
    archive_perm = []
    if archive is not None:
        ow = {o["id"]: o for o in archive["overwrites"]}
        gid = after["guild"]["id"]
        ev = ow.get(gid)
        ev_ok = ev is not None and bool(ev["deny"] & VIEW_CHANNEL) and not (ev["allow"] & VIEW_CHANNEL)
        archive_perm.append({"who": "@everyone", "can_view": not ev_ok})
        if not ev_ok:
            failures.append("@everyone can view the archive category")
        for r in after["roles"]:
            if r["name"] in STAFF_NAMES:
                staff_ow = ow.get(r["id"])
                can = staff_ow is not None and bool(staff_ow["allow"] & VIEW_CHANNEL) and not (staff_ow["deny"] & VIEW_CHANNEL)
                archive_perm.append({"who": r["name"], "can_view": can})
                if not can:
                    failures.append(f"staff role {r['name']} cannot view archive")
    for ch_id in archive_ids:
        _p, ch = after_ch[ch_id]
        if norm(ch["overwrites"]) != archive_ow:
            failures.append(f"archive channel not synced: {ch['name']}")

    report = {
        "ok": not failures,
        "failures": failures,
        "categories": [
            {
                "position": c["position"],
                "name": c["name"],
                "id": c["id"],
                "channels": [x["name"] for x in c["channels"]],
            }
            for c in sorted(after["categories"], key=lambda c: c["position"])
        ],
        "uncategorized": [c["name"] for c in after["uncategorized"]],
        "server_hub_note": "type 20 channel; Discord keeps it outside categories (parent_id stays null)",
        "archive_permissions": archive_perm,
        "role_renames": [{"id": str(k), "name": v} for k, v in ROLE_RENAMES.items()],
        "archived_channels": [{"id": str(cid), "name": name} for cid, name in ARCHIVE_CHANNELS],
        "topics_filled": len([1 for cid in TOPICS if str(cid) in after_ch]),
        "before_category_names": [c["name"] for c in sorted(before["categories"], key=lambda c: c["position"])],
        "after_category_names": [c["name"] for c in sorted(after["categories"], key=lambda c: c["position"])],
    }
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if failures:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default="/opt/ops-control-bot/.env")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_dump = sub.add_parser("dump")
    p_dump.add_argument("--out")
    p_dump.set_defaults(func=cmd_dump)
    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--before", required=True)
    p_apply.set_defaults(func=cmd_apply)
    p_chooser = sub.add_parser("chooser")
    p_chooser.set_defaults(func=cmd_chooser)
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--before", required=True)
    p_verify.add_argument("--out")
    p_verify.add_argument("--report")
    p_verify.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    load_env(args.env_file)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
