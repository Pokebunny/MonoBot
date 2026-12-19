# MonoBot replay uploader

Runs on a player's own computer, watches their StarCraft II replay folders and
sends each new monobattle replay to MonoBot's upload API. The bot does the
rest: it parses the game, keeps only monobattles (the old arcade map, or any
map played with the MonoBattle mod), skips remakes, ignores copies of a game
it already has (every player may run this), and records it on the right
ladder.

**Which ladder:** a game goes to BGH when at least 6 of its 8 players are
linked (`!link`) to members of the BGH server. Otherwise it goes to the
Monobattle server, which also collects every BGH game through
`counts_games_from`. A pub with a few BGH regulars in it therefore stays off
BGH, while a BGH game with one or two new, unlinked people still counts there.
(Config: `upload_api.default_guild_id`, plus `route_member_games_to` and
`route_min_members` on that community.)

## For players

### Windows: the app

1. Download [MonoBotUploader.exe](https://github.com/Pokebunny/MonoBot/releases/latest/download/MonoBotUploader.exe)
   and run it. It's unsigned, so Windows may say it "protected your PC":
   click **More info → Run anyway**.
2. In Discord, run `/uploadtoken`. Paste the setup code it sends you (it
   starts with `MB1-`) into the uploader's window. Leave "Also upload all my
   existing monobattle replays" ticked to send the games you already have.

That's it. It lives in the tray by the clock (under ^ if hidden), starts with
Windows, and updates itself. Its tray menu shows the last upload and has Open
log, Upload all my existing replays, Change setup code, Start with Windows,
Check for updates and Quit. It installs itself to
`%LOCALAPPDATA%\MonoBotUploader`, so the downloaded file can be deleted.

### Mac, or the plain script

Needs Python 3.10+ (python.org; on Windows tick "Add to PATH"). No packages.

1. In Discord, run `/uploadtoken`. The bot privately replies with a command
   containing your personal token.
2. Run that command in the folder you saved
   [monobot_uploader.py](https://raw.githubusercontent.com/Pokebunny/MonoBot/main/uploader/monobot_uploader.py) to:

   ```
   python monobot_uploader.py --server https://... --token ...
   ```

   The first run asks whether to upload all your existing replays too.

After that, `python monobot_uploader.py` is enough, since settings are saved to
`~/.monobot_uploader.json` (the app uses the same file, so switching keeps your
history). Leave it running while you play. Each upload logs what happened,
e.g. `stored on BGH as match #1520` or `already on Mono`.

- `--backfill-days 7` also sends the last week's games.
- It finds `Documents/StarCraft II/Accounts/*/*/Replays/Multiplayer` (OneDrive
  too) on Windows and the macOS equivalent. Pass `--folder <path>`
  (repeatable) for anything else.
- It logs to `~/.monobot_uploader.log` as well as the console.

### What gets sent

It decides by looking inside each replay (map name and team sizes, read in
well under a millisecond), not by file name: a MonoBattle mod game is named
after whichever melee map it was played on. It sends anything on the
Monobattle arcade map, and any 4v4 not marked as a Blizzard map (the mod
clears that mark even on a melee map), which the bot then confirms.
Everything else (1v1, co-op, ladder 4v4...) never leaves your computer and
logs as `skipped, not a monobattle (1v1 on ...)`. A replay it can't read is
sent anyway, so the bot decides.

Uploads count toward your Chronicler achievement. Once you have a token,
`/uploadtoken` just shows the download links; `/uploadtoken new` gives you a
new one and turns off the old one; `/uploadtoken revoke` turns it off.

## For admins

The API runs inside the bot. Turn it on in `config.json`:

```json
"upload_api": {
  "port": 8080,
  "public_url": "https://uploads.example.com",
  "default_guild_id": 662204879653044234
},
"guilds": {
  "662204879653044234": {
    "route_member_games_to": [1052625283288662016],
    "route_min_members": 6
  }
}
```

It listens on 127.0.0.1 only, so a TLS proxy has to face the internet:
see "Replay upload API" in `deploy/README.md`.

API: `GET /v1/me` checks a token. `POST /v1/replays` takes the raw replay as
the body, with `Authorization: Bearer <token>` and `X-Replay-Name: <URL-encoded
file name>`. It answers `{"status": "stored" | "duplicate" | "rejected" |
"failed", "server", "match", "reason"}`.

## Releasing the app

Bump `VERSION` in `monobot_uploader.py`, push to main, then push a tag
`uploader-v<VERSION>`. `.github/workflows/uploader-release.yml` builds the exe
on Windows (`build_app.py`, dependencies in `requirements-app.txt`) and
publishes it with its `.sha256`; installed apps check every 6 hours and swap
in a newer release whose hash matches. Test a build locally with
`MonoBotUploader.exe --portable`, which skips installing, autostart and
updates.
