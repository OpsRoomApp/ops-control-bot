"""OPS ROOM round 2 (2026-12-27): archive old tickets, new channels, new roles.

Stdlib only. Reads DISCORD_TOKEN and GUILD_ID from --env-file / environment.

    python tools/round2_tidy.py dump --out before.json
    python tools/round2_tidy.py apply --before before.json
    python tools/round2_tidy.py verify --before before.json --out after.json --report report.json
"""

from __future__ import annotations

import argparse
import json
import sys

import server_tidy as st

API = st.API
CATEGORY = 4

ARCHIVE_CATEGORY = "99 | ARCHIVE"
FLOOR_CATEGORY = "01 | PUBLIC OPS FLOOR"
ARCHIVE_TICKETS_ID = 1522235694620344381  # empty duplicate "tickets" in 06 | CREW AREA
MSFS_CHAT_ID = 1522225608468463627
VATSIM_EVENTS_CHANNEL_ID = 1533396716873842868

NEW_CHANNELS = [
    {
        "name": "xplane-chat",
        "topic": "X-Plane 12 talk: setups, addons and support.",
        "after": MSFS_CHAT_ID,
    },
    {
        "name": "photo-of-the-week",
        "topic": "One screenshot per member each week. Voting opens Monday.",
        "after": None,  # append at the end of the category
    },
]

NEW_ROLES = [
    {"name": "Now Flying", "color": 0x22C55E},
    {"name": "Butter", "color": 0xFACC15},
    {"name": "Photographer of the Week", "color": 0xEC4899},
]

ENV_KEYS = {
    "STREAMER_ROLE_ID": "1522243190709682266",
}


def _ow_in(overwrites: list[dict]) -> list[dict]:
    return [
        {"id": o["id"], "type": o["type"], "allow": str(o["allow"]), "deny": str(o["deny"])}
        for o in overwrites
    ]


def _all_channels(snap: dict) -> dict[str, dict]:
    out = {}
    for cat in snap["categories"]:
        for ch in cat["channels"]:
            out[ch["id"]] = ch
    for ch in snap["uncategorized"]:
        out[ch["id"]] = ch
    return out


def _parent_of(snap: dict, cid: str) -> str | None:
    for cat in snap["categories"]:
        for ch in cat["channels"]:
            if ch["id"] == cid:
                return cat["id"]
    return None


def _last_msg_id(channel_id: int) -> str | None:
    msgs = st.api("GET", f"/channels/{channel_id}/messages?limit=1")
    return str(msgs[0]["id"]) if msgs else None


def full_snapshot() -> dict:
    snap = st.snapshot()
    snap["vatsim_events_last_message"] = _last_msg_id(VATSIM_EVENTS_CHANNEL_ID)
    return snap


def cmd_dump(args: argparse.Namespace) -> None:
    data = full_snapshot()
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2) + "\n")
    print(f"snapshot written to {args.out}")


def cmd_apply(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    gid = before["guild"]["id"]
    cats = {c["name"]: c for c in before["categories"]}
    archive = cats[ARCHIVE_CATEGORY]
    floor = cats[FLOOR_CATEGORY]
    archive_ow = _ow_in(archive["overwrites"])
    before_ch = _all_channels(before)

    # 1. Archive the empty duplicate "tickets" channel (moved to 99 | ARCHIVE).
    archived = st.api(
        "PATCH",
        f"/channels/{ARCHIVE_TICKETS_ID}",
        {
            "parent_id": archive["id"],
            "position": max(len(archive["channels"]), 0),
            "permission_overwrites": archive_ow,
            "lock_permissions": True,
        },
    )
    print(f"archived channel tickets id={archived['id']} into {ARCHIVE_CATEGORY}")

    # 2. New channels in 01 | PUBLIC OPS FLOOR with msfs-chat permissions.
    msfs = before_ch[str(MSFS_CHAT_ID)]
    public_ow = _ow_in(msfs["overwrites"])
    new_ids: dict[str, str] = {}
    for spec in NEW_CHANNELS:
        created = st.api(
            "POST",
            f"/guilds/{gid}/channels",
            {
                "name": spec["name"],
                "type": 0,
                "parent_id": floor["id"],
                "topic": spec["topic"],
                "permission_overwrites": public_ow,
            },
        )
        new_ids[spec["name"]] = str(created["id"])
        print(f"created channel #{spec['name']} id={created['id']}")

    # 3. Order the 01 category channels: msfs-chat, xplane-chat, ..., videos, photo-of-the-week.
    floor_kids = sorted(floor["channels"], key=lambda c: c.get("position", 0))
    order_ids = [c["id"] for c in floor_kids]
    xp = new_ids["xplane-chat"]
    photo = new_ids["photo-of-the-week"]
    out_order: list[str] = []
    for cid in order_ids:
        out_order.append(cid)
        if cid == str(MSFS_CHAT_ID):
            out_order.append(xp)
    out_order.append(photo)
    st.api(
        "PATCH",
        f"/guilds/{gid}/channels",
        [{"id": cid, "position": idx} for idx, cid in enumerate(out_order)],
    )
    print("01 | PUBLIC OPS FLOOR order:", ", ".join(out_order))

    # 4. New roles: own colour, hoisted, no permissions.
    existing_names = {r["name"] for r in before["roles"]}
    created_roles = {}
    for spec in NEW_ROLES:
        if spec["name"] in existing_names:
            raise SystemExit(f"role {spec['name']!r} already exists")
        role = st.api(
            "POST",
            f"/guilds/{gid}/roles",
            {
                "name": spec["name"],
                "permissions": "0",
                "color": spec["color"],
                "hoist": True,
                "mentionable": False,
            },
        )
        created_roles[spec["name"]] = str(role["id"])
        print(f"created role {spec['name']!r} id={role['id']}")


def cmd_verify(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    after = full_snapshot()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(after, indent=2) + "\n")

    failures: list[str] = []
    before_cats = {c["id"]: c for c in before["categories"]}
    after_cats = {c["id"]: c for c in after["categories"]}
    cat_by_name = {c["name"]: c for c in after["categories"]}

    # Categories unchanged (order, names, overwrites).
    if [c["name"] for c in sorted(before["categories"], key=lambda c: c["position"])] != [
        c["name"] for c in sorted(after["categories"], key=lambda c: c["position"])
    ]:
        failures.append("category order or names changed")
    for cid, bcat in before_cats.items():
        acat = after_cats.get(cid)
        if acat is None or acat["overwrites"] != bcat["overwrites"] or acat["name"] != bcat["name"]:
            failures.append(f"category changed: {bcat['name']}")

    before_ch = _all_channels(before)
    after_ch = _all_channels(after)
    archive_id = cat_by_name[ARCHIVE_CATEGORY]["id"]
    floor_id = cat_by_name[FLOOR_CATEGORY]["id"]
    archive_ow = after_cats[archive_id]["overwrites"]

    # Existing channels: same id, name, type, parent, overwrites, topic
    # (only the archived duplicate moves and gets archive overwrites).
    for cid, bch in before_ch.items():
        ach = after_ch.get(cid)
        if ach is None:
            failures.append(f"channel missing: {bch['name']} ({cid})")
            continue
        if ach["name"] != bch["name"] or ach["type"] != bch["type"]:
            failures.append(f"channel renamed/retyped: {bch['name']}")
        if cid == str(ARCHIVE_TICKETS_ID):
            if _parent_of(after, cid) != archive_id:
                failures.append("archived tickets channel is not in 99 | ARCHIVE")
            if ach["overwrites"] != archive_ow:
                failures.append("archived tickets overwrites are not the archive overwrites")
        else:
            if _parent_of(after, cid) != _parent_of(before, cid):
                failures.append(f"channel moved: {bch['name']}")
            if ach["overwrites"] != bch["overwrites"]:
                failures.append(f"channel overwrites changed: {bch['name']}")
            if (bch.get("topic") or None) != (ach.get("topic") or None):
                failures.append(f"channel topic changed: {bch['name']}")

    # New channels.
    new_channel_report = []
    msfs_ow = before_ch[str(MSFS_CHAT_ID)]["overwrites"]
    for spec in NEW_CHANNELS:
        found = [c for c in after_ch.values() if c["name"] == spec["name"]]
        if len(found) != 1:
            failures.append(f"new channel #{spec['name']} count={len(found)}")
            continue
        ch = found[0]
        new_channel_report.append({"id": ch["id"], "name": ch["name"], "parent_id": _parent_of(after, ch["id"])})
        if _parent_of(after, ch["id"]) != floor_id:
            failures.append(f"#{spec['name']} is not in {FLOOR_CATEGORY}")
        if ch.get("topic") != spec["topic"]:
            failures.append(f"#{spec['name']} topic mismatch")
        if ch["overwrites"] != msfs_ow:
            failures.append(f"#{spec['name']} permissions differ from #msfs-chat")

    # Order inside 01 | PUBLIC OPS FLOOR.
    after_floor_kids = sorted(
        [c for c in after_ch.values() if _parent_of(after, c["id"]) == floor_id],
        key=lambda c: c.get("position", 0),
    )
    floor_names = [c["name"] for c in after_floor_kids]
    new_channel_report.append({"floor_order": floor_names})
    if floor_names.index("xplane-chat") != floor_names.index("msfs-chat") + 1:
        failures.append("xplane-chat is not right after msfs-chat")
    if floor_names[-1] != "photo-of-the-week":
        failures.append("photo-of-the-week is not last in the floor")

    # vatsim-events untouched.
    last_ev = _last_msg_id(VATSIM_EVENTS_CHANNEL_ID)
    if last_ev != before.get("vatsim_events_last_message"):
        failures.append("vatsim-events content changed")

    # Roles: existing roles unchanged; three new roles with the right settings.
    before_roles = {r["id"]: r for r in before["roles"]}
    after_roles = {r["id"]: r for r in after["roles"]}
    for rid, br in before_roles.items():
        ar = after_roles.get(rid)
        if ar is None:
            failures.append(f"role removed: {br['name']}")
            continue
        for field in ("name", "color", "hoist", "mentionable", "managed", "permissions"):
            if ar[field] != br[field]:
                failures.append(f"role {br['name']} changed {field}")
    order_before = [r["id"] for r in sorted(before["roles"], key=lambda r: r["position"])]
    order_after_existing = [r["id"] for r in sorted(after["roles"], key=lambda r: r["position"]) if r["id"] in before_roles]
    if order_before != order_after_existing:
        failures.append("relative order of existing roles changed")

    new_roles_report = []
    by_name = {r["name"]: r for r in after_roles.values()}
    for spec in NEW_ROLES:
        role = by_name.get(spec["name"])
        if role is None or role["id"] in before_roles:
            failures.append(f"new role missing: {spec['name']}")
            continue
        new_roles_report.append({"id": role["id"], "name": role["name"], "color": role["color"], "position": role["position"]})
        if role["color"] != spec["color"] or not role["hoist"] or role["permissions"] != "0":
            failures.append(f"new role settings wrong: {spec['name']}")
    if len(after_roles) != len(before_roles) + len(NEW_ROLES):
        failures.append("unexpected extra roles")

    roles_final = sorted(after["roles"], key=lambda r: r["position"])
    report = {
        "ok": not failures,
        "failures": failures,
        "archived_channel": {"id": str(ARCHIVE_TICKETS_ID), "name": "tickets", "parent_id": archive_id},
        "new_channels": new_channel_report,
        "new_roles": new_roles_report,
        "role_order_after": [f"{r['position']}:{r['name']}" for r in roles_final],
        "vatsim_events_last_message": {"before": before.get("vatsim_events_last_message"), "after": last_ev},
        "category_names": [c["name"] for c in sorted(after["categories"], key=lambda c: c["position"])],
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
    p = sub.add_parser("dump")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_dump)
    p = sub.add_parser("apply")
    p.add_argument("--before", required=True)
    p.set_defaults(func=cmd_apply)
    p = sub.add_parser("verify")
    p.add_argument("--before", required=True)
    p.add_argument("--out")
    p.add_argument("--report")
    p.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    st.load_env(args.env_file)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
