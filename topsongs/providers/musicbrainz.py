"""MusicBrainz: artist lookups and discographies for the missing-songs report.

API reference: https://musicbrainz.org/doc/MusicBrainz_API — no key, but at
most one request per second and a User-Agent naming the application and a
contact. The server answers 503 when it is busy or the rate is exceeded, at
times several in a row, so those are retried with a growing wait.
"""
from __future__ import annotations

import logging
from collections import Counter

import httpx

from .. import __version__
from ..http import REQUEST_ERRORS, Throttle, send_with_retries
from ..models import Discography, DiscographyAlbum, JellyfinArtist
from ..normalize import normalize_name
from ..sanitize import sanitize_untrusted_text
from .base import ProviderError, ProviderNoDataError, same_artist_name

logger = logging.getLogger(__name__)

BASE_URL = "https://musicbrainz.org/ws/2"
DEFAULT_CONTACT = "https://github.com/np6126/topsongs"

# Media that hold video, not songs: a bonus DVD's clips are not missing tracks.
_VIDEO_FORMATS = {"VHS", "VCD", "SVCD", "UMD", "LaserDisc", "Betamax", "VHD", "CED"}
_VIDEO_FORMAT_PARTS = ("DVD", "Blu-ray")

_PAGE_SIZE = 100




class MusicBrainzClient:
    def __init__(
        self,
        contact: str = DEFAULT_CONTACT,
        timeout_seconds: float = 20.0,
        max_retries: int = 6,
        retry_backoff_seconds: float = 3.0,
        # One request a second is the limit; exactly 1.0 s apart, jitter makes
        # MusicBrainz refuse about every other one.
        min_request_interval: float = 1.2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._throttle = Throttle(min_request_interval)
        self._client = httpx.Client(
            timeout=timeout_seconds,
            headers={
                "User-Agent": f"topsongs/{__version__} ( {contact} )",
                "Accept": "application/json",
            },
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "MusicBrainzClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def get_artist(self, mbid: str, inc: str) -> dict:
        return self._get(f"/artist/{mbid}", {"inc": inc})

    def search_artists(self, name: str) -> list[dict]:
        """Artists whose name or alias is name (search results carry their aliases)."""
        quoted = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
        page = self._get("/artist", {"query": f"artist:{quoted} OR alias:{quoted}", "limit": "25"})
        return page.get("artists") or []

    def browse(
        self, entity: str, params: dict[str, str], all_pages: bool = True
    ) -> list[dict]:
        """Entries of a browse request (e.g. the release-groups of an artist).

        Page by page up to the total, or only the first page of 100.
        """
        entries: list[dict] = []
        while True:
            page = self._get(
                f"/{entity}", {**params, "limit": str(_PAGE_SIZE), "offset": str(len(entries))}
            )
            batch = page.get(f"{entity}s") or []
            entries.extend(batch)
            total = int(page.get(f"{entity}-count") or 0)
            if not all_pages or not batch or len(entries) >= total:
                return entries

    def _get(self, path: str, params: dict[str, str]) -> dict:
        def send() -> httpx.Response:
            self._throttle.wait()
            response = self._client.get(f"{BASE_URL}{path}", params={**params, "fmt": "json"})
            response.raise_for_status()
            return response

        try:
            response = send_with_retries(
                send,
                max_retries=self._max_retries,
                backoff_seconds=self._retry_backoff_seconds,
                log_context=f"provider=musicbrainz path={path}",
                retry_statuses=frozenset({429}),
            )
        except REQUEST_ERRORS as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status == 404:
                    raise ProviderNoDataError(f"musicbrainz: {path} not found") from exc
            raise ProviderError(f"musicbrainz: request failed: {exc}") from exc
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"musicbrainz: invalid JSON for {path}") from exc


def names_artist(data: dict, name: str) -> bool:
    """True if a MusicBrainz artist record carries name, as its name or an alias.

    Renamed bands keep the old name as an alias ("Rhapsody" for Rhapsody of
    Fire); the lookup must include ``inc=aliases``.
    """
    aliases = [alias.get("name") or "" for alias in data.get("aliases") or []]
    return any(n and same_artist_name(name, n) for n in [data.get("name") or "", *aliases])


def artist_mbid(client: MusicBrainzClient, artist: JellyfinArtist) -> str:
    """The MusicBrainz id of this artist, checked against its name.

    The library can hold the id of a namesake (Jellyfin once gave the German band
    Haggard the id of Merle Haggard); then everything fetched with it would be another
    artist's, so an id whose MusicBrainz name and aliases all differ from the
    library's name is refused. Without an id, MusicBrainz is searched for the
    name; only a single artist of exactly that name or alias is taken. Raises
    ProviderNoDataError when no id can be trusted.
    """
    if artist.mbid:
        data = client.get_artist(artist.mbid, inc="aliases")
        if not names_artist(data, artist.name):
            raise ProviderNoDataError(
                f"MusicBrainz id {artist.mbid} belongs to "
                f"'{sanitize_untrusted_text(data.get('name') or '?')}', not '{artist.name}'"
            )
        return artist.mbid
    ids = {
        found["id"]
        for found in client.search_artists(artist.name)
        if found.get("id") and names_artist(found, artist.name)
    }
    if len(ids) == 1:
        return ids.pop()
    if ids:
        raise ProviderNoDataError(
            f"several MusicBrainz artists are named '{artist.name}'; "
            "set the artist's MusicBrainz id in the library"
        )
    raise ProviderNoDataError(f"no MusicBrainz artist named '{artist.name}'")


class MusicBrainzDiscography:
    """An artist's albums and EPs with their usual tracklists."""

    def __init__(self, client: MusicBrainzClient) -> None:
        self._client = client

    def get_discography(
        self, artist: JellyfinArtist, *, include_all_types: bool = False
    ) -> Discography:
        mbid = artist_mbid(self._client, artist)
        groups = self._client.browse("release-group", {"artist": mbid, "type": "album|ep"})
        if not include_all_types:
            # Studio albums and EPs: no compilation, live, remix, demo, soundtrack...
            groups = [group for group in groups if not group.get("secondary-types")]

        albums: list[DiscographyAlbum] = []
        for group in sorted(groups, key=lambda g: g.get("first-release-date") or "9999"):
            # The first 100 editions are plenty to find the usual tracklist.
            releases = self._client.browse(
                "release",
                {"release-group": group["id"], "status": "official", "inc": "recordings"},
                all_pages=False,
            )
            tracks = usual_tracklist(releases)
            if not tracks:
                continue
            year = (group.get("first-release-date") or "")[:4]
            albums.append(
                DiscographyAlbum(
                    title=sanitize_untrusted_text(group.get("title") or ""),
                    mbid=group["id"],
                    year=int(year) if year.isdigit() else None,
                    tracks=tracks,
                )
            )
        logger.debug(
            "provider=musicbrainz artist=%s discography_albums=%s",
            sanitize_untrusted_text(artist.name),
            len(albums),
        )
        return Discography(artist_name=artist.name, albums=albums)


def usual_tracklist(releases: list[dict]) -> list[str]:
    """The tracklist most editions of a release group share.

    Video media and video tracks are left out first, so a bonus DVD's clips do
    not count as songs. Of the remaining tracklists the most common one wins:
    it skips localized pressings and bonus-track editions. A tie goes to the
    earliest release.
    """
    candidates: list[tuple[str, tuple[str, ...], list[str]]] = []
    for release in releases:
        titles = _audio_track_titles(release)
        if titles:
            key = tuple(normalize_name(title) for title in titles)
            candidates.append((release.get("date") or "9999", key, titles))
    if not candidates:
        return []
    counts = Counter(key for _, key, _ in candidates)
    _, _, titles = min(candidates, key=lambda c: (-counts[c[1]], c[0]))
    return titles


def _audio_track_titles(release: dict) -> list[str]:
    titles: list[str] = []
    for medium in release.get("media") or []:
        if _is_video_format(medium.get("format") or ""):
            continue
        for track in medium.get("tracks") or []:
            if (track.get("recording") or {}).get("video"):
                continue
            title = sanitize_untrusted_text(track.get("title") or "")
            if title:
                titles.append(title)
    return titles


def _is_video_format(medium_format: str) -> bool:
    return medium_format in _VIDEO_FORMATS or any(
        part in medium_format for part in _VIDEO_FORMAT_PARTS
    )
