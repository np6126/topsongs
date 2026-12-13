<div align="center">

<img src="docs/topsongs-logo.svg" alt="topsongs" width="420">

# topsongs

### Per-artist "greatest hits" playlists for your Jellyfin or Navidrome library — built automatically, personalized per user, and refreshed on every scheduled run.

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

</div>

A music library on [Jellyfin](https://jellyfin.org) or [Navidrome](https://www.navidrome.org) knows your artists but has no "best of this artist" playlists, and neither server will generate them for you. `topsongs` fills that gap. For every artist you own enough tracks of, it builds a playlist named after the artist and ordered by the artist's popularity on Deezer or ListenBrainz, then nudges that order toward what each user actually plays. It runs unattended on a nightly schedule; each run re-reads your library and refreshes every playlist to match — no manual curation, no playlist housekeeping.

> [!IMPORTANT]
> **Upgrading from 0.3 or earlier?** topsongs no longer uses Last.fm: Last.fm's API stopped answering free API keys on 2026-12-01. Top tracks now come from Deezer (no key) or ListenBrainz (free token), discographies from MusicBrainz (no key). Remove `LASTFM_API_KEY` from your `.env`; see [What happened to Last.fm](#what-happened-to-lastfm).

## Highlights

- **Non-destructive.** `topsongs` only works on playlists: it creates, tags and deletes its own, and renames them only when you prune. It never downloads music or changes tracks, their metadata, files, or albums — your library is left exactly as it was.
- **Jellyfin or Navidrome.** One setting, `LIBRARY_BACKEND`, picks the music server; every feature works on both.
- **Scoped, predictable cleanup.** It marks every playlist it creates with a tag and only ever replaces or deletes tagged ones. Everything else on the server — including playlists you made by hand, even under the same name — is invisible to it.
- **Safe to preview.** `DRY_RUN=true` runs a full planning pass and logs every action it would take, while writing nothing to the music server.
- **Failure isolation.** One artist's failure does not abort the rest of the run, and the failed artist's existing playlist is kept — a transient hiccup of a music service never costs you data.
- **No paid accounts.** Top tracks come from Deezer, which needs no account at all; a free ListenBrainz token makes the ranking better. Discographies come from MusicBrainz.
- **Personalized per user.** Each user gets their own playlists, reordered by their own play counts and favorites — not one shared ranking.
- **Conservative matching.** Track titles are matched exactly first, then by a normalized form (lowercased, accent-folded, remaster/live/feat. tags stripped). It is deliberately not fuzzy, so it does not invent matches — and it is not a recommendation engine.
- **Container-first, self-hostable.** Ships as a Docker image with a Compose example and a nightly cron. It is also a plain Python CLI for development and one-off runs.
- **Concert prep.** On request, [live playlists](#live-playlists) turn a concert's setlist from setlist.fm, or a mix of an artist's last concerts, into a playlist from your library — most-played songs first.
- **Web dashboard.** An optional built-in UI drives every action — trigger a run with a live log stream, put together live playlists, run the missing-songs report, and preview/execute purge and prune — alongside the nightly cron in the same container.

---

## Quick start

You need a music library on Jellyfin (10.9 or newer, with an API key) or Navidrome (tested with 0.65, set up as described in [Navidrome](#navidrome)); a ListenBrainz token is optional. [Creating the API keys](#creating-api-keys) is covered below.

The recommended setup is Docker Compose from the `appdata/` directory:

```bash
cd appdata
cp .env.example .env
# edit .env — set JELLYFIN_URL and JELLYFIN_API_KEY, or LIBRARY_BACKEND=navidrome with
# NAVIDROME_URL and NAVIDROME_ADMIN_USER; optionally LISTENBRAINZ_TOKEN
docker compose up -d --build
```

The container stays running and starts cron in the foreground. It runs on `CRON_SCHEDULE` (daily at 03:00 by default). To trigger a run immediately at startup, set `RUN_ON_STARTUP=true`.

To run a refresh now, without waiting for cron:

```bash
./run-topsongs
```

To watch the logs:

```bash
docker compose logs -f app
```

> [!TIP]
> Want to see what a run would do before it touches your playlists? Run `./run-topsongs --dry-run` — every planned action is logged and nothing is written. Set `DRY_RUN=true` in `.env` to make that the default for every run.

## Web dashboard

<div align="center">
<img src="docs/screenshot-dashboard.png" alt="topsongs dashboard: last run, counts and next schedule at a glance" width="49%">
&nbsp;
<img src="docs/screenshot-missing.png" alt="missing-songs report with per-album coverage bars" width="49%">
<br>
<sub><em>The dashboard (left) and the missing-songs report (right).</em></sub>
</div>

The container also serves a web dashboard on port `8080` (the `appdata/docker-compose.yml` example publishes it). Open `http://<host>:8080` and you get every topsongs action in one place:

- **Dashboard** — the last run's status and counts, the next scheduled run, the run-lock state, the tag that marks the playlists, and whether the music server is reachable, at a glance.
- **Run** — trigger a playlist refresh (with an optional dry run) and watch the logs stream live; it is the same job cron runs nightly, and the run lock still prevents overlap.
- **Missing** — the [missing-songs gap report](#finding-missing-songs) rendered with per-album coverage bars.
- **Live** — put together a [live playlist](#live-playlists): pick concerts with autocompleted filters, preview the song order, then create it for one, several or all users, or as one public playlist. Shown when `SETLISTFM_API_KEY` is set.
- **Purge** and **Prune** — preview exactly what would be deleted, then execute behind a confirmation.
- **Config** — the effective settings of the running container (secrets are redacted).

It runs as a small FastAPI app started by the `topsongs-web` console script, in the same container as cron. The dashboard is unauthenticated by default, which is fine behind a reverse proxy or on a trusted network; set `TOPSONGS_WEB_TOKEN` to require that token (sent as a bearer token) on every API call. `TOPSONGS_WEB_HOST` and `TOPSONGS_WEB_PORT` change the bind address and port. The dashboard speaks English or German, following `TOPSONGS_LANGUAGE`.

> [!WARNING]
> The dashboard can delete playlists (purge/prune), create live playlists and trigger runs. Do not expose port `8080` to an untrusted network without setting `TOPSONGS_WEB_TOKEN` or putting an authenticating proxy in front of it.

For local development, install the web extra and launch it directly:

```bash
pip install -e '.[web]'
topsongs-web   # serves on 0.0.0.0:8080
```

## What happened to Last.fm

Up to version 0.3.1, topsongs ranked the top tracks by Last.fm and took the discographies for the missing-songs report from Last.fm as well. Since 2026-12-01 Last.fm's API answers read requests only for API keys of paying Pro accounts. With a free key every request fails, so every run failed for every artist and the playlists stopped changing.

Version 0.4.0 drops Last.fm completely, for sources that cost nothing:

| What | Until 0.3.1 | Since 0.4.0 |
| --- | --- | --- |
| Top tracks | Last.fm (`LASTFM_API_KEY` required) | Deezer (no key), or ListenBrainz with a free `LISTENBRAINZ_TOKEN` |
| Discographies for `topsongs-missing` | Last.fm album search, studio albums guessed from titles | MusicBrainz (no key), release types as MusicBrainz records them |

To upgrade, remove `LASTFM_API_KEY` from `.env` (a leftover value is ignored) and optionally set `LISTENBRAINZ_TOKEN`. The playlists keep their names and tags; the next run reorders them by the new source. Cached Last.fm discographies are not reused, so the first missing-songs report fetches everything from MusicBrainz again, which takes a while for a large library.

## Where the top tracks come from

`topsongs` needs no paid account. Without configuration it ranks every artist by its top tracks on [Deezer](https://www.deezer.com), which needs no key at all. Deezer's list follows current streams, so recent singles can rank above long-standing classics, and it holds at most 100 songs per artist.

With a free [ListenBrainz](https://listenbrainz.org) token in `LISTENBRAINZ_TOKEN`, ListenBrainz ranks the songs instead: its counts are all-time listens and cover far more of a library. It looks artists up by the MusicBrainz id the music server has for them. Where it knows an artist too little — no MusicBrainz id, no data, an id that turns out to belong to a namesake, or fewer than half of the artist's songs in your library matched — Deezer stands in for that artist, if it matches more. The two lists are never mixed: each playlist follows one source, which the run log and `last_run.txt` name.

Deezer finds an artist through the link MusicBrainz keeps to its Deezer page, or else by a search that must return exactly the artist's name; the links are kept in `STATE_DIR/deezer_artist_ids.json` for 90 days.

## Personalized ranking

Playlists are built per user, so `topsongs` does not simply copy the provider's order. It also reads each user's own play counts and favorites from the music server and lets them reorder the list, so songs a user actually listens to move higher.

`PERSONALIZATION_WEIGHT` controls how strongly personal listening counts:

| Value | Behavior |
| :---: | --- |
| `0.0` | The provider's order, apart from the [new-release bonus](#new-releases). |
| `0.6` (default) | Personal taste leads; the provider decides where the user has little listening history. |
| `1.0` | Order driven almost entirely by the user's own play counts and favorites. |

When `APPEND_UNMATCHED_SONGS` is enabled and `PERSONALIZATION_WEIGHT` is above `0.0`, the appended local tracks are ordered by play count as well.

Skips do not count. Navidrome counts a play only once a client scrobbles it, after half the song or four minutes, so skips never reach its play counts. Jellyfin raises a track's play count the moment playback starts, so a track skipped after two seconds gains a play. `topsongs` therefore reads Jellyfin's activity log, which records when each playback started and ended, and subtracts every playback that ended within 30 seconds. If the activity log cannot be read, the run uses the plain play counts and logs a warning. Skips that are no longer in the log, because the log was cleared or the track was moved or renamed since, stay counted.

### New releases

ListenBrainz's top tracks and the server's play counts are both all-time totals, so a new album ranks low just because it has had little time to collect plays. `RECENCY_BONUS` adds a score bonus to a track released this year. The bonus fades to 2/3 for last year's releases and 1/3 for the year before, and older tracks get nothing. The release year is the track's year tag; tracks without one get no bonus. Unset, empty or `0` means no bonus; `appdata/.env.example` sets `0.3`.

The bonus is on the same 0–1 scale as the blended score above. With `0.3`, the strongest tracks of a brand-new album reach the upper part of the playlist while the established hits stay on top. The bonus does not reach local tracks that the provider does not list, which stay in the appended block. Remastered reissues tagged with the reissue year are boosted like new releases.

## Configuration

All configuration is environment variables, loaded from `appdata/.env`. Copy `.env.example` to `.env` as shown in [Quick start](#quick-start), then edit it for your setup.

Example values:

```env
LIBRARY_BACKEND=jellyfin
JELLYFIN_URL=http://jellyfin:8096
JELLYFIN_API_KEY=replace_me
LISTENBRAINZ_TOKEN=
MIN_TRACKS_PER_ARTIST=10
MIN_TRACK_DURATION_SECONDS=60
STATE_DIR=./state
LOG_LEVEL=INFO
TOPSONGS_LANGUAGE=en
REQUEST_TIMEOUT_SECONDS=20
REQUEST_MAX_RETRIES=2
RETRY_BACKOFF_SECONDS=1.0
RUN_CONCURRENCY=1
MIN_REQUEST_INTERVAL=0
MAX_PROVIDER_TRACKS=200
PERSONALIZATION_WEIGHT=0.6
RECENCY_BONUS=0.3
APPEND_UNMATCHED_SONGS=true
DRY_RUN=false
ARTIST_ALLOWLIST=
ARTIST_DENYLIST=
USER_ALLOWLIST=
USER_DENYLIST=
LIBRARY_PATH_ALLOWLIST=
LIBRARY_PATH_DENYLIST=
PROJECT_ROOT=..
CRON_SCHEDULE=0 3 * * *
RUN_ON_STARTUP=false
SETLISTFM_API_KEY=
LIVE_PLAYLIST_PREFIX="Live - "
TOPSONGS_WEB_HOST=0.0.0.0
TOPSONGS_WEB_PORT=8080
TOPSONGS_WEB_TOKEN=
```

With Jellyfin, `JELLYFIN_URL` and `JELLYFIN_API_KEY` are required; with Navidrome, `NAVIDROME_URL` and `NAVIDROME_ADMIN_USER` (see [Navidrome](#navidrome)). Everything else has a working default.

Characters invalid in filenames (`/ \ : * ? " < > |`) are replaced with `_` in the artist part of a playlist name, so `AC/DC` becomes `AC_DC`.

### Full configuration reference

| Variable | Required | Default | Purpose |
| --- | :---: | --- | --- |
| `LIBRARY_BACKEND` | no | `jellyfin` | The music server: `jellyfin` or `navidrome`. |
| `JELLYFIN_URL` | for Jellyfin | none | Base URL for the Jellyfin server, for example `http://jellyfin:8096`. |
| `JELLYFIN_API_KEY` | for Jellyfin | none | Jellyfin API key used to read users, items and the activity log, and to create/delete playlists. |
| `NAVIDROME_URL` | for Navidrome | none | Base URL for the Navidrome server, for example `http://navidrome:4533`. Must reach Navidrome from a trusted source; see [Navidrome](#navidrome). |
| `NAVIDROME_ADMIN_USER` | for Navidrome | none | A Navidrome admin. topsongs lists the users and deletes playlists as this user. |
| `LISTENBRAINZ_TOKEN` | no | empty | ListenBrainz user token. Set, ListenBrainz ranks the top tracks and Deezer stands in where it knows an artist too little; empty, Deezer alone. See [Where the top tracks come from](#where-the-top-tracks-come-from). |
| `MUSICBRAINZ_CONTACT` | no | project URL | Contact (URL or e-mail address) sent in the User-Agent to MusicBrainz, which asks every application for one. |
| `MIN_TRACKS_PER_ARTIST` | no | `10` | Artists must have more local tracks than this value to be processed. |
| `MIN_TRACK_DURATION_SECONDS` | no | `60` | Local tracks shorter than this are excluded from matching and playlists. Set to `0` to disable duration filtering. |
| `STATE_DIR` | no | `./state` | Directory for runtime files such as `last_run.txt` and the lockfile, relative to the working directory. |
| `LOG_LEVEL` | no | `INFO` | Python logging level. Raise to `DEBUG` for per-request and per-track detail. |
| `TOPSONGS_LANGUAGE` | no | `en` | Language of the command-line output and `--help`, the dashboard, and the description of new live playlists: `en` or `de`. Logs and `last_run.txt` stay English. |
| `REQUEST_TIMEOUT_SECONDS` | no | `20` | HTTP timeout for the music server, Deezer, ListenBrainz, MusicBrainz and setlist.fm requests. |
| `REQUEST_MAX_RETRIES` | no | `2` | Retry count for retryable network and server errors. |
| `RETRY_BACKOFF_SECONDS` | no | `1.0` | Base delay between retries. A server's `Retry-After` header, up to 10 seconds, takes precedence. |
| `RUN_CONCURRENCY` | no | `1` | Number of artists planned in parallel per user. `1` keeps the sequential behavior; higher values process more artists at once, which can shorten a run when provider fetches dominate. Clamped to `1`–`16`. |
| `MIN_REQUEST_INTERVAL` | no | `0` | Minimum seconds between Deezer and between ListenBrainz requests, enforced across all threads. Deezer requests are always at least 0.1 s apart and MusicBrainz requests 1.2 s; raise it if a provider keeps refusing requests under concurrency. |
| `MAX_PROVIDER_TRACKS` | no | `200` | Maximum top tracks to fetch and consider per artist. Deezer lists at most 100. |
| `PERSONALIZATION_WEIGHT` | no | `0.6` | How much each user's own listening reorders a playlist, from `0.0` (the provider's order) to `1.0` (purely personal). Clamped to `0.0`–`1.0`. See [Personalized ranking](#personalized-ranking). |
| `RECENCY_BONUS` | no | empty | Score bonus for recent releases, fading out over three years; `0.3` is a good start. Empty, `0` or `0.0` means no bonus. Clamped to `0.0`–`1.0`. See [New releases](#new-releases). |
| `PLAYLIST_NAME_PREFIX` | no | empty | Optional prefix for the playlist names, for example `Top Songs - ` for `Top Songs - Powerwolf`. Only shapes the names; the tag marks the playlists. See [How topsongs recognizes its playlists](#how-topsongs-recognizes-its-playlists). |
| `PLAYLIST_MANAGED_TAG` | no | `topsongs` | The tag `topsongs` applies to every playlist it creates and recognizes them by. Must not be `topsongs-live`, the tag of the live playlists. |
| `APPEND_UNMATCHED_SONGS` | no | `true` | Whether local tracks missing from the provider top list are appended to the end of generated playlists, one entry per song. Set to `false` to keep playlists limited to provider matches. |
| `DRY_RUN` | no | `false` | Set to `true` to simulate a run without creating or deleting any playlists. All planned actions are logged but no changes are written to the music server. |
| `ARTIST_ALLOWLIST` | no | empty | Comma-separated artist names to include. Empty means all artists. |
| `ARTIST_DENYLIST` | no | empty | Comma-separated artist names to exclude. |
| `USER_ALLOWLIST` | no | empty | Comma-separated user names to include. Empty means all enabled users. |
| `USER_DENYLIST` | no | empty | Comma-separated user names to exclude. |
| `LIBRARY_PATH_ALLOWLIST` | no | empty | Comma-separated track path prefixes to include, for example `/music` (Jellyfin) or `Rock/` (Navidrome, relative to the music folder). |
| `LIBRARY_PATH_DENYLIST` | no | empty | Comma-separated track path prefixes to exclude. |
| `PROJECT_ROOT` | no | `..` | Docker build context used by `appdata/docker-compose.yml`. |
| `CRON_SCHEDULE` | no | `0 3 * * *` | Cron expression for scheduled container runs. The default runs daily at 03:00 in the container's local timezone. |
| `RUN_ON_STARTUP` | no | `false` | Set to `true` to run once when the container starts. |
| `TOPSONGS_WEB_HOST` | no | `0.0.0.0` | Bind address for the [web dashboard](#web-dashboard). |
| `TOPSONGS_WEB_PORT` | no | `8080` | Port for the web dashboard. |
| `TOPSONGS_WEB_TOKEN` | no | empty | When set, every dashboard API call must send this value as a bearer token. Empty leaves the dashboard open. |
| `SETLISTFM_API_KEY` | no | empty | setlist.fm API key for [live playlists](#live-playlists). Empty turns the feature off. |
| `LIVE_PLAYLIST_PREFIX` | no | `Live - ` | Prefix of the live playlists' names. Only shapes the names; the `topsongs-live` tag marks them. |

### Navidrome

Navidrome returns play counts and favorites only for the user who asks, and has no API keys. topsongs therefore talks to Navidrome as a trusted reverse proxy and names the user in the `Remote-User` header ([external authentication](https://www.navidrome.org/docs/usage/integration/authentication/)). Requests that belong to no user go out as `NAVIDROME_ADMIN_USER`.

```env
LIBRARY_BACKEND=navidrome
NAVIDROME_URL=http://navidrome:4533
NAVIDROME_ADMIN_USER=admin
```

On the Navidrome side, set `ND_EXTAUTH_TRUSTEDSOURCES` to the network topsongs connects from, and only to that: whoever can send requests from there can act as any user. With Docker, put Navidrome and topsongs on a network of their own with a fixed subnet that your reverse proxy is not on, and trust that subnet:

```yaml
networks:
  topsongs:
    internal: true
    ipam:
      config:
        - subnet: 10.99.0.0/24   # ND_EXTAUTH_TRUSTEDSOURCES=10.99.0.0/24
```

Differences from Jellyfin:

- Navidrome counts a play only once a client scrobbles it, after half the song or four minutes, so skips never count and need no correction.
- Favorites are Navidrome's starred songs.
- Navidrome playlists have no tags. topsongs writes its tags as hashtags on the last line of the playlist comment, for example `#topsongs`. Leave that line in place, or the next run no longer recognizes the playlist.
- Track paths are relative to the music folder (`Artist/Album/01 - Song.mp3`), which matters for `LIBRARY_PATH_ALLOWLIST` and `LIBRARY_PATH_DENYLIST`.

### How topsongs recognizes its playlists

Every playlist a run creates gets a tag, `PLAYLIST_MANAGED_TAG` (default `topsongs`): a Jellyfin tag, or in Navidrome a hashtag on the last line of the playlist comment. That tag, not the name, marks a playlist as managed: only tagged playlists are refreshed and eligible for cleanup, so a hand-made playlist that happens to share an artist name is left untouched. Live playlists carry their own tag, `topsongs-live`, and runs, purge and prune never touch them.

Playlist names are bare by default, just the artist like `Powerwolf`. `PLAYLIST_NAME_PREFIX` adds a prefix to every name:

```env
PLAYLIST_NAME_PREFIX="Top Songs - "
```

> [!NOTE]
> Versions before tags recognized the playlists by the `Top Songs - ` prefix alone. On upgrading, a user who has no tagged playlist yet gets their untagged playlists with the prefix (`PLAYLIST_NAME_PREFIX`, or `Top Songs - ` when unset) tagged once on the next run, so none are left behind. With the prefix unset, those playlists are then replaced by bare-named ones; set `PLAYLIST_NAME_PREFIX="Top Songs - "` to keep the old names.

### Allow and deny filters

Each of artist, user, and library-path has an allowlist and a denylist. Name matching is normalized; library-path matching compares against the start of each track's path as the music server reports it. An empty allowlist or denylist is valid and means "no filter".

```env
ARTIST_ALLOWLIST=Powerwolf,Nightwish
ARTIST_DENYLIST=Various Artists,Soundtrack
USER_ALLOWLIST=alice,bob
USER_DENYLIST=guest
LIBRARY_PATH_ALLOWLIST=/music
LIBRARY_PATH_DENYLIST=/music/podcasts,/music/audiobooks
```

### Creating API keys

- **Jellyfin:** sign in as an administrator, open the Jellyfin dashboard, then go to `Advanced` > `API Keys` and create a new key for `topsongs`.
- **Navidrome** needs no key: topsongs signs in through external authentication, see [Navidrome](#navidrome).
- **ListenBrainz** (optional): create a free account at [listenbrainz.org](https://listenbrainz.org), open `Settings` > `User token` and copy the token into `LISTENBRAINZ_TOKEN`.
- **Deezer and MusicBrainz** need no key.
- **setlist.fm** (optional, for [live playlists](#live-playlists)): sign in at setlist.fm, open the [API settings](https://www.setlist.fm/settings/api), apply for a key for non-commercial use and copy it into `SETLISTFM_API_KEY`.

### Updating a Compose deployment

`appdata/restart.py` pulls the latest code from git, rebuilds the image, and restarts the Compose container in one step. Run it from the `appdata/` directory:

```bash
cd appdata
python3 restart.py
```

## Finding missing songs

`topsongs-missing` is a companion gap report: it shows which tracks of an artist are absent from your library, grouped by album, as a structured colored console report. It compares the local library against the artist's MusicBrainz discography.

Check a single artist:

```bash
topsongs-missing "Metallica"
```

Check every artist in the library:

```bash
topsongs-missing
```

In a Docker Compose deployment, run it inside the container with the `appdata/topsongs-missing` wrapper, which forwards all arguments:

```bash
cd appdata
./topsongs-missing "Metallica"
```

| Option | Purpose |
| --- | --- |
| `--user <name>` | User whose library is inspected. Defaults to the first enabled user. |
| `--all-types` | Also include compilations and live albums. They are excluded by default; studio albums and EPs are always shown. |
| `--no-cache` | Ignore the cached discography and fetch fresh data from MusicBrainz. |

`topsongs-missing` reuses the music server settings, `MUSICBRAINZ_CONTACT`, and the allowlist/denylist settings from the same configuration. A few specifics:

- The artist is looked up by the MusicBrainz id the music server has for it. An id whose MusicBrainz name and aliases do not match the artist is reported (Jellyfin sometimes picks a namesake's id, and tags can be wrong); fix the id in Jellyfin's metadata or in the files' tags then. An artist without an id is searched for by its exact name or alias; if MusicBrainz knows several artists of that name, the report asks for the id instead of guessing.
- Studio albums and EPs are the release groups without a secondary type (compilation, live, remix, demo, soundtrack, ...); MusicBrainz records the type, so nothing is guessed from titles. Albums are listed by release year.
- Of an album's editions, the tracklist most of them share counts, without video media or video tracks: a localized pressing, a bonus-track edition or a bonus DVD does not inflate the gap.
- MusicBrainz keeps labels of concept albums in track titles ("Chapter IV: In a Fullmoon Procession"); a track you own on the same album without the label counts as owned.
- MusicBrainz's crowd-sourced data sometimes contains misspelled duplicates, so a track that differs from one you own by a single-character typo is still counted as owned. This typo tolerance applies only to the gap report, not to playlist generation.
- MusicBrainz allows one request a second and needs one per album, so the first report over a large library takes a while (roughly 10 to 60 seconds per artist). Fetched discographies are cached on disk under `STATE_DIR/discography_cache/` for 90 days.

## Live playlists

Preparing for a concert? `topsongs-live` turns setlists from [setlist.fm](https://www.setlist.fm) into a playlist from your library: one concert in its running order, or a mix of the artist's last concerts (up to 20). Live playlists are made only on request, never by the nightly run. Nothing here replaces or deletes a playlist; a name that already exists gets a counter, like `Live - Metallica - Arena, Köln (2026-10-12) (2)`.

A mix counts at how many of the chosen concerts each song was played and puts the most-played songs first; songs played equally often follow their typical place in the show. Songs played at fewer than `--min-share` percent of the concerts (default 50) are left out and listed separately. A new tour may only have a few relevant shows, so the mix is built from exactly the concerts you choose.

```bash
topsongs-live "Metallica" --list                           # the last 20 concerts, numbered
topsongs-live "Metallica"                                  # the newest concert with a setlist
topsongs-live "Metallica" --last 5 --per-venue             # mix of the last 5 venues
topsongs-live "Metallica" --tour "M72 World Tour" --last 10 --min-share 66
topsongs-live "Metallica" --city Berlin --last 2
topsongs-live "Metallica" --pick 1,3,4 --dry-run           # concerts by their --list number
topsongs-live --setlist https://www.setlist.fm/setlist/metallica/2026/olympiastadion-berlin-germany-3bd6c4f8.html
```

| Option | Purpose |
| --- | --- |
| `--list` / `--last N` / `--pick N,N` / `--setlist ID\|URL` | Show the concerts, mix the last N with a setlist, choose them by number, or name a setlist by its id or link. |
| `--tour`, `--year`, `--venue`, `--city`, `--country` | Search setlist.fm for concerts matching these filters instead of taking the newest. |
| `--per-venue` | With `--last`: count only the newest night when an artist played one venue several times, e.g. a residency. |
| `--min-share %` | Mix: a song must have been played at this share of the concerts (default 50). |
| `--name NAME` | Own playlist name instead of the suggested one; `LIVE_PLAYLIST_PREFIX` is kept in front. |
| `--user USER` | User the playlist is made for. Repeat it or separate names with commas for several; each gets their own copy, matched against their library. Defaults to the first enabled user. |
| `--all-users` | A copy for every enabled user that `USER_ALLOWLIST` and `USER_DENYLIST` let through. |
| `--public` | One playlist every user sees, owned by `--user` or the first enabled user. Not with several users or `--all-users`. |
| `--mbid MBID` | The artist's MusicBrainz id, when setlist.fm does not know the name unambiguously. Usually taken from the library's tags. |
| `--dry-run` / `--yes` | Only show the preview, or create without asking. |

The dashboard's **Live** view does the same with a form: the artist field suggests library artists by the start of their name, the filters autocomplete from the artist's last concerts, and the preview updates as you pick concerts and the minimum share. Below the preview you pick the users, or switch on *public* for one playlist everyone sees; the browser remembers the users you picked last.

<div align="center">
<img src="docs/screenshot-live.png" alt="Live view: concerts from setlist.fm, a mix preview with play counts and library matches, and the users to create the playlist for" width="80%">
<br>
<sub><em>A mix of three concerts, one per venue: songs played at most of them come first.</em></sub>
</div>

The artist must be in the library; its songs are matched against the user's tracks the same way the nightly run matches the provider's, and songs missing from the library are listed but skipped. Each playlist's description links the setlist.fm pages it was built from. setlist.fm allows about two requests a second and 1,440 a day for a standard key; `topsongs` spaces its requests half a second apart and keeps answers for ten minutes, as the setlist.fm API terms only allow short-term caching.

In a Docker Compose deployment, run it inside the container with the `appdata/topsongs-live` wrapper, which forwards all arguments.

## Bulk playlist cleanup

A normal run already deletes the managed playlists that no longer apply. Two companion commands handle the larger, manual cleanups — both act across **all** users, both print a plan first, and both ask for confirmation unless `--yes` is given (or preview only with `--dry-run`). The same actions are available in the [web dashboard](#web-dashboard).

**`topsongs-purge`** deletes every playlist of the nightly run, recognized by the `PLAYLIST_MANAGED_TAG` tag — or, with `--prefix`, every playlist whose name starts with that prefix. It refuses an empty prefix, which would match every playlist. Live playlists are never deleted. Use it to remove all `topsongs`-created playlists at once.

```bash
topsongs-purge --dry-run
topsongs-purge --prefix "Top Songs - " --yes
```

**`topsongs-prune`** is the inverse: it keeps a named allowlist and deletes everything else. `--keep` is required (an empty allowlist would wipe every playlist) and takes repeated or comma-separated names. Kept playlists can optionally be renamed with `--rename-prefix`; matching ignores that prefix, so re-runs are idempotent. Live playlists are always kept and listed as protected.

```bash
topsongs-prune --keep Alice --keep Bob --dry-run
topsongs-prune --keep Alice,Bob --rename-prefix _ --yes
```

In a Docker Compose deployment, run them inside the container with the `appdata/topsongs-purge` and `appdata/topsongs-prune` wrappers, which forward all arguments.

## Local development

`topsongs` is container-first, but it is also a plain Python CLI. Local runs need Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

`topsongs` reads its configuration from `appdata/.env`. Create it first (see [Configuration](#configuration)), then run a refresh:

```bash
topsongs
```

Run tests and lint checks:

```bash
pytest
ruff check .
```

Build the Docker image from the repository root:

```bash
docker build -t topsongs:dev .
```

The console entry points are `topsongs` (also `run-topsongs`) for a playlist run, `topsongs-missing` for the [gap report](#finding-missing-songs), `topsongs-live` for [live playlists](#live-playlists), `topsongs-purge` and `topsongs-prune` for [bulk cleanup](#bulk-playlist-cleanup), and `topsongs-web` for the [web dashboard](#web-dashboard).

## Runtime files and logs

Docker Compose mounts `appdata/state` to `/app/state`. The state directory holds the run summary, the lockfile, the `topsongs-missing` discography cache, and the library's artist names for the dashboard's autocomplete (`artists_cache.json`, refreshed hourly).

**Run summary.** Each playlist run writes a compact summary to `STATE_DIR/last_run.txt` with start and finish times, user/artist/playlist/failure counts, and two local-track counts: `unmatched_local_track_count` (tracks the provider's top list does not cover) and `duplicate_local_track_count` (tracks dropped because an identically-titled copy is already included; distinct editions such as live or remaster versions are kept as their own entries).

**Lockfile.** A lockfile in `STATE_DIR` prevents overlapping runs; a second run exits cleanly. Locks older than two hours are cleared automatically.

**Logs.** At the default `INFO` level, container logs carry one `event=…` summary line per user, artist, and applied playlist. Set `LOG_LEVEL=DEBUG` to also log every HTTP request and the full ordered track list of each playlist.

## Security and privacy

API keys are stored in a plain `.env` file.

> [!WARNING]
> Do not publish real `.env` files, state directories, or container logs without reviewing them first.

Sensitive or private data may appear in:

- `JELLYFIN_API_KEY`, `LISTENBRAINZ_TOKEN` and `SETLISTFM_API_KEY`
- user names and user IDs of the music server
- private music server URLs or hostnames
- artist, track, album, and playlist names from your library
- item IDs in debug or error output

With Navidrome, anyone who can send requests from the network in `ND_EXTAUTH_TRUSTEDSOURCES` can act as any Navidrome user. Keep that network to topsongs and Navidrome alone, as shown in [Navidrome](#navidrome).

> [!IMPORTANT]
> If an API key is accidentally published, revoke or rotate it before continuing to use the project publicly.

## License

`topsongs` is released under the [Apache-2.0](LICENSE) license. Current version: 0.4.0.
