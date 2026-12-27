# Pro category round (2026-12-27)

Goal: give the OPS ROOM `Pro` role its own category on the OPS ROOM Discord
server, without changing any other category, channel or role.

## Server style found before the change

- Categories: numbered as `NN | NAME` in order (`00 | RECEPTION` to
  `06 | CREW AREA`), one unnumbered `VOICE | OPERATIONS` category, plus one
  uncategorized channel `server-hub`.
- Channels: lowercase with hyphens (`vatsim-ops`, `release-notes`), voice
  channels in Title Case. No channel had a topic before this round.
- Restricted areas (PUBLIC OPS FLOOR, SUPPORT DESK, PUBLIC BETA, Tickets and
  Support, CREW AREA) use this pattern: category denies `View Channel` to
  `@everyone`, then allows staff roles (`System Admin`, `Developer`,
  `Support Dispatch`, `Moderator`, `Beta Coordinator`) with the value
  `1049600` (bits 10 and 20). The bot role `OPS CONTROL` gets
  `274877910016` in `00 | RECEPTION`. Channel overwrites are identical to the
  category overwrites.

## What changed

- New category `07 | PRO` (id `1586763606933111004`, position 8, last).
- `#pro` (id `1586740512872857680`) moved into it. Same name and id. Topic
  set: `Pro announcements, release notes and chat.`
- New `#pro-support` (id `1586763609424269417`, position 1). Topic:
  `Quick help for Pro members. Ask here and staff will reply.`
- Category overwrites, synced to both channels:
  - `@everyone`: deny View Channel (1024).
  - `Pro` (1586740511526359091, role-level permissions still 0): allow
    View Channel, Send Messages, Add Reactions, Attach Files, Read Message
    History, Create Public Threads, Send Messages in Threads
    (allow `309237746752`). Nothing else: no Manage Messages, Manage
    Channels, Mention Everyone, Manage Roles or Administrator.
  - Staff roles (`Operations Director`, `System Admin`, `Developer`,
    `Support Dispatch`, `Moderator`, `Beta Coordinator`): allow `1049600`,
    the same value they have in `05` and `06`.
  - `OPS CONTROL` (bot): allow `274877910016`, the same value it has in
    `00 | RECEPTION`.
- The Pro role colour, hoist, mentionable and position were not changed.
- No other category, channel or role was changed.

## Files

- `before.json`: full server structure through the Discord API before the
  change (categories, channels, topics, positions, all overwrites, roles).
- `after.json`: the same dump after the change.
- `report.json`: comparison result (`ok: true`, 0 failures) and effective
  permission matrix for each role on each Pro channel.
- `permission_dump.txt`: readable overwrite and effective permission dump.

## Before / after

| Order | Before | After |
|---|---|---|
| 0 | `00 \| RECEPTION` (10 channels) | same |
| 1 | `01 \| PUBLIC OPS FLOOR` (5 channels) | same |
| 2 | `02 \| SUPPORT DESK` (7 channels) | same |
| 3 | `03 \| PUBLIC BETA` (5 channels) | same |
| 4 | `04 \| LIVE OPERATIONS` (3 channels) | same |
| 5 | `05 \| Tickets and Support` (3 channels) | same |
| 6 | `VOICE \| OPERATIONS` (4 channels) | same |
| 7 | `06 \| CREW AREA` (7 channels) | same |
| 8 | (none) | `07 \| PRO` (2 channels: `pro`, `pro-support`) |
| none | uncategorized: `server-hub`, `pro` | uncategorized: `server-hub` |

## Permission proof (computed from the live API data)

Source: `report.json` -> `permission_matrix`.

| Who | View `#pro` / `#pro-support` | Send | Attach / React / History / Threads | Manage msgs / Mention everyone / Admin |
|---|---|---|---|---|
| `@everyone` only | no | n/a (no view) | no | no |
| `Member` (no Pro) | no | n/a (no view) | no | no |
| `Member` + `Pro` | yes | yes | yes / yes / yes / yes | no / no / no |
| `Moderator` | yes | yes | yes* / yes / yes / no | yes / no / no |
| `System Admin` | yes | yes | yes / yes / yes / yes | yes / no / no |
| `Developer` | yes | yes | yes / yes / yes / yes | no / no / no |
| `Support Dispatch` | yes | yes | no* / yes / yes / yes | no / no / no |
| `Beta Coordinator` | yes | yes | yes / yes / yes / yes | no / no / no |
| `Operations Director` | yes | yes | yes / yes / yes / yes | yes / yes / yes (server admin role) |
| `OPS CONTROL` (bot) | yes | yes | yes / yes / yes / yes | yes / yes / yes (server admin role) |

\* `Moderator` has no global Create Public Threads bit; `Support Dispatch` has
no global Attach Files bit. These are the same values they have in the rest of
the server; the Pro category does not add or remove any of their role rights.
