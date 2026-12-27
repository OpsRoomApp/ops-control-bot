# Server tidy round (2026-12-27)

Server: OPS ROOM (guild `1522060678113001473`) only.
Bot: `ops-control-bot` container on OCI only.
Raw data: `before.json`, `after.json`, `report.json` (verify `ok: true`, `failures: []`),
`role_test_results.json`, `tests_out.txt`.

## Categories and channels, before -> after

Before:

| Pos | Category | Channels |
| --- | --- | --- |
| 0 | 00 \| RECEPTION | decoy-ops, arrivals, rules, announcements, downloads, release-notes, roadmap, resources, choose-roles, verification |
| 1 | 01 \| PUBLIC OPS FLOOR | general, msfs-chat, vatsim-ops, screenshots-and-setups, videos-and-streams |
| 2 | 02 \| SUPPORT DESK | submit-ticket, support-general, known-issues, installation-help, feedback-and-feature-requests, bugs, support |
| 3 | 03 \| PUBLIC BETA | beta-notams, beta-feedback, test-reports, update-discussion, compatibility-reports |
| 4 | 04 \| LIVE OPERATIONS | atis-metar-notams, vatsim-events, live-ops |
| 5 | 05 \| Tickets and Support | tickets, bug-reports, ticket-13-valor |
| 6 | VOICE \| OPERATIONS | Dispatch Desk, Ramp Control, Briefing Room, Quiet Cockpit |
| 7 | 06 \| CREW AREA | staff-briefing, moderation-log, support-log, tickets, release-planning, moderator-only, logs |
| 8 | 07 \| PRO | pro, pro-support |

Uncategorized: `server-hub`.

After:

| Pos | Category | Channels |
| --- | --- | --- |
| 0 | 00 \| RECEPTION | decoy-ops, arrivals, rules, announcements, downloads, release-notes, roadmap, resources, choose-roles, verification |
| 1 | 01 \| PUBLIC OPS FLOOR | general, msfs-chat, vatsim-ops, screenshots-and-setups, videos-and-streams |
| 2 | 02 \| PRO | pro, pro-support (permissions untouched) |
| 3 | 03 \| SUPPORT DESK | submit-ticket, support-general, known-issues, installation-help, feedback-and-feature-requests, bugs |
| 4 | 04 \| PUBLIC BETA | beta-notams, beta-feedback, test-reports, update-discussion, compatibility-reports |
| 5 | 05 \| LIVE OPERATIONS | atis-metar-notams, vatsim-events, live-ops |
| 6 | VOICE \| OPERATIONS | Dispatch Desk, Ramp Control, Briefing Room, Quiet Cockpit |
| 7 | 06 \| CREW AREA | staff-briefing, moderation-log, tickets, release-planning, moderator-only, logs |
| 8 | 07 \| TICKETS AND SUPPORT | tickets (ticket transcript channel used by the bot) |
| 9 | 99 \| ARCHIVE | support, bug-reports, support-log, ticket-13-valor |

Renamed categories: `07 | PRO` -> `02 | PRO`, `02 | SUPPORT DESK` -> `03 | SUPPORT DESK`,
`03 | PUBLIC BETA` -> `04 | PUBLIC BETA`, `04 | LIVE OPERATIONS` -> `05 | LIVE OPERATIONS`,
`05 | Tickets and Support` -> `07 | TICKETS AND SUPPORT` (new, at the end before ARCHIVE).
Every channel id, type, parent (except the archived four) and overwrite set is
unchanged, proved by `verify` in `tools/server_tidy.py`.

## Archived (moved to 99 | ARCHIVE, history kept, nothing deleted)

- `support` (forum) -> 99 | ARCHIVE. `support-general` stays as the one general support channel.
- `bug-reports` -> 99 | ARCHIVE. `bugs` forum stays as the one bug channel.
- `support-log` -> 99 | ARCHIVE. It was empty; `logs` and `moderation-log` stay because they hold different live data (`logs` = bot logs incl. joins/leaves, `moderation-log` = moderation actions).
- `ticket-13-valor` -> 99 | ARCHIVE (leftover per-ticket channel).

`99 | ARCHIVE` permissions: `@everyone` cannot view; Support Dispatch, Moderator,
Beta Coordinator, Developer, System Admin, Operations Director can view. The four
archived channels got the same overwrites as the archive category.

Ticket channels: `submit-ticket` stays as the entry point (live panel); `tickets`
in 07 stays because the bot writes closed-ticket transcripts there
(`TICKET_TRANSCRIPT_CHANNEL_ID`). They do different things, so both stay.

## Server-hub

`server-hub` (id `1568039830376419361`) is Discord channel type 20. Discord
accepted the move request (HTTP 200) but kept `parent_id` null, so it cannot be
put in `00 | RECEPTION`. Left untouched and reported by `verify` as the one
known uncategorized channel.

## Topics

40 text/forum channels got a short topic. Existing topics were not changed.
Voice channels were not touched. The full list is in `after.json`
(each channel has `topic`).

## Choose-roles fix

- `roles_cog.py` now uses 12 persistent buttons with `custom_id="role:id:<role_id>"`
  (MSFS 2020, MSFS 2024, VATSIM Pilot, Streamer, OBS Tools, Camera and Charts,
  Performance, Ground Control, VATSIM FIDS, Briefing, Dispatch, Live Map).
- Removed the old Public Beta select. Pro, staff roles, Member, Verified Tester,
  Public Beta, Server Booster, OPS CONTROL and @everyone are not offered; the
  handler also refuses any role id not in `SELF_ROLE_IDS`.
- Reposted/updated the live chooser message `1537244010836394055` in
  `#choose-roles` with the 12 buttons.
- Live test found one wrong id: OBS Tools was `1522235128137891892` instead of
  `1522335128137891892`. Fixed in code, message and tool, then retested.

## Assigned roles fix and live tests

Run with `tools/live_role_tests.py` inside the bot container, using the bot's
own member `1532784515418951721` as the test member, calling the production
code paths. Results in `role_test_results.json`.

| Test | Result |
| --- | --- |
| Chooser offers 12 roles, all live, none forbidden | pass (missing `[]`, forbidden `[]`) |
| Click Briefing -> `Added Briefing.`, role present | pass |
| Click Briefing again -> `Removed Briefing.`, role gone | pass |
| Chooser guard on Pro and Moderator ids | pass (`That role cannot be selected here.`, not granted) |
| Verify button -> adds Member (`1532769094011588850`) | pass (`You are verified! Full server access granted.`), test role removed |
| `/betatester add` -> Verified Tester + Public Beta | pass, ids match live roles |
| `/betatester remove` -> removes both | pass |
| Pro service add -> Pro role (`1586740511526359091`) | pass (`ok`, `changed`) |
| Pro service remove | pass (`ok`, `changed`) |
| Bot member roles after tests | `['OPS CONTROL']`, equal to initial |

Role rename: `Brefing` (id `1522333693014839296`) -> `Briefing`. No code or
config used the misspelling (only a comment in `tools/server_tidy.py`).

## Bot tests

`tests_out.txt`: all test modules run one by one. All pass except the
pre-existing failure `tests.test_scambait.test_scambait_message_soft_bans_and_warns`
(unrelated to this round; moderation code does not send to the scambait channel).
The new and changed tests pass: `test_rolepanel` 6, `test_bug_notify` 3,
`test_verify` 6, `test_pro` 16, `test_member_logs` 11.

## Not touched, needs a decision

- `server-hub`: Discord type 20 channel, cannot be moved into a category.
- Empty duplicate `tickets` in `06 | CREW AREA` (id `1522235694620344381`):
  looks unused, not archived because it was not in the approved list and we were
  not sure. Topic was set on it per the topic rule.
- Pro channels' permissions: checked unchanged by `verify`.

## Ideas, ranked

1. Delete or archive the empty duplicate `tickets` in `06 | CREW AREA` (staff
   confusion risk: two `#tickets`).
2. Add a short "start here" message in `#arrivals` linking `#rules`,
   `#choose-roles` and `#verification` (new-member path in one place).
