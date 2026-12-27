# Round 5 evidence: privacy check, user counts, gift Pro prepared, live dry run

Date: 2026-12-27. Nothing was granted. No DMs were sent. No roles were changed.
Nothing was deployed. Website is local only; live site stays on 0.25.1. Bot on OCI stays on fc91503.

## 1. Privacy policy check and local additions

File: `opsroom-website/src/pages/Privacy.jsx` (local edit only, not deployed).

What the policy said before this round:

- Data collected: bug reports and optional diagnostics, support messages (name, email, subject, message), update checks, opt-in community flight data, and aggregate download statistics with hashed IP addresses.
- It did not describe licence keys, Pro orders, email for key delivery, Stripe payment/order identifiers, Discord ID, VATSIM CID link, cloud logbook sync records, or gift licences.
- Sharing: it named only hosting/failover for update checks and third-party CDNs for fonts/maps. It did not name Stripe, Oracle Cloud or Cloudflare as processors.
- Retention: bug/support up to 12 months after closure; community feed live only; download analytics 90 days; local app data until deleted. Licence, order, Discord link, activation and cloud sync retention were missing.
- Rights: access, rectification, erasure, restrict/object, portability, withdraw consent; email `support@opsroom.live` with subject "Privacy request", 30 days; complaint to local authority (UK ICO named). No EU/EEA data authority example and no licence/payment-specific path.
- Cookies: public website sets no cookies; admin panel uses a strictly necessary session cookie on its subdomain.
- Contact: `support@opsroom.live`.
- GDPR naming: section 1 does name "the UK GDPR and the EU General Data Protection Regulation". It did not name the EEA. The old page did not name any EU/EEA representative or international transfer safeguards.

Local additions made:

- Last updated date changed to December 2026.
- New 4.5 "Licences, Pro and payments": email, name if Stripe sends it, Stripe order/payment IDs, amount/currency, licence key and ID, dates; purpose; Stripe handles card and we never see full card. Activation stores licence key, seat number, salted hash of device public key and last check time; no IP stored for activation, rate limiting in memory only; 6 PC limit.
- New 4.6 "Discord link, VATSIM and cloud sync": Discord ID stored with licence for Pro status and Pro role; VATSIM CID + Discord ID if linked in Discord for takeoff/landing posts; cloud sync stores logbook, career and scratchpad against licence ID; opt-in/off stops new uploads; delete on request.
- New 5.3 "Who we share data with": names Stripe, Oracle Cloud and Cloudflare; Google Fonts and map tile providers; no sale/rent; transfers outside EU/EEA under appropriate safeguards.
- Retention added: licence/order/gift/Discord link kept while active and up to 24 months after end/revoke (invoice records longer where tax law requires); activation records while seat active or until deactivation; cloud sync while on, delete on request.
- Rights added: EU/EEA Data Protection Authority example and UK ICO; how to request licence/order/Discord link/cloud sync data; deletion does not cancel or refund a payment.

Exact public wording is in the file and in the commit diff.

## 2. Aggregate user count check (read-only live DB queries)

Live licence DB: `/opt/opsroom-licences/licences.sqlite3` (read-only inside `opsroom-admin-api`).
Bot DB: `/opt/ops-control-bot/data/ops-control.db` (read-only).

Observed on 2026-12-27:

- Licences total: 53. Active now: 1. Active but expired: 1. Revoked: 51.
  - The 51 revoked rows are test/live-proof keys (notes such as "round 0.55.0 live proof" and "round 0.46.0 ..."), not users. So 53 is not a user count.
- Licence seats on rows: 26 x 1 seat, 25 x 2 seats, 2 x 6 seats. Only 2 rows use the current 6-seat shape.
- Activations: 4 rows total, 2 rows active (not revoked), 1 distinct active licence key. Latest check 18 hours ago. This means 1 active licence file was checked recently. Rows with revoked licences can remain; not a count of people.
- Stripe orders: 1 total, 1 fulfilled, amount 2499 EUR cents (€24.99), 0 orders with a Discord ID linked.
- Pro Discord links: 0 (no stripe order Discord IDs, no gift table yet on live DB).
- Sync records: 3 rows total, 1 distinct licence ID (flight and scratchpad; no career record). Last sync 25 Dec 2026.
- Live pages active: 0.
- Download analytics file: 136 events total, 134 in the last 90 days, 102 distinct salted IP hashes, all version 0.25.1. This counts download-button events, not installs or unique people; one person can click multiple times and a changed IP becomes a new hash.
- Update check count: not stored. There is no counter or persisted access count for `update.json`, so it cannot be reported today.
- Bot DB: `member_joins` 98 current Discord members (matches owner's "about 98"); `users` 128 rows are Discord bot users (historical Discord profiles), not app installs; only 1 row has an OPS ROOM version value. Not an app user count.
- Auto-responder pairs: 21.

Which numbers are reliable today:

- Reliable: active licence count (paid/gift licence table) = 1; active licence with activation = 1; distinct synced licence = 1; Discord link count = 0; Discord server human members = 98. The last one is Discord membership, not app usage.
- Not a user count: total licences (test rows), all activation rows (revoked rows persist), download events (clicks, not installs), bot `users` (Discord bot history).
- Not available: update checks, true installs, monthly active app users, free users (the free app has no account and needs no licence).

Simplest privacy-safe addition for a true usage signal:

- Add one aggregate daily counter only: `daily_active(day TEXT PRIMARY KEY, pings INTEGER)`.
- App sends one bare HTTPS POST per day on first launch after the local date changes, with no body, no install ID, no device ID, no email, no Discord ID, no IP logging, no cookie and no fingerprint.
- Server ignores headers, stores only the UTC date and increments the count. Disable nginx access logging for that path. IP still exists in transit at the network layer, but is not stored or logged.
- Add an app setting "Send anonymous daily usage count", on by default with a clear opt-out. If off, no request is made.
- What it counts: active app instances per day (one PC can count once per day; a reinstall can count again). It is not a unique install count across days. A true unique install count would need a persistent random install ID, which is a device identifier, so that is rejected under the no-device-ID rule. A separate first-run-only aggregate counter would give approximate installs without an ID.

## 3. Gift Pro mechanism (prepared, not run on members)

Admin-api:
- New `opsroom-website/admin-api/app_gifts.py`, mounted in `main.py`.
- `POST /api/pro/gift/dry-run` (bot bearer token): read-only; returns count and list of who would get a licence and who already has Pro. Writes nothing.
- `POST /api/pro/gift/apply` (bot bearer token): mints one real Pro licence per Discord ID in the same `licences` table: key format `OR-XXXX-XXXX-XXXX-XXXX`, plan `pro`, all `PRO_FLAGS`, 6 seats, status `active`, `note = gift_members_2026_12`, expiry set to 2100-01-01 as no practical expiry. Links the Discord ID in new `pro_gifts` table. Idempotent: existing gift or active paid Pro is skipped and no second licence is made.
- `/api/stripe/discord/status` and `/api/stripe/discord/members` now include gift licences.
- No Stripe order rows are created. No emails are sent by admin-api.

Bot:
- `src/bot/services/pro.py`: member filter (skips bots; staff optional; staff = owner, administrator, manage-messages, or moderator role), dry-run and apply API calls, gift DM sender with 1-second spacing, 3-line DM text.
- `src/bot/cogs/pro.py`: owner-only `/pro gift [skip_staff] [confirm]`. Default `confirm=false` is a dry run and shows the count and member list in the bot log/ephemeral message. `confirm=true` mints, grants the Pro role, and sends DMs. Not run against members.
- No channel changes, no new channel, no other server.

DM text (exactly 3 lines):

```
OPS ROOM Pro is our gift to members of the Discord server.
Your licence key: <OR-XXXX-XXXX-XXXX-XXXX>
Activate it in OPS ROOM under Licence & Pro. It works on up to 6 PCs.
```

Live dry-run result (read-only Discord member API + read-only licence DB; no writes):

- Guild members total: 99
- Bots skipped: 1
- Human members: 98
- Staff members: 5
- Already has Pro: 0
- Would gift by default (includes staff): 98
- Would gift if owner says skip staff: 93

Full Discord ID + name list is in `dry_run_live.json`.

## 4. Tests run

- Admin-api: `test_app_gifts.py` 6 passed; with `test_app_stripe.py` and `test_app_sync_rank.py` 36 passed.
- Bot: `test_pro_gift.py` + `test_pro.py` 25 tests OK.
- Website build: exit 0, 18 routes prerendered.

## 5. Commits

- Website (local only, not deployed, not pushed): see final report hash.
- Bot (local only, not deployed, not pushed): see final report hash.
