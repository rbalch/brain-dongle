# M1 Slack: braindongle as a Slack bot app

Planned 2026-12-03. Replaces the M1 incoming webhook (`docs/specs/m1-collector.md`, *Decisions*)
with Ryan's own Slack app. Why: ADR-0003.

## Goal

Braindongle talks to Slack as Ryan's bot app, not through a webhook. `bdongle alert` posts its
lines to `#brain-dongle` with the bot token, and a small daemon, `bdongle slack serve`, holds a
Socket Mode connection open so Ryan can type `@brain-dongle status` in that channel and get the
same text `bdongle status` prints. Both Slack tokens live in one root-only TOML file. The webhook
code, config and Nix option are gone. This is the first step toward talking to the service through
Slack; anything beyond `status` and `help` is a later plan.

## Approach

```
/etc/bdongle/secrets.toml  (root, 0600; written by hand once; never in Nix, the store or a repo)
  slack_bot_token = "xoxb-…"     slack_app_token = "xapp-…"
        │ systemd LoadCredential=secrets:/etc/bdongle/secrets.toml
        ▼
bdongle-alert@  (oneshot, after ingest)      bdongle-slack  (always on, Restart=always)
  bdongle alert                                bdongle slack serve
    collect() → lines                            Socket Mode websocket out to Slack (no public URL)
    chat.postMessage(#brain-dongle)              app_mention in slack_channel from slack_allowed_users
                                                   "status" → status.render() in a thread reply
                                                   anything else → one-line help
                                                   anyone else / any other channel → ignored, logged
```

- **Secrets.** `src/brain_dongle/secrets.py` reads the secrets file from `$CREDENTIALS_DIRECTORY/<secrets_credential>`
  when `secrets_credential` is set (the systemd units), else from `secrets_file`. Keys are
  `slack_bot_token` and `slack_app_token`; unknown keys are an error. Values are never printed,
  logged or shown in a repr; errors name the key, never the value.
- **Slack client.** `src/brain_dongle/slack.py` wraps `slack_sdk.WebClient` (timeout 10 s). The API base URL
  is `https://slack.com/api/` unless `BDONGLE_SLACK_API_URL` is set (tests and Try its only point it
  at `tests/fakeslack.py`, a local fake). Errors become `SlackError` whose text is Slack's error code
  (`not_in_channel`, `invalid_auth`) or the exception type, never a token.
- **Socket Mode, not the HTTP Events API**: an outbound websocket, so brain-dongle needs no public URL,
  tunnel or signing secret. `slack_bolt.App` + `slack_bolt.adapter.socket_mode.SocketModeHandler`.
- **The mention handler is a plain function** (`reply_for(cfg, channel, user, text) -> str | None`),
  tested directly; the daemon only wires it to bolt.

### Config additions

```toml
# /etc/bdongle/config.toml (rendered by the NixOS module)
slack_channel = "C0123456789"          # #brain-dongle's ID
slack_allowed_users = ["U0123456789"]  # who the daemon answers
secrets_credential = "secrets"         # systemd units; or secrets_file = "/path" outside systemd
```

Removed: `slack_webhook_file`, `slack_webhook_credential`, Nix `slackWebhookFile`.
New Nix options: `secretsFile`, `slackChannel`, `slackAllowedUsers`.

### Looking at it

- `bdongle slack check`: `bot <name> (<user id>) in <team>; channel <C…>`. `--post TEXT` also posts and prints
  `posted to <C…> at <ts>`. Failures print `bdongle slack: <error code>` and exit 1.
- `bdongle alert --dry-run`: unchanged; the lines it would post.
- In Slack: `@brain-dongle status` in `#brain-dongle` → a thread reply with the status text.
- `journalctl -u bdongle-slack`: `connected`, one line per mention answered or ignored (user id and
  command word only, never message text or tokens).
- psql: `select sent_at, kind, delivered, message from alerts order by id desc limit 20;` (unchanged).

## Out of scope

DMs, slash commands, interactivity (buttons, modals), any command but `status` and `help`, a nightly
"all good" post (quiet nights stay silent), OAuth installs into other workspaces (client ID and secret
are unused), the HTTP Events API, a webhook fallback, sops/agenix, an LLM behind the bot.

## Decisions

- Braindongle uses Ryan's Slack bot app with Socket Mode, not an incoming webhook; the webhook path is
  removed (Ryan, 2026-12-03; ADR-0003; P-1203-braindongle-talks-to-slack-as-a-bot-app, pending).
- Alerts and replies go to `#brain-dongle`, a channel Ryan made with the app already invited (Ryan, 2026-12-03).
- A minimal daemon ships now, to prove two-way Slack while the app setup is fresh; it answers `status`
  only (Ryan, 2026-12-03).
- Quiet nights stay silent (Ryan, 2026-12-03; P-1203-slack-stays-silent-when-all-is-well, pending).
- Both tokens live in one root-only `/etc/bdongle/secrets.toml` with named keys, handed to units by
  `LoadCredential` (Ryan, 2026-12-03; P-1203-secrets-live-in-one-root-only-toml-file, pending). TOML,
  not YAML: the stdlib reads it and `config.toml` is TOML already.
- The daemon runs as ryan and holds the tokens while it runs, so any ryan process can read its
  credentials directory. Accepted: the jobs already carry ryan's full ssh (P-1202-collection-jobs-use-ryan-s-ssh-as-is).
- The daemon answers only `slack_allowed_users` in `slack_channel`; mention text is matched against
  fixed words, never run or passed on.
- Demo order: `slack check` with the real token first, then alerts, then the daemon
  (P-1202-show-real-data-on-this-box-first).

## Tasks

| Id | Title | Depends on | Try it after merge |
|---|---|---|---|
| SL-01 | `bdongle slack check`, the secrets file and the Slack client | — | `slack check --post hi` against the fake, then with the real token: a message in `#brain-dongle` |
| SL-02 | `bdongle alert` posts with the bot token; remove the webhook | SL-01 | `alert` on a broken night against the fake: one `chat.postMessage` with the lines; `nix flake check` |
| SL-03 | `bdongle slack serve` and the `bdongle-slack` NixOS service | SL-02 | the handler snippet answers `status`; `nix flake check` renders the service |

A straight chain: SL-02 and SL-03 both edit `nix/nixos-ingest.nix` and `nix/checks.nix`. Nothing is plumbing-only.

**Slack app setup (Ryan, before SL-01's real Try it):** bot scopes `chat:write`, `app_mentions:read`;
Socket Mode on; an app-level token with `connections:write`; event subscription `app_mention`; reinstall
to the workspace. Then:

    sudo install -d -m755 /etc/bdongle
    sudo install -m600 -o root -g root /dev/stdin /etc/bdongle/secrets.toml   # paste the two lines, Ctrl-D

Keep the originals in a password manager.

**After the epic lands (human-run, not tasks):** release PR develop → main. In `~/code/nixos` on brain-dongle:
drop `slackWebhookFile`; set `services.bdongle-ingest.secretsFile = "/etc/bdongle/secrets.toml"`,
`slackChannel = "C…"`, `slackAllowedUsers = [ "U…" ]`. Rebuild, run `bdongle slack check`, then
`@brain-dongle status` in the channel.

## Open questions

- Whether threads or top-level replies read better once more commands exist (Ryan, later plan).
- When talking to it grows past `status`: which commands, and whether an LLM sits behind them (Ryan, next Slack plan).

## Epic branch

`epic-m1-slack`, cut from `develop` after this spec PR merges.
