"""Round 3 server tidy (2026-12-27): snapshot / apply / verify.

Stdlib only. Reads DISCORD_TOKEN and GUILD_ID from the environment, or from
--env-file (KEY=VALUE lines) when present. Run from the ops-control-bot/tools
folder (imports server_tidy next to it).

    python tools/round3_tidy.py dump --out before.json
    python tools/round3_tidy.py apply --before before.json
    python tools/round3_tidy.py verify --before before.json --out after.json --report report.json

Scope (OPS ROOM server only):
  1. #bugs forum (already a forum): tags Open, Confirmed, Fixed, Duplicate
     plus the short report template in the forum topic.
  2. #beta-feedback: the Discord API cannot convert a text channel to a forum
     (PATCH type accepts only 0 or 5). The old text channel and all its posts
     stay untouched; a new forum #beta-feedback-forum opens in the same
     category (04 | PUBLIC BETA) with tags MSFS 2020, MSFS 2024, X-Plane 12.
  3. Feedback forum tags become Under Review, Planned, Shipped, Rejected
     (existing tag ids kept; Not Planned -> Rejected, Implemented -> Shipped).
  4. New text channel #planned-features in 03 | SUPPORT DESK: the bot keeps
     the short Planned list there.
  5. #choose-roles: Streamer button removed (11 buttons remain; presence owns
     the Streamer role).
  6. Installation guide post (thread 1535274956907089981 in #installation-help):
     updated to the current app and pinned.
"""

from __future__ import annotations

import argparse
import json
import sys

import server_tidy as st

API = st.API
GID = None

BUGS_FORUM = "1522234428515156028"
BETA_FEEDBACK = "1522235025712742471"
BETA_CATEGORY = "1522223597282922657"
FEEDBACK_FORUM = "1522234516922433661"
SUPPORT_CATEGORY = "1522222893902336193"
CHOOSE_ROLES_CHANNEL = "1532758789223219282"
CHOOSE_ROLES_MESSAGE = "1537244010836394055"
INSTALL_HELP_FORUM = "1522234381157007450"
GUIDE_THREAD = "1535274956907089981"
NEW_GUIDE_TITLE = "Installation (Updated 27 December 2026)"
VATSIM_EVENTS = "1533396716873842868"
GENERAL_CHANNEL = "1522225570711077034"

BUGS_TOPIC = (
    "Report bugs in OPS ROOM. Template: Sim (MSFS 2020 / MSFS 2024 / X-Plane 12) - "
    "OPS ROOM version - What happened - What you expected."
)
BUG_TAGS = ["Open", "Confirmed", "Fixed", "Duplicate"]
CONFIRMED_TAG_ID = "1522235889420599377"  # existing Confirmed tag, kept

FEEDBACK_TAGS = [
    {"id": "1522236189371928667", "name": "Under Review"},
    {"id": "1522236206514044928", "name": "Planned"},
    {"id": "1522236265196421240", "name": "Shipped"},   # was Implemented
    {"id": "1522236234691379221", "name": "Rejected"},  # was Not Planned
]

NEW_BETA_FORUM = {
    "name": "beta-feedback-forum",
    "type": 15,
    "parent_id": BETA_CATEGORY,
    "topic": "Beta feedback by simulator. New post for each report; tag your simulator. Older posts stay in #beta-feedback.",
    "tags": ["MSFS 2020", "MSFS 2024", "X-Plane 12"],
}
NEW_PLANNED_CHANNEL = {
    "name": "planned-features",
    "type": 0,
    "parent_id": SUPPORT_CATEGORY,
    "topic": "Feature requests that reached 10 votes. The bot keeps this list updated.",
}

OLD_GUIDE = (
    "**1.** Download the OPS ROOM Windows installer from the public release page.\n\n"
    "**2.** Launch the application (OPS ROOM.exe); the desktop host opens in your default browser.\n\n"
    "**3.** On first run, set your SimBrief Pilot ID and your VATSIM callsign in Settings.\n\n"
    "**4.** For the best experience if needed also enter you Hoppie Code and your Announcements folder path."
)
NEW_GUIDE = (
    "**1.** Download the OPS ROOM Windows installer from the downloads page: https://opsroom.live/downloads "
    "(a portable ZIP is there too if you cannot run an installer).\n\n"
    "**2.** Run the installer and open OPS ROOM. On first run, choose how OPS ROOM starts: **App window** "
    "(Recommended), **Browser**, or **Notification area (tray)**, then press **SAVE AND CONTINUE** and "
    "**OPEN OPS ROOM**. **Start OPS ROOM with the simulator** is optional and MSFS 2024 only; it starts "
    "OPS ROOM in the tray and adds one entry to EXE.xml. You can change both later in Settings › Startup & windows.\n\n"
    "**3.** In **Settings**, set your SimBrief Pilot ID or username and your VATSIM CID, and add your Hoppie "
    "logon code for CPDLC. For ChartFox charts, open Briefing › Charts and press CONNECT.\n\n"
    "**4.** For the best experience also set your Announcements folder path, and check your simulator in "
    "Settings › Simulator (MSFS 2020, MSFS 2024, or X-Plane 12 12.1.1 or later). For X-Plane 12, load a "
    "flight and allow local traffic in the X-Plane Network settings. No FSUIPC is needed for X-Plane 12.\n\n"
    "**5.** OPS ROOM is free. **Pro** is optional: a one-time €24.99 licence for up to 6 PCs. In OPS ROOM "
    "open **Licence & Pro**, paste your key and press **ACTIVATE**. To move Pro to a new PC, press "
    "**DEACTIVATE THIS PC** on the old PC first, then activate the key on the new one.\n\n"
    "**6.** Airline announcement packs download by themselves when your SimBrief airline matches, and update "
    "without a new installer. Default announcements are free; Pro packs need an active Pro licence. Start "
    "the simulator and load a flight; OPS ROOM connects on its own.\n\n"
    "**7.** Updates: OPS ROOM checks opsroom.live for new versions on startup and shows a notification; "
    "use the in-app updater or download the newest installer from https://opsroom.live/downloads.\n\n"
    "**Guide by trashimgame.** Updated 27 December 2026."
)


def _ow_payload(overwrites: list[dict]) -> list[dict]:
    return [
        {
            "id": str(o["id"]),
            "type": o.get("type", 0),
            "allow": str(o.get("allow", 0)),
            "deny": str(o.get("deny", 0)),
        }
        for o in overwrites or []
    ]


def _all_channels(snap: dict) -> dict[str, dict]:
    out = {}
    for cat in snap["categories"]:
        for ch in cat["channels"]:
            out[ch["id"]] = ch
    for ch in snap["uncategorized"]:
        out[ch["id"]] = ch
    return out


def _last_msg_id(channel_id: str) -> str | None:
    msgs = st.api("GET", f"/channels/{channel_id}/messages?limit=1")
    return str(msgs[0]["id"]) if msgs else None


def _chooser_payload() -> dict:
    buttons = st.CHOOSE_ROLES_BUTTONS
    rows = []
    for start in range(0, len(buttons), 4):
        chunk = buttons[start:start + 4]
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
    return {
        "embeds": [
            {
                "title": "OPS ROOM - Select Your Roles",
                "description": (
                    "Click a button to add a role. Click it again to remove it.\n\n"
                    "**Simulators:** MSFS 2020 | MSFS 2024\n"
                    "**Role labels:** VATSIM Pilot, OBS Tools, Camera and Charts, "
                    "Performance, Ground Control, VATSIM FIDS, Briefing, Dispatch, Live Map"
                ),
                "color": 0x6366F1,
                "footer": {"text": "OPS ROOM Role Panel"},
            }
        ],
        "components": rows,
    }


def extra_snapshot() -> dict:
    bugs = st.api("GET", f"/channels/{BUGS_FORUM}")
    feedback = st.api("GET", f"/channels/{FEEDBACK_FORUM}")
    beta_old = st.api("GET", f"/channels/{BETA_FEEDBACK}")
    beta_msgs = st.api("GET", f"/channels/{BETA_FEEDBACK}/messages?limit=100")
    guide_thread = st.api("GET", f"/channels/{GUIDE_THREAD}")
    guide_msg = st.api("GET", f"/channels/{GUIDE_THREAD}/messages/{GUIDE_THREAD}")
    chooser_msg = st.api("GET", f"/channels/{CHOOSE_ROLES_CHANNEL}/messages/{CHOOSE_ROLES_MESSAGE}")
    labels = []
    custom_ids = []
    for row in chooser_msg.get("components", []):
        for comp in row.get("components", []):
            if comp.get("type") == 2:
                labels.append(comp.get("label"))
                custom_ids.append(comp.get("custom_id"))
    return {
        "vatsim_events_last_message": _last_msg_id(VATSIM_EVENTS),
        "general_last_message": _last_msg_id(GENERAL_CHANNEL),
        "bugs_forum": {
            "id": bugs["id"],
            "type": bugs["type"],
            "topic": bugs.get("topic"),
            "tags": [(t["id"], t["name"]) for t in bugs.get("available_tags", [])],
        },
        "feedback_forum": {
            "id": feedback["id"],
            "type": feedback["type"],
            "topic": feedback.get("topic"),
            "tags": [(t["id"], t["name"]) for t in feedback.get("available_tags", [])],
        },
        "beta_old": {
            "id": beta_old["id"],
            "type": beta_old["type"],
            "parent_id": beta_old.get("parent_id"),
            "topic": beta_old.get("topic"),
            "last_message_id": str(beta_msgs[0]["id"]) if beta_msgs else None,
            "message_count_seen": len(beta_msgs),
            "oldest_seen_id": str(beta_msgs[-1]["id"]) if beta_msgs else None,
        },
        "guide": {
            "thread_id": GUIDE_THREAD,
            "archived": bool(guide_thread.get("thread_metadata", {}).get("archived")),
            "message_id": guide_msg["id"],
            "pinned": bool(guide_msg.get("pinned")),
            "content": guide_msg.get("content") or "",
        },
        "chooser": {
            "message_id": chooser_msg["id"],
            "labels": labels,
            "custom_ids": custom_ids,
            "content": chooser_msg.get("content") or "",
        },
        "install_help_active": sorted(
            t["id"] for t in st.api("GET", f"/guilds/{st.guild_id()}/threads/active").get("threads", [])
            if t.get("parent_id") == INSTALL_HELP_FORUM
        ),
    }


def full_snapshot() -> dict:
    snap = st.snapshot()
    snap["extra"] = extra_snapshot()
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
    before_ch = _all_channels(before)
    summary: dict = {}

    # 1. #bugs forum: tags Open, Confirmed, Fixed, Duplicate + topic template.
    tags_payload = [{"name": "Open"}, {"id": CONFIRMED_TAG_ID, "name": "Confirmed"}, {"name": "Fixed"}, {"name": "Duplicate"}]
    bugs = st.api("PATCH", f"/channels/{BUGS_FORUM}", {"available_tags": tags_payload, "topic": BUGS_TOPIC})
    summary["bugs"] = {
        "type": bugs["type"],
        "topic": bugs.get("topic"),
        "tags": [(t["id"], t["name"]) for t in bugs.get("available_tags", [])],
    }
    print("#bugs tags:", summary["bugs"]["tags"])

    # 2. Beta feedback: new forum in 04 | PUBLIC BETA (text -> forum is API-blocked).
    existing_names = {c["name"] for c in before_ch.values()}
    if NEW_BETA_FORUM["name"] in existing_names:
        raise SystemExit(f"channel {NEW_BETA_FORUM['name']!r} already exists")
    beta_ow = _ow_payload(before_ch[BETA_FEEDBACK]["overwrites"])
    beta_forum = st.api(
        "POST",
        f"/guilds/{gid}/channels",
        {
            "name": NEW_BETA_FORUM["name"],
            "type": 15,
            "parent_id": NEW_BETA_FORUM["parent_id"],
            "topic": NEW_BETA_FORUM["topic"],
            "available_tags": [{"name": n} for n in NEW_BETA_FORUM["tags"]],
            "permission_overwrites": beta_ow,
        },
    )
    summary["beta_forum"] = {
        "id": str(beta_forum["id"]),
        "type": beta_forum["type"],
        "parent_id": str(beta_forum.get("parent_id")),
        "tags": [(t["id"], t["name"]) for t in beta_forum.get("available_tags", [])],
    }
    print(f"created forum #{NEW_BETA_FORUM['name']} id={beta_forum['id']} tags={summary['beta_forum']['tags']}")

    # 3. Feedback forum tags: Under Review, Planned, Shipped, Rejected.
    fb = st.api("PATCH", f"/channels/{FEEDBACK_FORUM}", {"available_tags": FEEDBACK_TAGS})
    summary["feedback"] = {
        "tags": [(t["id"], t["name"]) for t in fb.get("available_tags", [])],
    }
    print("#feedback-and-feature-requests tags:", summary["feedback"]["tags"])

    # 4. #planned-features text channel in 03 | SUPPORT DESK.
    if NEW_PLANNED_CHANNEL["name"] in existing_names:
        raise SystemExit(f"channel {NEW_PLANNED_CHANNEL['name']!r} already exists")
    planned_ow = _ow_payload(before_ch[FEEDBACK_FORUM]["overwrites"])
    planned = st.api(
        "POST",
        f"/guilds/{gid}/channels",
        {
            "name": NEW_PLANNED_CHANNEL["name"],
            "type": 0,
            "parent_id": NEW_PLANNED_CHANNEL["parent_id"],
            "topic": NEW_PLANNED_CHANNEL["topic"],
            "permission_overwrites": planned_ow,
        },
    )
    summary["planned_channel"] = {
        "id": str(planned["id"]),
        "type": planned["type"],
        "parent_id": str(planned.get("parent_id")),
        "position": planned.get("position"),
    }
    print(f"created channel #{NEW_PLANNED_CHANNEL['name']} id={planned['id']} parent={planned.get('parent_id')}")

    # 5. #choose-roles: 11 buttons, no Streamer.
    chooser = st.api("PATCH", f"/channels/{CHOOSE_ROLES_CHANNEL}/messages/{CHOOSE_ROLES_MESSAGE}", _chooser_payload())
    labels = [
        comp.get("label")
        for row in chooser.get("components", [])
        for comp in row.get("components", [])
        if comp.get("type") == 2
    ]
    summary["chooser"] = {"labels": labels, "button_count": len(labels)}
    print("#choose-roles buttons:", labels)

    # 6. Installation guide: the admin's post cannot be edited by the bot
    # (Discord 403 "Cannot edit a message authored by another user"). Keep the
    # admin post archived and untouched; post the updated guide as a new guide
    # post in the same forum (same structure, tone and credit) and pin it.
    guide_summary = apply_guide()
    summary["guide"] = guide_summary
    print(f"installation guide new post: {guide_summary}")

    summary["new_channels"] = {
        "beta_feedback_forum": summary["beta_forum"]["id"],
        "planned_features": summary["planned_channel"]["id"],
    }
    print("SUMMARY " + json.dumps(summary))


def _find_new_guide() -> dict | None:
    threads = st.api("GET", f"/guilds/{st.guild_id()}/threads/active").get("threads", [])
    for t in threads:
        if t.get("parent_id") == INSTALL_HELP_FORUM and t.get("name") == NEW_GUIDE_TITLE:
            return t
    archived = st.api("GET", f"/channels/{INSTALL_HELP_FORUM}/threads/archived/public?limit=50")
    for t in archived.get("threads", []):
        if t.get("name") == NEW_GUIDE_TITLE:
            return t
    return None


def apply_guide() -> dict:
    # Put the admin's original guide thread back into the archive (untouched).
    old_thread = st.api("GET", f"/channels/{GUIDE_THREAD}")
    if not old_thread.get("thread_metadata", {}).get("archived"):
        st.api("PATCH", f"/channels/{GUIDE_THREAD}", {"archived": True})

    existing = _find_new_guide()
    if existing is None:
        created = st.api(
            "POST",
            f"/channels/{INSTALL_HELP_FORUM}/threads",
            {
                "name": NEW_GUIDE_TITLE,
                "auto_archive_duration": 10080,
                "message": {"content": NEW_GUIDE},
            },
        )
        thread_id = str(created["id"])
    else:
        thread_id = str(existing["id"])
    # Pin the updated guide post (bot-authored starter message). Discord pins
    # through the pins endpoint, not through message edit.
    st.api("PATCH", f"/channels/{thread_id}/messages/{thread_id}", {"content": NEW_GUIDE})
    try:
        st.api("PUT", f"/channels/{thread_id}/pins/{thread_id}")
    except SystemExit as exc:
        print(f"pin endpoint warning: {exc}")
    msg = st.api("GET", f"/channels/{thread_id}/messages/{thread_id}")
    return {
        "thread_id": thread_id,
        "message_id": str(msg["id"]),
        "name": NEW_GUIDE_TITLE,
        "pinned": bool(msg.get("pinned")),
        "length": len(msg.get("content") or ""),
    }


def cmd_verify(args: argparse.Namespace) -> None:
    with open(args.before, "r", encoding="utf-8") as fh:
        before = json.load(fh)
    after = full_snapshot()
    failures: list[str] = []
    report: dict = {}

    before_ch = _all_channels(before)
    after_ch = _all_channels(after)
    before_roles = {r["id"]: r for r in before["roles"]}
    after_roles = {r["id"]: r for r in after["roles"]}

    # Existing channels unchanged except #bugs topic (allowed) and no removals.
    for cid, ch in before_ch.items():
        if cid not in after_ch:
            failures.append(f"channel removed: {ch['name']} ({cid})")
            continue
        new = after_ch[cid]
        for field in ("name", "type", "parent_id", "overwrites", "position"):
            if new.get(field) != ch.get(field):
                failures.append(f"channel {ch['name']} changed {field}: {ch.get(field)!r} -> {new.get(field)!r}")
        if new.get("topic") != ch.get("topic") and cid != BUGS_FORUM:
            failures.append(f"channel {ch['name']} topic changed")
    new_channels = {cid: ch for cid, ch in after_ch.items() if cid not in before_ch}
    expected_new = {NEW_BETA_FORUM["name"]: NEW_BETA_FORUM, NEW_PLANNED_CHANNEL["name"]: NEW_PLANNED_CHANNEL}
    if set(ch["name"] for ch in new_channels.values()) != set(expected_new):
        failures.append(f"unexpected new channels: {[c['name'] for c in new_channels.values()]}")

    # Categories unchanged (order, names, overwrites).
    if [(c["id"], c["name"], c["position"], c["overwrites"]) for c in before["categories"]] != [
        (c["id"], c["name"], c["position"], c["overwrites"]) for c in after["categories"]
    ]:
        failures.append("category order/names/overwrites changed")

    # Roles unchanged (all fields and relative order).
    for rid, br in before_roles.items():
        ar = after_roles.get(rid)
        if ar is None:
            failures.append(f"role removed: {br['name']}")
            continue
        for field in ("name", "color", "hoist", "mentionable", "managed", "permissions"):
            if ar.get(field) != br.get(field):
                failures.append(f"role {br['name']} changed {field}")
    before_role_order = [r["id"] for r in sorted(before["roles"], key=lambda r: r["position"])]
    after_role_order = [r["id"] for r in sorted(after["roles"], key=lambda r: r["position"]) if r["id"] in before_roles]
    if before_role_order != after_role_order:
        failures.append("relative role order changed")
    if len(after_roles) != len(before_roles):
        failures.append("unexpected role count change")

    ex_b = before["extra"]
    ex_a = after["extra"]

    # Untouched content: vatsim-events, general, old beta feedback posts.
    if ex_a["vatsim_events_last_message"] != ex_b["vatsim_events_last_message"]:
        failures.append("vatsim-events content changed")
    if ex_a["general_last_message"] != ex_b["general_last_message"]:
        failures.append("general content changed")
    if (
        ex_a["beta_old"]["last_message_id"] != ex_b["beta_old"]["last_message_id"]
        or ex_a["beta_old"]["message_count_seen"] != ex_b["beta_old"]["message_count_seen"]
        or ex_a["beta_old"]["oldest_seen_id"] != ex_b["beta_old"]["oldest_seen_id"]
    ):
        failures.append("old beta-feedback posts changed")
    for field in ("type", "parent_id", "topic"):
        if ex_a["beta_old"].get(field) != ex_b["beta_old"].get(field):
            failures.append(f"old beta-feedback channel changed {field}")

    # #bugs forum tags + template.
    bugs = ex_a["bugs_forum"]
    if bugs["type"] != 15:
        failures.append("#bugs is not a forum")
    if [name for _, name in bugs["tags"]] != BUG_TAGS:
        failures.append(f"#bugs tags wrong: {bugs['tags']}")
    if bugs["topic"] != BUGS_TOPIC:
        failures.append("#bugs topic/template wrong")

    # Feedback forum tags.
    if ex_b["feedback_forum"]["type"] != 15:
        failures.append("feedback channel is not a forum")
    if [name for _, name in ex_a["feedback_forum"]["tags"]] != ["Under Review", "Planned", "Shipped", "Rejected"]:
        failures.append(f"feedback tags wrong: {ex_a['feedback_forum']['tags']}")

    # New beta forum + planned channel.
    beta_new = next((c for c in new_channels.values() if c["name"] == NEW_BETA_FORUM["name"]), None)
    planned_new = next((c for c in new_channels.values() if c["name"] == NEW_PLANNED_CHANNEL["name"]), None)
    beta_after = st.api("GET", f"/channels/{beta_new['id']}") if beta_new else None
    if beta_new is None:
        failures.append("new beta forum missing")
    else:
        if beta_new["type"] != 15 or beta_new["parent_id"] != BETA_CATEGORY:
            failures.append("new beta forum is not a forum in 04 | PUBLIC BETA")
        if beta_new["overwrites"] != before_ch[BETA_FEEDBACK]["overwrites"]:
            failures.append("new beta forum permissions differ from old beta-feedback")
        tags = [t["name"] for t in (beta_after or {}).get("available_tags", [])]
        if tags != NEW_BETA_FORUM["tags"]:
            failures.append(f"beta forum tags wrong: {tags}")
        if (beta_after or {}).get("topic") != NEW_BETA_FORUM["topic"]:
            failures.append("beta forum topic wrong")
    if planned_new is None:
        failures.append("planned-features channel missing")
    else:
        if planned_new["type"] != 0 or planned_new["parent_id"] != SUPPORT_CATEGORY:
            failures.append("planned-features is not a text channel in 03 | SUPPORT DESK")
        if planned_new["overwrites"] != before_ch[FEEDBACK_FORUM]["overwrites"]:
            failures.append("planned-features permissions differ from feedback forum")

    # #choose-roles: 11 buttons, Streamer removed, role ids unchanged otherwise.
    labels = ex_a["chooser"]["labels"]
    expected_labels = [label for _, label in st.CHOOSE_ROLES_BUTTONS]
    if labels != expected_labels:
        failures.append(f"chooser buttons wrong: {labels}")
    if "Streamer" in labels or any("1522243190709682266" in cid for cid in ex_a["chooser"]["custom_ids"]):
        failures.append("Streamer button still in #choose-roles")
    if len(labels) != 11:
        failures.append(f"chooser has {len(labels)} buttons, expected 11")

    # Installation guide: admin's original post archived and untouched; the
    # bot-authored updated guide post exists in #installation-help and is pinned.
    old_guide = ex_a["guide"]
    if old_guide["content"] != ex_b["guide"]["content"] or old_guide["content"] != OLD_GUIDE:
        failures.append("admin's original installation guide post was changed")
    if not old_guide["archived"]:
        failures.append("admin's original installation guide thread is not archived")
    new_guide_thread = _find_new_guide()
    new_guide_msg = None
    if new_guide_thread is None:
        failures.append("updated installation guide post missing")
    else:
        new_guide_msg = st.api("GET", f"/channels/{new_guide_thread['id']}/messages/{new_guide_thread['id']}")
        if (new_guide_msg.get("content") or "") != NEW_GUIDE:
            failures.append("updated installation guide content wrong")
        if not new_guide_msg.get("pinned"):
            failures.append("updated installation guide is not pinned")
        if bool(new_guide_thread.get("thread_metadata", {}).get("archived")):
            failures.append("updated installation guide thread is archived")
        if str(new_guide_msg.get("author", {}).get("id")) != str((st.api("GET", "/users/@me") or {}).get("id")):
            failures.append("updated installation guide is not authored by the bot")

    report = {
        "ok": not failures,
        "failures": failures,
        "bugs_forum": {"tags": bugs["tags"], "topic": bugs["topic"], "template": BUGS_TOPIC},
        "beta_old_channel": ex_a["beta_old"],
        "beta_new_forum": {
            "id": beta_new["id"] if beta_new else None,
            "name": NEW_BETA_FORUM["name"],
            "type": beta_new["type"] if beta_new else None,
            "parent_id": BETA_CATEGORY,
            "tags": [(t["id"], t["name"]) for t in (beta_after or {}).get("available_tags", [])],
        },
        "feedback_tags": ex_a["feedback_forum"]["tags"],
        "planned_channel": {
            "id": planned_new["id"] if planned_new else None,
            "name": NEW_PLANNED_CHANNEL["name"],
            "parent_id": SUPPORT_CATEGORY,
        },
        "chooser": ex_a["chooser"],
        "guide": {
            "admin_original": {
                "thread_id": GUIDE_THREAD,
                "message_id": old_guide["message_id"],
                "archived": old_guide["archived"],
                "pinned": old_guide["pinned"],
                "content": old_guide["content"],
                "edit_blocked": "Discord API 403 Cannot edit a message authored by another user",
            },
            "new_updated_post": {
                "thread_id": str(new_guide_thread["id"]) if new_guide_thread else None,
                "message_id": str(new_guide_msg["id"]) if new_guide_msg else None,
                "name": NEW_GUIDE_TITLE,
                "archived": bool(new_guide_thread.get("thread_metadata", {}).get("archived")) if new_guide_thread else None,
                "pinned": bool(new_guide_msg.get("pinned")) if new_guide_msg else None,
                "content": (new_guide_msg.get("content") or "") if new_guide_msg else None,
            },
            "old_content": ex_b["guide"]["content"],
            "new_content": NEW_GUIDE,
        },
        "untouched": {
            "vatsim_events_last_message": {"before": ex_b["vatsim_events_last_message"], "after": ex_a["vatsim_events_last_message"]},
            "general_last_message": {"before": ex_b["general_last_message"], "after": ex_a["general_last_message"]},
            "beta_feedback_last_message": {"before": ex_b["beta_old"]["last_message_id"], "after": ex_a["beta_old"]["last_message_id"]},
        },
        "channel_count": {"before": len(before_ch), "after": len(after_ch), "new": [c["name"] for c in new_channels.values()]},
        "role_count": {"before": len(before_roles), "after": len(after_roles)},
        "category_names": [c["name"] for c in sorted(after["categories"], key=lambda c: c["position"])],
    }
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(after, indent=2) + "\n")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "guide"} | {"guide_summary": {"admin_original": {k: report["guide"]["admin_original"][k] for k in ("thread_id", "archived", "pinned")}, "new_updated_post": {k: report["guide"]["new_updated_post"][k] for k in ("thread_id", "name", "archived", "pinned")}}}, indent=2))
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
    p = sub.add_parser("guide")
    p.add_argument("--before", required=True)
    p.set_defaults(func=lambda args: print("GUIDE " + json.dumps(apply_guide())))
    p = sub.add_parser("verify")
    p.add_argument("--before", required=True)
    p.add_argument("--out")
    p.add_argument("--report")
    p.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    st.load_env(args.env_file)
    args.func(args)


if __name__ == "__main__":
    main()
