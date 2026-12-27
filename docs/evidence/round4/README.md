# Round 4 evidence: Pro pitch, Pro channel posts, test exit hangs

Date: 2026-12-27. All commits are local only. Website is local only; live site stays on 0.25.1.

## 1. Website Pro page

Files: `opsroom-website/src/data/proOffer.js`, `src/pages/Pro.jsx`, `src/pages/Home.jsx`, `src/pages/home.css`, `src/pages/pro.css`, `src/pages/ProThanks.jsx`, `src/pages/FAQ.jsx`.

Final lines:

- Price: `€24.99 once. Not a subscription. Up to 6 PCs.`
- Free line: `VATSIM features stay free forever.`
- Hero: `Pro adds the voices, the packs, the career, the cloud logbook and the streamer kit.`
- Hero subline: `The optional one-time licence for OPS ROOM.`
- Pro leads (5):
  - `First officer and cabin crew voices`
  - `Per-airline packs`
  - `Pilot career`
  - `Cloud logbook`
  - `Streamer kit`
- Free packs: `6 announcement packs are free: DLH, BAW, UAE, BWA, QXE, VOZ. 140 more with Pro.`
- Pack look: `Every pack looks like the real airline, with its own EFB background and announcements.`
- Chapter 01: `First officer and cabin crew voices.` / `First officer and cabin crew voices for the flight.`
- Chapter 02: `6 free packs. 140 more with Pro.` + free packs line + pack look line
- Chapter 03: `Pilot career.` / `Start as Cadet First Officer. Move up to First Officer, then Captain.`
- Chapter 04: `Cloud logbook.` / `Your logbook follows you to every PC.`
- Free band: `VATSIM features stay free forever.` / `The free app is not a trial. Pro is optional.`
- Activation steps:
  1. `Press Buy Pro. Stripe handles the card payment on its secure checkout page.`
  2. `Your licence key appears on the thank-you page and arrives by email.`
  3. `Open OPS ROOM, open Licence & Pro, paste the key and press ACTIVATE.`
  4. `To move Pro to a new PC, press DEACTIVATE THIS PC on the old PC first, then activate the key on the new one.`

Old claim removed everywhere: `Pro unlocks all 146` / `all ${PACK_COUNT} airline announcement packs` no longer exist in `src/` or `admin-api/`.

Home `#free-pro` card now shows the same price line, the 5 Pro leads, the free packs line and the pack look line. It does not repeat the Pro page paragraphs. FAQ answer uses the same approved facts.

ProThanks licence page shows the price line and the move-to-new-PC line; activation steps now say `Licence & Pro` and `ACTIVATE`.

## 2. Transactional email / licence message

File: `opsroom-website/admin-api/app_mail.py`.

- Greeting unchanged (`Hi Name,` or `Hi,`).
- Intro: `Thanks for buying OPS ROOM Pro. Your licence key is below.`
- Price line: `Pro is €24.99 once. Not a subscription. Up to 6 PCs.`
- Activation: `To activate: open OPS ROOM, open Licence & Pro, paste the key and press ACTIVATE.`
- New PC: `To move Pro to a new PC, press DEACTIVATE THIS PC on the old PC first, then activate the key on the new one.`
- Note: `Keep this key safe.`
- Highlights (5):
  - `First officer and cabin crew voices`
  - `Per-airline packs: 6 free, 140 more with Pro`
  - `Pilot career`
  - `Cloud logbook`
  - `Streamer kit`

Deactivation messages inside the app were NOT edited (app chat owns those files). The licence key itself is unchanged.

## 3. Bot posts

Files: `ops-control-bot/src/bot/services/pro.py`, `src/bot/services/pending_actions.py`, `src/bot/cogs/pro.py`.

No Pro welcome or career rank-up post existed before this round. Nothing was doubled.

- Pro welcome, one short message in the Pro channel (id `1586740512872857680`), only when the Pro role is newly granted and only once per Discord ID (bot DB table `pro_welcomes`):
  - `Welcome to Pro, <@id>.`
- Career rank-up, one short message each in the Pro channel:
  - cadet -> first officer: `<@id> is now First Officer.`
  - first officer -> captain: `<@id> is now Captain.`

Welcome is triggered on role grant through `/pro redeem`, pending `pro_role add`, and startup role sync when a missing role is added. Refund/remove does not post. A missing channel skips the welcome and keeps the role; a rank-up with a missing channel retries via the pending action.

Career rank-up source: `opsroom-website/admin-api/app_sync.py` compares the stored career record rank with the incoming `profile.contract_rank` on `/api/sync/push`. Only exact promotion steps queue a new `career_rank` pending action. It uses the Discord ID bound to the licence in `stripe_orders`. No binding, no bot DB, repeated rank, or skipped step queues nothing. Sync still succeeds if the message cannot be queued.

No new Discord channels and no other server.

## 4. Test exit hang fix

Files: `ops-control-bot/tests/test_dynamic_roles.py`, `test_moderation.py`, `test_scambait.py`, `test_ticket_close_flow.py`, `test_vatsim_events.py`, `test_verify.py`.

Cause: unjoined `aiosqlite` worker threads kept the interpreter alive at exit. Each test now registers `self.addAsyncCleanup(close_db)` after `await init_db()`.

Fresh results:
- dynamic_roles exit 0, OK
- moderation exit 0, OK
- ticket_close_flow exit 0, OK
- vatsim_events exit 0, OK
- verify exit 0, OK
- scambait: hang fixed; exits with the known pre-existing failure `test_scambait_message_soft_bans_and_warns` (exit 1, 1 failure, 4 pass)

Bot Pro tests: `tests.test_pro` 20 tests OK, exit 0.
Admin tests: `test_app_stripe.py` + `test_app_sync_rank.py` 30 passed.
Website build: `npm run build` exit 0, 18 routes prerendered.

## 5. App files left alone (app chat owns them)

Not edited, because they are modified in the working tree by the app chat:

- `opsroom-app/source-dotnet/src/OpsRoom/wwwroot/static/index.html`
- `opsroom-app/source-dotnet/src/OpsRoom/wwwroot/static/opsroom.js`
- `opsroom-app/source-dotnet/src/OpsRoom/wwwroot/static/host.html`
- `opsroom-app/source/app/static/index.html`
- `opsroom-app/source/app/static/opsroom.js`
- `opsroom-app/source/app/static/host.html`
- `opsroom-app/source/app/static/host-settings.js`

So first-run/onboarding Pro screen and Pro banner strings, and in-app licence messages, are unchanged. App Pro screen feature list for the app round is in `pro_screen_feature_list.md` (5 lines, also in this README section 2 highlights).

Suggested app Pro banner line if useful later: `Pro adds first officer and cabin crew voices, 140 more packs, pilot career, cloud logbook and streamer kit.` and price line `€24.99 once. Not a subscription. Up to 6 PCs.`

## 6. Discord housekeeping

- `#beta-feedback` (id `1522235025712742471`) moved to `99 | ARCHIVE` (id `1586769463402041386`), read-only overwrite added, topic updated. Not deleted. Evidence: `beta_archive.json`. Channel had no messages (`last_message_id: null`), history kept as-is.
- Old admin guide thread remains archived and was not deleted.
- `/pro info` unchanged.
- Streamer stays presence-only, no chooser button.
- Milestone waits for a real 1000 flights; no fake count and no post was made.

## 7. Needed from owner

- Review the Pro page and email copy in the repo. Website is not deployed, so the live site still shows 0.25.1.
- App chat should apply the 5-line feature list and banner/licence wording in the app round.
- No new channels or secrets were added. Email deploy remains for owner approval.

## 8. Bot deploy (2026-12-27)

Deployed commit `fc91503` (includes `863dd5e`, plus the 2-second Pro channel post gap). Loaded on OCI from a local git bundle; not pushed to GitHub. Details in `deploy_bot.json`.

- Repo on OCI: `/opt/ops-control-bot`. Backup before deploy: `/tmp/ops-control-bot-predeploy-20261227-173521.tgz`.
- Rebuilt and restarted only `ops-control-bot`. No other container was touched.
- Container `Up`; connected to Discord as OPS CONTROL (ID `1532784515418951721`).
- 39 cogs loaded, 0 failed. Slash commands synced. Pending action dispatcher started. Pro channel `#pro` ready.
- Deployed code has `career_rank` in `KNOWN_ACTION_TYPES`, the exact welcome and rank-up text, and `PRO_POST_MIN_INTERVAL_SECONDS = 2.0`.
- Auto-responder: 21 pairs in code and 21 enabled pairs in the bot DB.
- Startup logs show no errors or tracebacks.
- Website: local head `0efa85a`; live site still `0.25.1`; not deployed or pushed.
