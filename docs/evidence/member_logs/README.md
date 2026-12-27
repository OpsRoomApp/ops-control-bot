# Member join / leave logs round (2026-12-27)

## What the bot already had (checked first)

- `src/bot/core/bot.py` already sets `intents.members = True`. Joins were
  received before (the `#logs` channel has "Member Joined" embeds from
  2026-12-06, and the bot log shows welcome handling), so the Guild Members
  intent is already on in the Discord developer portal too.
- `src/bot/cogs/welcome.py` posts the welcome image to `#arrivals` and used
  to call `log_member_join`.
- `src/bot/services/discord_log.py` already sends embed logs through
  `send_log` to `LOG_CHANNEL_ID` (`#logs`, id `1532821757181034568`, in
  `06 | CREW AREA`). That is the existing staff log channel.
- Storage: the bot's SQLite database (`/app/data/ops-control.db` on OCI,
  `/opt/ops-control-bot/data` on the host). No new database was added.

## What changed

- New table `member_joins` (`guild_id`, `user_id`, `display_name`,
  `joined_at`, `left_at`), created by the existing `init_db` schema.
- New cog `src/bot/cogs/member_logs.py` (added to the loader; 34 cogs loaded,
  0 failed):
  - on join: stores the join time in `member_joins` and posts a quiet
    "Member Joined" embed in `#logs`;
  - on startup: backfills `joined_at` for every current human member from
    the guild member list (Discord join time); skips bots;
  - on leave: reads the join time from `member_joins` (so it survives a
    restart, with the member's Discord join time as fallback), stores
    `left_at`, checks the audit log around the event and posts a quiet
    "Member Left" embed in `#logs`.
- `discord_log.py`: `log_member_join` now has User (display name and
  username, no mention), User ID, Joined (UTC) and Account created (UTC).
  New `log_member_leave` adds Left (UTC), Account created (UTC), Time in
  server and Type. Both use the existing `send_log` style (title, fields,
  colour, timestamp). No `content`, no mentions, no pings.
- Leave Type comes only from the audit log:
  - `Kicked by <staff>: <reason>` for an audit entry of type kick with this
    member as target, within 20 s of the leave (one retry after 1 s);
  - `Banned by <staff>: <reason>` for a ban entry with this member as target;
  - `Removed by member prune (<N> days inactive)` for a prune entry in the
    same window, only when the stored join is older than the prune age;
  - `Left on their own` when the audit log was checked and has no match;
  - `Unknown (audit log could not be checked)` when the audit log cannot be
    read. The bot never guesses.
- `welcome.py`: the join log call moved to the new cog so a join is logged
  once. The welcome image and arrivals message are unchanged.
- Only `config.guild_id` (OPS ROOM) is handled; other guilds are ignored.
- No config variable was added; the existing `LOG_CHANNEL_ID` is used.

## Audit log for 2026-12-27 (UTC)

Source: `audit_log_2026-12-27.json` (39 entries, all types).

| Action | Count |
|---|---|
| member role update | 24 |
| invite create | 1 |
| role update (Moderator role permissions by exzonom) | 1 |
| role create (Pro role by the bot) | 1 |
| channel create / update / overwrite (Pro category work) | 12 |
| **member kick** | **0** |
| **member ban add / remove** | **0** |
| **member prune** | **0** |

There is no kick, ban or prune in the audit log for 2026-12-27. Members who
left today were not removed by a Discord kick, ban or prune. The server has
98 human members (1 bot) and the audit log shows 0 joins today.
Discord does not audit plain leaves, so the names of today's leavers cannot
be recovered from the API; they will show up from now on.

## Store after deploy

Source: `member_joins_snapshot.json` (captured from the live database).

- Deployed only the `ops-control-bot` container.
- Bot log: `Loaded: bot.cogs.member_logs`, `Cog loading complete -- 34
  loaded, 0 failed`, `Member join backfill: 98 member(s) stored`.
- `member_joins`: 98 rows, 0 with `left_at`, earliest join
  2026-07-31, latest join 2026-12-17.

## Live sample lines (posted in #logs, then deleted)

Source: `sample_lines_result.json`. Posted through the real
`log_member_join` / `log_member_leave` functions in the bot container, read
back through the Discord API, then deleted to keep the staff log clean.

Sample join (message `1586766793207316695`, deleted 204):

```
Member Joined
User: Sample Pilot (sample_pilot)
User ID: 900000000000000001
Joined: 2026-12-20 10:00 UTC
Account created: 2025-11-02 09:15 UTC
```

Sample leave (message `1586766794771795989`, deleted 204):

```
Member Left
User: Sample Pilot (sample_pilot)
User ID: 900000000000000001
Left: 2026-12-27 15:26 UTC
Account created: 2025-11-02 09:15 UTC
Time in server: 7 days 5 hours
Type: Left on their own
```

Both had no message content and no mention, so no ping.

## Checks

- `tests.test_member_logs`: 11/11 (join store + line, leave after restart
  reads join time from SQLite, kick, ban, kick for another user, prune
  match / ignore, audit error, no join record, backfill skips bots, other
  guild ignored).
- `tests.test_verify`: 6/6 (welcome prompt still works without the join log
  call).
- `tests.test_pro`: 16/16, `tests.test_release_autopost`: 11/11,
  `tests.test_config_attrs`: 4/4, `tests.test_pending_actions_dispatcher`:
  19/19.

## Deploy note

The commit is local only (not pushed, as asked). The same files were copied
to `/opt/ops-control-bot` on OCI and only the `ops-control-bot` container was
rebuilt and restarted. The server repo working tree has those files applied
uncommitted until the commit is pushed.
