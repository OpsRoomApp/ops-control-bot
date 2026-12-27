# Round 3 evidence — OPS ROOM Discord (27 December 2026)

Server: `1522060678113001473` (OPS ROOM only). Container: `ops-control-bot` only.
Every live item below was verified with REST reads/writes from inside the bot container
and the test artefacts were removed afterwards (`post_check.json`).

## 1. What is live

### Forum channels and tags
- `#bugs` (`1522234428515156028`) was already a Forum channel (type 15) and is empty.
  - Tags: **Open** `1586787086806163749`, **Confirmed** `1522235889420599377` (kept id),
    **Fixed** `1586787086806163750`, **Duplicate** `1586787086806163751`.
  - Topic/report template: `Report bugs in OPS ROOM. Template: Sim (MSFS 2020 / MSFS 2024 / X-Plane 12) - OPS ROOM version - What happened - What you expected.`
  - The Report Bug modal still works. It now creates a public post (thread) in `#bugs`
    with the **Open** tag, mentions the reporter, owner and developer, and stores the
    thread id. No private bug channel is made. Verified live and removed.
- `#beta-feedback` (`1522235025712742471`) is a text channel and Discord rejects
  text→forum conversion through the API (`PATCH type` returns 400, value must be 0 or 5).
  The old empty channel was kept untouched. A new forum in the same category
  (`04 | PUBLIC BETA`) was created: **#beta-feedback-forum** `1586787088295010370`.
  - Tags: **MSFS 2020** `1586787088295010371`, **MSFS 2024** `1586787088295010372`,
    **X-Plane 12** `1586787088295010373`.
  - Topic: `Beta feedback by simulator. New post for each report; tag your simulator. Older posts stay in #beta-feedback.`
- Feedback forum `1522234516922433661` tags were renamed keeping ids:
  **Under Review** `1522236189371928667`, **Planned** `1522236206514044928`,
  **Shipped** `1522236265196421240` (was Implemented), **Rejected** `1522236234691379221`
  (was Not Planned).

### Feature request voting
- Bot adds a 👍 vote reaction to every new post in the feedback forum. Count is kept in
  the database; at 10 votes the request gets the **Planned** tag and is listed once in
  **#planned-features** (`1586787091650445362`, created in `03 | SUPPORT DESK`, env
  `PLANNED_FEATURES_CHANNEL_ID`). The list message is kept updated.
- Staff command: `/feature status thread:<request> status:<Planned|Shipped|Rejected> [note]`.
- **Shipped** replies to the original request, marks it Shipped, and pings voters
  **once**; a second call does not ping again. **Rejected** only applies the tag.
- Live test: temporary request, 10 votes → Planned tag + `#planned-features` entry;
  Shipped → one reply with the 10 voter mentions, Shipped tag; second Shipped call
  `pinged: 0`; Rejected → tag only. All test rows/messages/thread removed.

### Bug fix closure
- When a release ships (release auto-post or release poller), the bot scans bugs tagged
  **Fixed** (active and archived threads), replies `<@reporter> Fixed in vX.Y.Z.` and
  records the bug in `bug_fix_notices`. Never pings twice.
- Live test: temporary Fixed bug → one reply, second and third calls `[]`, only one
  message in the thread. Thread/rows removed.

### Community milestone post
- Watcher counts real `flight_logs` rows. Current count: **466** (487 distinct
  `community_flights.flight_id`), below 1000, so **no milestone post was made** and
  nothing was faked.
- Thresholds: 1000, 5000, 10000. First crossing posts once in `#general`, records it in
  `community_milestones`, and only the highest newly crossed threshold is posted.
- Live check: `post: null`, `#general` last message unchanged.

### Release post update button
- Release auto-posts now include one link button labelled **Download / Update** to
  `https://opsroom.live/downloads`. No other change to the release post.
- Baseline: version `0.25.1` already tracked with no message id; the next new version
  gets the button and triggers bug-fix closure.

### Staff quick replies (staff only, current channel)
- `/install`, `/vatsim setup`, `/xplane`, `/licence` (default permission Manage Messages
  + runtime staff check).
- `/pro info` — the `/pro` group name already exists (`ProCog`: redeem, status), so the
  staff Pro answer is a subcommand with the same runtime staff check. All 5 answers were
  verified registered and live in the guild command list.
- Answers: `install` → downloads + first-run modes + update; `vatsim` → Settings ACTIVE
  NETWORK VATSIM + CID + OFP; `xplane` → X-Plane 12.1.1+, Settings › Simulator, allow
  local traffic, no FSUIPC; `pro` → €24.99 once, 6 PCs, neural voices, 146 packs, career,
  cloud logbook; `licence` → Licence & Pro ACTIVATE, DEACTIVATE THIS PC to move.

### Auto-responder (21 pairs in SQLite `auto_responses`)
- Channels: `#general`, `#support-general`, `#installation-help` only.
- Ignores staff/mods/admins (owner, admin, Manage Messages, staff role ids), bot and
  webhook messages; one reply per message; 20 s cooldown per channel.
- Live checks: 21 rows seeded (re-seed inserts 0), match, one reply, cooldown block,
  staff ignored, reply contains one `https://opsroom.live/` link.

| # | slug | Triggers | Answer | Link |
|---|------|----------|--------|------|
| 1 | install-update | how do i install, how to install, install ops room, installing ops room, installer, how do i update, how to update, update ops room | Download the installer or portable ZIP from the downloads page and run it. On first run pick App window, Browser, or Tray, then open OPS ROOM. For updates, use the in-app update notice or install the newest version from the same page. | https://opsroom.live/downloads |
| 2 | system-requirements | system requirements, what do i need to run, pc specs, windows version, will it run on my pc, minimum specs, supported windows | OPS ROOM runs on Windows 10 or 11 and needs Microsoft Flight Simulator 2020/2024 or X-Plane 12 on the same PC. A standard user account is enough; Xbox and cloud streaming are not supported. | https://opsroom.live/getting-started |
| 3 | simulator-support | msfs 2024 support, msfs 2020 support, x-plane 12 support, xplane 12, does it support xplane, which simulators, supported simulators, does it work with msfs, does it work with x-plane | OPS ROOM supports Microsoft Flight Simulator 2020 and 2024, and X-Plane 12 (12.1.1 or later). Pick your simulator in Settings › Simulator; X-Plane 12 connects through its local API. | https://opsroom.live/faq |
| 4 | is-it-free | is it free, is ops room free, does it cost, do i have to pay, price of ops room, free trial, how much does ops room cost | OPS ROOM is free in public beta: VATSIM features, Black Box, EFB home, dispatch, briefing and local announcer voices stay free. Pro is optional and adds the extras on top. | https://opsroom.live/faq |
| 5 | pro-cost-and-adds | how much is pro, pro price, what does pro add, what is pro, cost of pro, pro licence, what does pro include, is pro worth it | Pro is €24.99 once, no subscription, and works on up to 6 PCs. It adds cloud neural voices, all 146 airline announcement packs and backgrounds, the pilot career and the cloud logbook. | https://opsroom.live/pro |
| 6 | packs-free-or-pro | are packs free, which packs are free, airline packs free, do packs cost, packs included, are announcement packs free, free packs | Default announcements and the SimBrief airline background are free. Airline announcement packs and airline backgrounds need a Pro licence. | https://opsroom.live/airline-packs |
| 7 | packs-auto-download | how do packs download, do i need to download packs, packs download, where are packs, announcement packs download, how do i get packs | Packs download by themselves: OPS ROOM reads the airline from your SimBrief plan and fetches the matching pack in the background. New packs and updates need no new installer. | https://opsroom.live/airline-packs |
| 8 | licence-new-pc | new pc, move pro to another pc, move licence, move license, how do i activate pro, where do i enter my licence, where do i enter my license, licence key, license key, transfer licence, second pc, activate pro | Open Licence & Pro in OPS ROOM, paste your key and press ACTIVATE. To move Pro to a new PC, press DEACTIVATE THIS PC on the old PC first, then activate on the new one; one licence covers up to 6 PCs. | https://opsroom.live/pro |
| 9 | no-fsuipc | fsuipc, xpuipc, do i need fsuipc, fsuipc needed, xpuipc needed, is fsuipc required | X-Plane 12 needs no FSUIPC or XPUIPC; it uses the X-Plane local API. For MSFS, OPS ROOM uses SimConnect, and FSUIPC 7 or 8 gives the full telemetry and aircraft data. | https://opsroom.live/documentation |
| 10 | connect-discord-app | connect discord, link discord, how do i link discord, discord in the app, share flights to discord, discord not connected | In OPS ROOM open Settings and find DISCORD COMMUNITY, then press CONNECT DISCORD and approve in the browser. Turn on SHARE FLIGHTS TO DISCORD (OPT-IN) to post takeoffs and landings and appear on the leaderboard. | https://opsroom.live/discord |
| 11 | open-a-ticket | open a ticket, how do i get help, contact support, need support, report a bug, where do i report a bug, how do i report a bug | Open a private support ticket with the Create Support Ticket button in #submit-ticket. For bugs, use Report Bug in #submit-ticket or make a new post in #bugs. | https://opsroom.live/support |
| 12 | career-start | how does career start, start career, career mode, how do i start the career, new career, pilot career, how does the career work | Pro's pilot career starts you as a Cadet First Officer with the ATR 72 / Q400 rating and the regional turboprop contract. Rank, pay, reputation and type ratings grow flight by flight. | https://opsroom.live/pro |
| 13 | push-to-talk | push to talk, push-to-talk, how do i talk, ptt, ptt key, talk to first officer, voice key | Use push-to-talk in the intercom card or the first officer briefing: hold the PTT key and speak. The default key is T, and you can change it in Settings. | https://opsroom.live/faq |
| 14 | sim-not-detected | simulator not detected, sim not detected, not connecting to msfs, not connecting to xplane, not connecting to x-plane, status board empty, no telemetry, telemetry not working | Load into a flight first, then start OPS ROOM. For MSFS check that FSUIPC 7 or 8 is installed and recognised; for X-Plane 12 check the local API port in Settings › Simulator and allow local traffic in the X-Plane Network settings. | https://opsroom.live/documentation |
| 15 | defender-warning | windows defender, antivirus, smart screen, virus warning, installer flagged, is it safe | Security tools sometimes warn about new or unsigned apps. Check that the installer hash matches the SHA-256 on the Downloads page; the source is public at github.com/OpsRoomApp. | https://opsroom.live/downloads |
| 16 | app-window-no-open | app window does not open, app window won't open, window won't open, window does not open, blank app, black window, install webview2 | Install the Microsoft WebView2 runtime, or open OPS ROOM in Browser mode from the tray icon. You can change the start mode any time in Settings › Startup & windows. | https://opsroom.live/getting-started |
| 17 | low-telemetry-rate | low telemetry, telemetry rate, single digit, laggy telemetry, updates slow | OPS ROOM prefers exclusive FSUIPC access. Close other tools that share the FSUIPC offset table, then check the negotiated rate on the Status Board. | https://opsroom.live/documentation |
| 18 | fenix-adapter-silent | fenix adapter, fenix not working, fenix silent, fenix telemetry | Turn on telemetry export in the Fenix configuration page, then restart OPS ROOM. The Fenix adapter needs FSUIPC 7 or 8. | https://opsroom.live/documentation |
| 19 | chartfox-missing | chartfox, charts missing, no charts, chartfox not working, briefing charts | Open Briefing › Charts and press CONNECT, then check Settings › Diagnostics › ChartFox. If a scope is missing, reconnect with that scope and the charts sync again. | https://opsroom.live/documentation |
| 20 | cpdlc-hoppie | cpdlc, hoppie, datalink logon, acars, cpdlc failing, cpdlc not working | Hoppie logon codes rotate. Put the current Hoppie logon code in Settings, and use only one Hoppie client per callsign. | https://opsroom.live/faq |
| 21 | xplane-features | xplane features, x-plane features, what works on x-plane, what works on xplane, msfs only features, gsx on xplane, efb on xplane | On X-Plane 12 you get telemetry, Flight Watch, Black Box, logbook, dispatch, announcements and radio tuning. GSX, the MSFS 2024 EFB app, the toolbar panel and aircraft adapters are MSFS only. | https://opsroom.live/faq |

Full DB rows: `auto_responses.json`.

### Installation guide refresh
- The admin's original post is in thread `1535274956907089981`. The bot cannot edit a
  message authored by another user (403 `Cannot edit a message authored by another user`),
  so the old thread was left untouched and re-archived.
- New bot-authored post: **Installation (Updated 27 December 2026)** in
  `#installation-help`, thread/message `1586787264288129105`, active and **pinned**.
  Footer keeps credit: `**Guide by trashimgame.** Updated 27 December 2026.`

Old (4 steps):
1. Download Windows installer from public release page.
2. Launch `OPS ROOM.exe`; desktop host opens in default browser.
3. Set SimBrief Pilot ID and VATSIM callsign in Settings.
4. Enter Hoppie Code and Announcements folder path.

New (7 steps, same numbered tone):
1. Installer or portable ZIP from https://opsroom.live/downloads.
2. First run start-mode choice: App window (recommended), Browser, Notification area
   (tray); SAVE AND CONTINUE / OPEN OPS ROOM; optional **Start OPS ROOM with the
   simulator** (MSFS 2024 only, tray + one EXE.xml entry); change later in
   Settings › Startup & windows.
3. SimBrief Pilot ID/username, VATSIM CID, Hoppie logon code for CPDLC; ChartFox via
   Briefing › Charts → CONNECT.
4. Announcements folder path; simulator in Settings › Simulator (MSFS 2020/2024,
   X-Plane 12 12.1.1+); X-Plane: load a flight and allow local traffic, no FSUIPC.
5. Free app; Pro optional €24.99 one-time, up to 6 PCs; Licence & Pro → ACTIVATE;
   move with DEACTIVATE THIS PC first.
6. Packs download by themselves from the SimBrief airline, update without installer;
   default announcements free, Pro packs need Pro; start sim and load a flight.
7. Updates: startup check and notification, in-app updater or newest installer.

Full old/new text and guide state: `report.json`.

### Streamer and chooser
- Chooser message `1537244010836394055` now has 11 buttons and no Streamer button.
  Custom ids, in order: `1522242332051902495` (MSFS 2020), `1522242451816054814`
  (MSFS 2024), `1522243082488385556` (VATSIM Pilot), `1522335128137891892` (OBS Tools),
  `1522334893349015752` (Camera and Charts), `1522334774746812558` (Performance),
  `1522334694484738130` (Ground Control), `1522333870526169221` (VATSIM FIDS),
  `1522333693014839296` (Briefing), `1522243311417426045` (Dispatch),
  `1522335332140454069` (Live Map). Streamer role `1522243190709682266` still exists
  in the guild and is owned by the presence watcher only.

## 2. Snapshot and "nothing else changed"
- `before.json` / `after.json`: categories, channels, roles, permissions, chooser,
  guide, tags, old beta channel. Channel count 49 → 51 (only `planned-features` and
  `beta-feedback-forum`); roles 34 unchanged; category order unchanged.
- Raw verify against `before.json` reports one difference only:
  `vatsim-events content changed`. This was **not** our edit: the existing round-2
  `vatsim_events` cog (unchanged code) posted one real VATSIM event
  `1586788551276892321` ("Poland Sunday - TMA Warszawa") at 16:51:11 UTC after the
  snapshot. The previous last message `1586786413796397147` is still present and
  unmodified; no round-3 code touches `#vatsim-events`.
- Verify against `before_adjusted_vatsim_poller.json` (same snapshot with only that
  expected poller post id accepted) → `ok: true, failures: []`
  (`verify_after_live_adjusted.txt`).
- `post_check.json` after cleanup: no test threads, no messages in bugs/feedback/beta/
  planned/installation-help, planned channel empty, DB test rows 0, `auto_responses` 21,
  `community_milestones` 0. The two remaining `bugs` rows are pre-existing real rows
  (ids 1 and 2, reporter Exzonom, closed).

## 3. Tests
- Live tests (`live_results.json`, `live_out.txt`): all 7 groups `ok: true` — state and
  commands, bug report forum, bug fix closure, feature voting, milestone, auto-responder,
  quick replies.
- Local module tests: run per module (`full_tests_out.txt`). All modules OK except the
  known unrelated failure `tests.test_scambait.test_scambait_message_soft_bans_and_warns`.
  Note: `dynamic_roles`, `moderation`, `scambait`, `ticket_close_flow`, `vatsim_events`
  and `verify` print OK (or the known scambait failure) but the Python process stays
  alive afterwards until the harness timeout (exit 124); this is a test-process exit
  hang, not a test assertion failure. Other modules exited 0 (list in
  `full_tests_out.txt`).

## 4. Needs from the owner
1. Original admin guide cannot be edited by the bot (403). The new pinned post is live;
   decide if the old archived thread `1535274956907089981` should be deleted/redirected.
2. Old text `#beta-feedback` cannot be converted by the API. It is empty and untouched;
   delete or archive it manually if wanted, next to the new `#beta-feedback-forum`.
3. Staff Pro quick reply is `/pro info` because `/pro` already exists; confirm this name
   is acceptable.
4. Streamer role `1522243190709682266` remains in the guild, presence-only, no chooser
   button.
5. Milestone needs a real count of 1000 flights; currently 466, so no post yet. Next
   natural milestone post is at 1000.
6. Next release auto-post will show the Download / Update button and ping Fixed-bug
   reporters once.
