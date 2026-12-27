# Round 2 (2026-12-27): channels, private-thread tickets, dynamic roles, photo of the week

Server: OPS ROOM only. Bot: `ops-control-bot` container only.
Raw data: `before.json`, `after.json`, `report.json` (verify `ok: true`, `failures: []`),
`live_results.json`, `verify_out.txt`, `tests_out.txt`.

## 1. Live server changes (tools/round2_tidy.py)

| Item | Result |
| --- | --- |
| Empty duplicate `tickets` in 06 \| CREW AREA (`1522235694620344381`) | archived into `99 \| ARCHIVE` with the archive overwrites; history kept |
| `#xplane-chat` | id `1586775026944974902`, in `01 \| PUBLIC OPS FLOOR`, topic "X-Plane 12 talk: setups, addons and support.", same overwrites as `#msfs-chat`, placed right after `#msfs-chat` |
| `#photo-of-the-week` | id `1586775030325313773`, in `01 \| PUBLIC OPS FLOOR`, topic "One screenshot per member each week. Voting opens Monday.", same overwrites as `#msfs-chat`, last in the category |
| Role `Now Flying` | id `1586775033559257159`, colour `0x22C55E`, hoisted, permissions `0` |
| Role `Butter` | id `1586775040102244493`, colour `0xFACC15`, hoisted, permissions `0` |
| Role `Photographer of the Week` | id `1586775041352138867`, colour `0xEC4899`, hoisted, permissions `0` |

Verification (`report.json`): category order and names unchanged; every existing
channel keeps its id, name, type, parent, overwrites and topic (only the archived
`tickets` moved); every existing role keeps name, colour, hoist, mentionable,
managed, permissions and relative order; `#vatsim-events` last message id is the
same before and after (`1586769643278704675`); `server-hub` untouched.
The three new roles sit at Discord position 1 (same slot as `Pro` and `Live Map`);
existing roles' positions did not change.

New `.env` keys (backup `.env.bak_round2_20261227`):
`TICKET_PANEL_CHANNEL_ID=1522225886282121447`, `NOW_FLYING_ROLE_ID`,
`BUTTER_ROLE_ID`, `STREAMER_ROLE_ID=1522243190709682266`,
`PHOTOGRAPHER_ROLE_ID`, `PHOTO_CHANNEL_ID`.

## 2. Tickets as private threads

- Support ticket modal now opens a PRIVATE THREAD (type 12) under `#submit-ticket`,
  named `ticket-{number}-{member}-{short-subject}` (max 100 chars).
- The creator is added as a thread member; staff members (Support Dispatch,
  Moderator, OPS CONTROL) are added too. Support Dispatch also has Manage Threads
  on `#submit-ticket`.
- On open the thread gets one message that pings the creator and Support Dispatch
  once (`<@member> <@&Support Dispatch>`), with the existing Claim + Close buttons.
- Staff close uses the existing close path: transcript -> `TICKET_TRANSCRIPT_CHANNEL_ID`
  (`#tickets` in `07 | TICKETS AND SUPPORT`, where transcripts already go), then the
  thread is locked and archived (not deleted).
- Stale tickets: a loop every 30 min closes open thread tickets with no human reply
  for 7 days. It posts one friendly line in the thread, then the same transcript
  path, then locks and archives the thread. Reply time is tracked from human
  messages in the thread (`tickets.last_activity_at`). If Discord auto-archives a
  thread first, the bot unarchives it, closes it, and archives it again.
- Legacy channel tickets (`is_thread=0`) are not touched by the stale loop.
- Bug reports still use their old channel + `#bugs` forum flow (not changed).
- Thread name helper + close/stale tests: `tests/test_ticket_threads.py` (9 pass).

Live test (`live_results.json` -> `tickets`):
thread type 12, name `ticket-9001-ops-control-live-staff-close-test`, parent
`#submit-ticket`, creator added to thread, ping mentions Support Dispatch once.
Staff close: thread archived + locked, transcript `Ticket #9001 Closed` posted in
`#tickets` with the `.html` file, DB status `closed` / transcript `delivered`.
Stale close: friendly line posted, The same transcript path, thread archived +
locked. All test threads, transcript messages and rows were deleted after.

## 3. Dynamic roles

| Role | Rule |
| --- | --- |
| `Now Flying` (`1586775033559257159`) | added right after a takeoff post and removed right after the landing post. Wired in both flight post paths: the VATSIM tracker (`vatsim_tracker.py`) and the desktop-app community flight events (`services/community.py`). Added only once. |
| `Butter` (`1586775040102244493`) | earned when the landing rate the app reports in the landing event is a real landing and closer to zero than 100 fpm: `-100 < landing_rate_fpm < 0`. Missing, zero or positive rates never earn it. Kept after it is earned (no auto-removal). Only the app landing event has a real landing rate; the VATSIM tracker does not report one. |
| `Streamer` (`1522243190709682266`, existing name untouched) | auto-added while Discord presence shows a stream and removed when the stream stops. The bot records only the roles it added (`auto_roles` table); a Streamer role picked by hand in `#choose-roles` is never removed. Presence intent is enabled (app flags show it; bot connected with it). |

Live test (`live_results.json` -> `dynamic_roles`): Now Flying added after takeoff,
second add was a no-op, removed after landing; Butter not added for -180 fpm, added
for -64 fpm and kept after a later hard landing; Streamer added while streaming,
recorded, removed after stop; a manual Streamer role was not removed. Bot member
roles restored to `['OPS CONTROL']`.

## 4. Photo of the week

Channel `#photo-of-the-week` (id `1586775030325313773`), role `Photographer of the Week`
(id `1586775041352138867`). Code: `src/bot/cogs/photo_of_week.py`.

- Week = Monday 00:00 to Sunday 23:59 (UTC, `TIMEZONE`).
- Members post their own image in the channel. The bot never posts entries.
- One entry per member per week: the first image is kept; a second one gets a
  one-line reply asking them to delete the extra shot.
- Monday: the bot posts one vote message with that week's entries (image +
  member name) and one number reaction per entry (1️⃣..🔟). Up to 10 entries per
  message; more entries get extra vote messages. No entries -> vote skipped
  quietly.
- Voting closes Sunday 23:59 of the voting week (13 days after the entry week's
  Monday). Most votes wins; a tie goes to the earliest entry. Winner is announced
  in the channel with credit and an @mention.
- Winner gets the temporary `Photographer of the Week` role; it is removed at the
  next Sunday close (or moved to the new winner). A week with zero votes announces
  "no winner" and clears the role.
- One pinned winners message is created on the first winner and edited each week,
  newest winner at the top (last 20 shown).

Live test (`live_results.json` -> `photo_of_week`): vote message posted with
2 embeds and reactions `1️⃣ 2️⃣`; Sunday close announced the winner, gave the role,
created and pinned the winners message with the winner text; empty week was marked
`skipped` with no message. Test messages (including the pin system message), role,
and DB rows were removed; the channel is empty again.

## 5. Tests

`tests_out.txt`: 27 modules run one by one, 26 pass. The only failure is the
known unrelated `tests.test_scambait.test_scambait_message_soft_bans_and_warns`.
New tests: `test_ticket_threads` 9, `test_dynamic_roles` 13, `test_photo_of_week` 14.
Bot restarted with 36 cogs loaded, 0 failed, 0 errors in recent logs.

## 6. Not touched / needs a decision

- `#vatsim-events`: untouched, last message id unchanged (proved in `report.json`).
- `server-hub`: left alone as approved.
- Bug reports (Report Bug modal) still create a bug channel + `#bugs` forum post.
  Ask the owner if bug reports should also move to private threads; not changed
  because only tickets were requested.
- Photo of the week: the first vote opens Monday 2026-12-28 for shots posted in
  the week of 2026-12-21. Sunday winner announcements arrive at 23:59 UTC.
- Streamer: a member who picks the Streamer role by hand in `#choose-roles` keeps
  it even when not streaming (the bot only removes what it added). If the owner
  wants the role to follow presence only, the Streamer button can be removed from
  the chooser.
