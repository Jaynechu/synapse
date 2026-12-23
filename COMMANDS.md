# Synapse — Commands

> Shared registry from synapse_core. Channel-unique marked [tg]/[wx].

## Slash

- /clear (alias /new) — fresh session, keeps current model
- /stop — interrupt, keep sid
- /model — numbered menu from cc's own list: 1 newest Opus, 2 newest Fable, 3 newest Sonnet. A bare 1/2/3 as the very next message picks
- /model <1|2|3|claude-...> — swap model, keep sid; becomes the new default (survives restart). Full id passes through as is; any other argument shows the menu
- /info (alias /status, /usage) — model | effort | health / sid | uptime | ctx
- /help — render this file
- /thinking on|off — emit thinking block per turn
- /quote on|off — prepend quote block for cc quote tags
- /effort [low|medium|high|xhigh|max|auto] — set thinking-budget on next swap
- /voice cn|en — swap ack-string style. Persisted
- /cwd [N|<path>] — show/switch cwd + presets. Switch implies /clear. Persisted
- /resume [N|<sid>] — session picker, replay, cwd resolve, model restore
- /rewind <N> — truncate last N turns, respawn with --resume
- /regen — truncate + replay last user prompt
- /compact — [wx] cc protocol pipe. [tg] pending
- /diary [date] — fetch diary by date, inject as context
- /switch — [cc cli only] cross-channel session picker
- /tts off|on|auto — [tg] voice reply toggle
- /tl [hint] — record a timeline line now (marrow `tl` action=add)
- /tl- — silence this session: mute tl (action=add) nudge + stop self writes (dies with session)

## Bare commands (no /)

- mm- / mm+ — block/unblock session in marrow audit_log

## Cortex duty + circuit breaker (not bridge commands)

- cc cli slash surface only — the bridge does not mount them; `/ct-duty` sent here answers unknown.cmd.
- Stops cortex autonomous activity (fed rounds / auto wake). Bridge and normal chat unaffected.
- Persistent across restarts. State: `~/.config/marrow/breaker.json` ∪ `duty.json` (MAP.md §9.1).
- Duty: `/ct-duty cli|tg|off|all` (`cortex.ctl duty <mode>`) — that shell runs, the other is held; clears the breaker first.
- Breaker plumbing: `cortex.ctl pause|resume [--shell cli|tg]` (pause scopes merge), `cortex.ctl wake [--shell]` = clear + kick. Show: `cortex.ctl status`.
- Auto-trips after `[cortex.breaker].fuse_threshold` fuses within `window_hours` (marrow config.toml, or `mw config --resolved` for anything it leaves unset).

## Hold words

- 等 / 稍等 / 等等 / 先 — hold 10s instead of 5s before flush
- trailing ... / …… / 。。。/ ～ — same 10s hold
