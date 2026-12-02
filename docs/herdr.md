# herdr: the work window

[herdr](https://github.com/herdrdev/herdr) is a terminal multiplexer built for coding agents: a background
server keeps everything running when the terminal closes, and a sidebar shows each agent's state. Install it with
the package manager (v0.8.0 or newer).

herdr's words and mine differ. This setup uses mine:

| I say | herdr says |
| --- | --- |
| **space** | workspace |
| **window** | tab |
| **pane** | pane |

The left column (the Spaces and Agents lists, their dots and rows) is herdr's own, unconfigured. You make a space
yourself (`Cmd+N`, a blank terminal), name it (`Cmd+Ctrl+Shift+R`) and delete it (`Cmd+Ctrl+W`). A window holds one
Claude session (under `cy`: the session ends with its window, `cy -r NAME` brings it back) or whatever else you open
there.

## `tw`

Starts the herdr server if needed and Stella's session if she is not running, then attaches.

## Keys

`kc-keys` prints every binding grouped by component (panes, windows, spaces), read from the config files (`local/herdr.toml`). Alacritty turns each chord into an ESC string (`local/alacritty.toml`) that herdr reads as
an `alt+…` chord, so the chords from the tmux days carry over unchanged.

| What | Chord |
| --- | --- |
| Focus a pane | `Cmd+Shift+←↑↓→` |
| Move a pane | `Cmd+Ctrl+←↑↓→` |
| Split right / down | `Cmd+D` / `Cmd+Shift+D` |
| Zoom, rename, clear, search a pane | `Cmd+Shift+Enter`, `Cmd+R`, `Cmd+K`, `Cmd+F` |
| Resize a pane | `C-b` then an arrow |
| New window / close a pane (a window goes with its last pane; a session in it ends) / close the window | `Cmd+T` / `Cmd+W` / `Cmd+Shift+W` |
| Window 1–9 / previous / next | `Cmd+1…9` / `Cmd+Shift+[` / `Cmd+Shift+]` |
| Move a window left / right | `Cmd+Ctrl+[` / `]` |
| Rename the window | `Cmd+Shift+R` |
| **New space** | `Cmd+N` |
| **Go to the space above / below** | `Cmd+Shift+K` / `J` |
| **Move the space up / down** | `Cmd+Ctrl+K` / `J` |
| **Delete the space** (herdr asks first; it ends the sessions in its windows) | `Cmd+Ctrl+W` |
| **Rename the space** | `Cmd+Ctrl+Shift+R` (or `C-b` then `Shift+W`) |

The layers are the same for every component. `Cmd` does things (new, close, rename, split, zoom, clear, search, and
`Cmd+1…9` to jump to a window). `Cmd+Shift` goes to one: arrows for panes, `[` `]` for windows, `K` `J` for spaces
(up, down). `Cmd+Ctrl` moves it with the same keys. The renames follow the same order: `Cmd+R` a pane,
`Cmd+Shift+R` a window, `Cmd+Ctrl+Shift+R` a space. herdr has no action for moving a space, so
`Cmd+Ctrl+K` / `J` run `herdr-space move up|down` over its socket.
Missing in herdr: `Cmd+0` (last window), `Cmd+Shift+Space` (next layout), `Cmd+Shift+B` (the nested-tmux
off-switch). Detach with `C-b q` or `C-b d`: everything keeps running.

## `herdr-ro`: herdr, read-only, for a sandboxed session

A session's sandbox cannot reach herdr's socket, so Stella cannot run `herdr workspace list` herself. `herdr-ro`
(`bin/herdr-ro`, linked into `~/.local/bin` by `setup.sh`) runs only herdr's listings and refuses everything else
(close, rename, create, send, focus, `api`, `notification show`, anything unknown) with exit 2, before herdr runs.
Run bare, it prints every listing as one JSON object: `workspaces`, `agents`, and `tabs` and `panes` for each space.
`herdr-ro workspace list`, `tab list [--workspace ID]`, `pane list [--workspace ID]`, `agent list`, `config check`,
`--version` and each group's `--help` pass through unchanged. It never looks up `herdr` on `PATH`.

The sandbox's `exact_match` allows one exact command string, so this one line covers the bare form, which is all a
session needs. It is the machine owner's to add (Dashboard → Tools → Add, or the file), never a session's:

```
~/.local/bin/herdr-ro,exact_match,Read-only herdr for sandboxed sessions: bare herdr-ro prints every listing as JSON
```

Never make it a `contains_match`: that would let any command line containing the path run outside the sandbox.
Tests: `python3 -m unittest tests.test_herdr_ro`.
