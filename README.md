# Yellow Makes Games launcher

A small Windows app that installs, updates and starts our games, and updates itself.

Download `YMGLauncher.exe` from the [latest release](https://gitlab.yellowmakes.games/yellow-makes-games/launcher/-/releases/permalink/latest) and run it.

## How it works

- Games are listed in `games.json`. Each has an update source; the launcher asks it for the newest version and compares that with what is installed.
- Games install to `%LOCALAPPDATA%\YellowMakesGames\<game>\<version>\`, with `installed.json` naming the version in use.
- Every push to `main` is tagged with the next version and released as `YMGLauncher.exe` (see `.gitlab-ci.yml` and [Releasing](#releasing)). A running launcher that finds a newer release offers to update itself.

## Adding a game

Add an entry to `games.json`:

```json
{
  "id": "my-game",
  "name": "My Game",
  "exe": "MyGame.exe",
  "source": {"type": "gitlab_release", "project": "yellow-makes-games/my-game", "asset": "MyGame-windows-{version}.zip"}
}
```

The project is on our GitLab (`GITLAB_URL` in `core.py`), and the file is a link of its release, as `ci/gitlab_release.py publish` makes them in each game's CI (the files themselves are in the project's package registry). `{version}` stands for the release tag. The file can be a zip containing the exe, or the exe itself. For other hosts use `{"type": "manifest", "url": "..."}`, where the URL returns `{"version": "v1.2.3", "url": "<zip or exe>"}`.

### Small updates

Add `"manifest": "manifest-windows.json"` to a `gitlab_release` source and a release that links that file is installed from it instead of the zip. Only the files that changed are downloaded (Jumpy Shooty's releases make one: its `tools/release/split_content.py`). The manifest lists every file of the game's folder, and which release holds it under which name (the launcher downloads it from that version of the project's `builds` package):

```json
{"format": 1, "version": "v1.2.3", "files": [
  {"path": "packs/maps.pck", "size": 123, "sha256": "...", "release": "v1.2.0", "asset": "0123abcd-maps.pck"}
]}
```

- **Reused:** each file the installed version already has, with the same sha256, is hard-linked into the new version's folder, so it isn't copied or downloaded again. Every reused file is hashed first.
- **Downloaded:** everything else is downloaded and checked against its sha256.
- **The old zip:** a release without the manifest still installs from the zip.

For other hosts an entry can give a `"url"` instead of `"release"` and `"asset"`.

### Playtest channels

Only tags of the form `v1.2.3` count, unless the source sets `"tag_prefix"`: with `"tag_prefix": "pt-v"` the entry offers only `pt-v1.2.3` releases. Jumpy Shooty's `playtest` branch releases `pt-v…` tags, so **Jumpy Shooty Playtest** is a second entry with the same project: its own tab, installed to its own folder beside the normal game. Its `release` branch's `rel-v…` tags are in neither entry.

### Browser games

A game that is a website goes under `"tabs"`, as a page of links:

```json
{"name": "Civalia", "links": [{"label": "Play Civalia", "url": "https://civalia.yellowmakes.games", "window": true}]}
```

With `"window": true` the site opens in a window of its own (Edge's app mode: no tabs or address bar, its own taskbar entry); without it, or on a PC without Edge, it opens in the default browser. A tab with the same name as a game adds its links under that game's buttons. Any page can show its own picture with `"background": "file.png"` (960×540, shipped next to the exe).

### Games in private projects

Players click **Sign in with GitLab** (top right) and enter the code shown at gitlab.yellowmakes.games/oauth/device. The sign-in belongs to the **YMG Launcher** application on our GitLab, with only the `read_api` scope, so the launcher can read, never change, and only the projects the player's GitLab account can see. To download a private game's files the player needs at least the **Reporter** role on its project (Guests can see releases but not download from the package registry).

Set up the application once, then put its ID in `GITLAB_CLIENT_ID` in `core.py` (CI refuses to release a launcher without it):

1. GitLab, **Admin area → Applications → Add new application** (or the `yellow-makes-games` group's **Settings → Applications**).
2. Name `YMG Launcher`, redirect URI `http://localhost` (unused by the device flow), **Confidential** off, scope `read_api`.
3. Save, and copy the **Application ID**. It identifies the app; it is not a secret.

The sign-in is kept in `%LOCALAPPDATA%\YellowMakesGames\gitlab-sign-in.bin`, encrypted so only that Windows user can read it. A GitHub sign-in from an older launcher is deleted.

## Releasing

`.gitlab-ci.yml` runs on a Windows PC registered as a GitLab runner with the tag `ymg-windows` (PowerShell, Python 3.11+ on PATH). On every push to `main` it runs the tests, picks the version, builds the exe with PyInstaller and publishes it; merge requests run the tests. The PC has to be on for a release to happen: the job waits for it otherwise.

## Developing

```
python launcher.py        # run from source (shows "Launcher dev", never self-updates)
python -m unittest -v     # tests
```

Needs Python 3.11+ on Windows; no packages to install.
