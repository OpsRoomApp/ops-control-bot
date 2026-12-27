"""OPS ROOM Pro category: dump / apply / verify through the Discord API.

Stdlib only. Reads DISCORD_TOKEN and GUILD_ID from the environment, or from
--env-file (KEY=VALUE lines) when present.

    python tools/pro_category.py dump   --out before.json
    python tools/pro_category.py apply  --before before.json
    python tools/pro_category.py verify --before before.json --out after.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://discord.com/api/v10"

# Channel types (Discord API)
TEXT = 0
VOICE = 2
CATEGORY = 4
ANNOUNCEMENT = 5
FORUM = 15

PRO_ROLE_ID = 1586740511526359091
PRO_CHANNEL_ID = 1586740512872857680
PRO_CATEGORY_NAME = "07 | PRO"
PRO_TOPIC = "Pro announcements, release notes and chat."
SUPPORT_TOPIC = "Quick help for Pro members. Ask here and staff will reply."

# Permissions bitfield (Discord)
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
MANAGE_MESSAGES = 1 << 13
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ_MESSAGE_HISTORY = 1 << 16
MENTION_EVERYONE = 1 << 17
ADD_REACTIONS = 1 << 6
USE_EXTERNAL_EMOJIS = 1 << 18
MANAGE_CHANNELS = 1 << 4
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
SEND_MESSAGES_IN_THREADS = 1 << 38
MANAGE_ROLES = 1 << 28
ADMINISTRATOR = 1 << 3

TYPE_NAMES = {0: "text", 2: "voice", 4: "category", 5: "announcement", 15: "forum"}
ALL_PERMS = (1 << 53) - 1


def load_env(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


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


def api(method: str, path: str, body: dict | None = None) -> object:
    url = API + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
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
        allow = int(ow.get("allow", 0))
        deny = int(ow.get("deny", 0))
        out.append(
            {
                "id": str(ow.get("id")),
                "type": ow.get("type"),
                "allow": allow,
                "deny": deny,
                "allow_bits": allow | 0,
                "deny_bits": deny,
            }
        )
    return sorted(out, key=lambda o: (o["type"], o["id"]))


def snapshot() -> dict:
    gid = guild_id()
    guild = api("GET", f"/guilds/{gid}?with_counts=false")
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

    cats = [c for c in channels if c.get("type") == CATEGORY]
    cats.sort(key=lambda c: c.get("position", 0))
    result = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "guild": {"id": str(guild["id"]), "name": guild.get("name"), "owner_id": str(guild.get("owner_id"))},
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
                "type": cat.get("type"),
                "position": cat.get("position"),
                "overwrites": [ow_label(o) for o in overwrite_view(cat.get("permission_overwrites", []))],
                "channels": [],
            }
        )
    cat_by_id = {c["id"]: c for c in result["categories"]}
    uncategorized = []
    non_cat = [c for c in channels if c.get("type") != CATEGORY]
    non_cat.sort(key=lambda c: c.get("position", 0))
    for ch in non_cat:
        parent = str(ch.get("parent_id")) if ch.get("parent_id") else None
        entry = {
            "id": str(ch["id"]),
            "name": ch.get("name"),
            "type": ch.get("type"),
            "type_name": TYPE_NAMES.get(ch.get("type"), str(ch.get("type"))),
            "position": ch.get("position"),
            "parent_id": parent,
            "topic": ch.get("topic"),
            "nsfw": ch.get("nsfw"),
            "overwrites": [ow_label(o) for o in overwrite_view(ch.get("permission_overwrites", []))],
        }
        if parent and parent in cat_by_id:
            cat_by_id[parent]["channels"].append(entry)
        else:
            uncategorized.append(entry)
    for cat in result["categories"]:
        cat["channels"].sort(key=lambda c: c.get("position", 0))
    result["uncategorized"] = uncategorized
    return result


def cmd_dump(args: argparse.Namespace) -> None:
    data = snapshot()
    text = json.dumps(data, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)


PRO_ALLOW = (
    VIEW_CHANNEL
    | SEND_MESSAGES
    | ADD_REACTIONS
    | ATTACH_FILES
    | READ_MESSAGE_HISTORY
    | CREATE_PUBLIC_THREADS
    | SEND_MESSAGES_IN_THREADS
)
PRO_FORBIDDEN = MANAGE_CHANNELS | MANAGE_MESSAGES | MENTION_EVERYONE | MANAGE_ROLES | ADMINISTRATOR
STAFF_NAMES = (
    "System Admin",
    "Developer",
    "Support Dispatch",
    "Moderator",
    "Beta Coordinator",
    "Operations Director",
)
STAFF_ALLOW = VIEW_CHANNEL | (1 << 20)  # same value staff roles use in 05 and 06
BOT_ALLOW = 274877910016  # same value OPS CONTROL uses in 00 | RECEPTION


class Ctx:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.gid = data["guild"]["id"]
        self.role_by_name = {r["name"]: r for r in data["roles"]}

    def ow(self, role_id: str, allow: int, deny: int) -> dict:
        return {"id": str(role_id), "type": 0, "allow": str(allow), "deny": str(deny)}

    def role_overwrites(self) -> list[dict]:
        rows = [self.ow(self.gid, 0, VIEW_CHANNEL), self.ow(PRO_ROLE_ID, PRO_ALLOW, 0)]
        for name in STAFF_NAMES:
            role = self.role_by_name.get(name)
            if role is None:
                raise SystemExit(f"missing staff role {name!r}")
            rows.append(self.ow(role["id"], STAFF_ALLOW, 0))
        bot_role = self.role_by_name.get("OPS CONTROL")
        if bot_role is not None:
            rows.append(self.ow(bot_role["id"], BOT_ALLOW, 0))
        return rows


def cmd_apply(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    ctx = Ctx(before)
    gid = ctx.gid
    top_pos = max(c["position"] for c in before["categories"])
    if any(c["name"] == PRO_CATEGORY_NAME for c in before["categories"]):
        raise SystemExit(f"category {PRO_CATEGORY_NAME!r} already exists; nothing to do")
    pro = next((c for c in before["uncategorized"] if c["id"] == str(PRO_CHANNEL_ID)), None)
    if pro is None:
        raise SystemExit(f"channel #{str(PRO_CHANNEL_ID)} is not uncategorized; unexpected state")

    overwrites = ctx.role_overwrites()
    category = api(
        "POST",
        f"/guilds/{gid}/channels",
        {
            "name": PRO_CATEGORY_NAME,
            "type": CATEGORY,
            "position": top_pos + 1,
            "permission_overwrites": overwrites,
        },
    )
    cat_id = str(category["id"])
    print(f"created category {PRO_CATEGORY_NAME!r} id={cat_id}")

    # Existing #pro: same id and name, moved into the new category, permissions synced.
    api(
        "PATCH",
        f"/channels/{PRO_CHANNEL_ID}",
        {
            "parent_id": cat_id,
            "position": 0,
            "topic": PRO_TOPIC,
            "permission_overwrites": overwrites,
        },
    )
    print(f"moved #{pro['name']} id={PRO_CHANNEL_ID} into category; topic and permissions set")

    support = api(
        "POST",
        f"/guilds/{gid}/channels",
        {
            "name": "pro-support",
            "type": TEXT,
            "parent_id": cat_id,
            "position": 1,
            "topic": SUPPORT_TOPIC,
            "permission_overwrites": overwrites,
        },
    )
    print(f"created #{support['name']} id={support['id']}")


def _eff_allow(role_ids: list[str], overwrites: dict[str, dict], guild_id: str, role_perms: dict[str, int]) -> int:
    """Simplified Discord permission calculation for one channel."""
    base = role_perms.get(guild_id, 0)
    for rid in role_ids:
        base |= role_perms.get(rid, 0)
    allow = 0
    deny = 0
    for rid in [guild_id] + role_ids:
        ow = overwrites.get(rid)
        if ow:
            allow |= ow["allow"]
            deny |= ow["deny"]
    return (base & ~deny) | (allow & ~deny)


def _effective(data: dict, channel: dict, category: dict, role_names: list[str]) -> int:
    roles = {r["id"]: int(r["permissions"]) for r in data["roles"]}
    by_name = {r["name"]: r["id"] for r in data["roles"]}
    gid = data["guild"]["id"]
    # Member role is added to every normal member; the Pro scenario is Member + Pro.
    role_ids = [by_name[n] for n in role_names if n in by_name]
    perms = roles.get(gid, 0)
    for rid in role_ids:
        perms |= roles.get(rid, 0)
    ow = {}
    for source in (category["overwrites"], channel["overwrites"]):
        for o in source:
            row = ow.setdefault(o["id"], [0, 0])
            row[0] |= o["allow"]
            row[1] |= o["deny"]
    if perms & ADMINISTRATOR:
        return ALL_PERMS
    # Discord order: @everyone overwrite, then all role overwrites
    # (role allow beats role deny), then the member overwrite if any.
    if gid in ow:
        perms = (perms & ~ow[gid][1]) | ow[gid][0]
    role_allow = role_deny = 0
    for rid in role_ids:
        if rid in ow:
            role_allow |= ow[rid][0]
            role_deny |= ow[rid][1]
    perms = (perms & ~role_deny) | role_allow
    return perms & ALL_PERMS


def _pull(data: dict, category_name: str, channel_name: str) -> tuple[dict, dict]:
    cat = next(c for c in data["categories"] if c["name"] == category_name)
    ch = next(c for c in cat["channels"] if c["name"] == channel_name)
    return cat, ch


def cmd_verify(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    after = snapshot()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(after, indent=2) + "\n")

    failures: list[str] = []
    cat = next((c for c in after["categories"] if c["name"] == PRO_CATEGORY_NAME), None)
    if cat is None:
        raise SystemExit(f"category {PRO_CATEGORY_NAME!r} missing after apply")

    # 1. Every pre-existing category and channel outside the Pro work is unchanged.
    after_cats = {c["id"]: c for c in after["categories"]}
    for bcat in before["categories"]:
        acat = after_cats.get(bcat["id"])
        if acat is None:
            failures.append(f"category missing: {bcat['name']}")
            continue
        for key in ("name", "position", "type", "overwrites"):
            if acat[key] != bcat[key]:
                failures.append(f"category changed: {bcat['name']} {key}")
        ach = {c["id"]: c for c in acat["channels"]}
        for bch in bcat["channels"]:
            a = ach.get(bch["id"])
            if a is None:
                failures.append(f"channel missing: #{bch['name']}")
                continue
            for key in ("name", "position", "parent_id", "type", "topic", "overwrites"):
                if a[key] != bch[key]:
                    failures.append(f"channel changed: #{bch['name']} {key}")
        extra = [c["name"] for c in acat["channels"] if c["id"] not in {x["id"] for x in bcat["channels"]}]
        if extra:
            failures.append(f"category {bcat['name']} gained channels: {extra}")
    for bch in before["uncategorized"]:
        if bch["id"] == str(PRO_CHANNEL_ID):
            continue
        ach = {c["id"]: c for c in after["uncategorized"]}
        a = ach.get(bch["id"])
        if a is None:
            failures.append(f"uncategorized channel missing: #{bch['name']}")
        elif any(a[k] != bch[k] for k in ("name", "position", "type", "topic", "overwrites", "parent_id")):
            failures.append(f"uncategorized channel changed: #{bch['name']}")
    if before["roles"] != after["roles"]:
        roles_changed = [
            (b, a) for b, a in zip(before["roles"], after["roles"]) if b != a
        ]
        if len(before["roles"]) != len(after["roles"]) or roles_changed:
            failures.append(f"roles changed: {[r[0]['name'] for r in roles_changed]}")

    # 2. Pro category shape.
    if cat["position"] != max(c["position"] for c in after["categories"]):
        failures.append("Pro category is not last")
    names = [c["name"] for c in cat["channels"]]
    if names != ["pro", "pro-support"]:
        failures.append(f"Pro channel order/names: {names}")
    for ch in cat["channels"]:
        if ch["id"] == str(PRO_CHANNEL_ID):
            if ch["name"] != "pro":
                failures.append("#pro was renamed")
        if set(o["id"] for o in ch["overwrites"]) != set(o["id"] for o in cat["overwrites"]):
            failures.append(f"#{ch['name']} overwrites not synced with category")
        if not ch.get("topic"):
            failures.append(f"#{ch['name']} has no topic")

    # 3. Permission checks computed from the live API data.
    checks = {
        "@everyone only": (["@everyone"], False, False),
        "Member + Pro": (["Member", "Pro"], True, True),
        "Member (no Pro)": (["Member"], False, False),
        "Moderator": (["Moderator"], True, True),
        "System Admin": (["System Admin"], True, True),
        "Developer": (["Developer"], True, True),
        "Support Dispatch": (["Support Dispatch"], True, True),
        "Beta Coordinator": (["Beta Coordinator"], True, True),
        "Operations Director": (["Operations Director"], True, True),
        "OPS CONTROL (bot)": (["OPS CONTROL"], True, True),
    }
    matrix = []
    for ch in cat["channels"]:
        for label, (role_names, can_view, can_send) in checks.items():
            eff = _effective(after, ch, cat, role_names)
            view = bool(eff & VIEW_CHANNEL)
            send = bool(eff & SEND_MESSAGES)
            # @everyone role always applies, even in the "@everyone only" row.
            row = {
                "channel": ch["name"],
                "who": label,
                "can_view": view,
                "can_send": send,
                "can_attach": bool(eff & ATTACH_FILES),
                "can_react": bool(eff & ADD_REACTIONS),
                "can_read_history": bool(eff & READ_MESSAGE_HISTORY),
                "can_create_threads": bool(eff & CREATE_PUBLIC_THREADS),
                "can_manage_messages": bool(eff & MANAGE_MESSAGES),
                "can_manage_channels": bool(eff & MANAGE_CHANNELS),
                "can_mention_everyone": bool(eff & MENTION_EVERYONE),
                "can_admin": bool(eff & ADMINISTRATOR),
                "expected_view": can_view,
                "expected_send": can_send,
            }
            if view != can_view:
                failures.append(f"{label} on #{ch['name']}: view={view} expected {can_view}")
            if can_view and send != can_send:
                failures.append(f"{label} on #{ch['name']}: send={send} expected {can_send}")
            if not can_view and view:
                failures.append(f"{label} on #{ch['name']}: should not see the channel")
            if label == "Member + Pro":
                for bit_name in ("can_attach", "can_react", "can_read_history", "can_create_threads"):
                    if not row[bit_name]:
                        failures.append(f"Pro on #{ch['name']} lacks {bit_name}")
                for bit_name in ("can_manage_messages", "can_manage_channels", "can_mention_everyone", "can_admin"):
                    if row[bit_name]:
                        failures.append(f"Pro on #{ch['name']} has forbidden {bit_name}")
            matrix.append(row)

    # 4. Pro role itself untouched and no rights.
    pro_role = next(r for r in after["roles"] if r["id"] == str(PRO_ROLE_ID))
    before_pro = next(r for r in before["roles"] if r["id"] == str(PRO_ROLE_ID))
    if pro_role != before_pro:
        failures.append("Pro role properties changed")
    if int(pro_role["permissions"]) != 0:
        failures.append(f"Pro role has role-level permissions: {pro_role['permissions']}")

    report = {
        "ok": not failures,
        "failures": failures,
        "new_category": {"name": cat["name"], "id": cat["id"], "position": cat["position"]},
        "pro_channels": [
            {"name": c["name"], "id": c["id"], "topic": c["topic"], "type": c["type_name"]}
            for c in cat["channels"]
        ],
        "permission_matrix": matrix,
        "after_categories": [
            {"name": c["name"], "id": c["id"], "position": c["position"], "channels": [x["name"] for x in c["channels"]]}
            for c in after["categories"]
        ],
        "uncategorized": [c["name"] for c in after["uncategorized"]],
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
