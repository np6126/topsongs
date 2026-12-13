"""Deezer: an artist's top tracks, without any account or key.

API reference: https://developers.deezer.com/api — about 50 requests per 5
seconds. Deezer reports most errors inside an HTTP 200 body
(``{"error": {"code": 4, ...}}``); code 4 is the quota, 800 means no data.
The ranking follows current streams on Deezer and lists at most 100 songs.

The Deezer artist is found through the MusicBrainz id when there is one
(MusicBrainz links many artists to their Deezer page); the answer is kept in
the state directory, so MusicBrainz is asked once per artist and quarter.
Otherwise a search by name must return exactly that name: a near match like
"The Rainkings" for "Rainking" is someone else.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

import httpx

from ..http import REQUEST_ERRORS, Throttle, send_with_retries
from ..models import JellyfinArtist, ProviderTrack
from ..normalize import name_key
from ..sanitize import sanitize_untrusted_text
from .base import (
    ProviderError,
    ProviderNoDataError,
    TopSongsProvider,
    ranked_tracks,
    same_artist_name,
)
from .musicbrainz import MusicBrainzClient, names_artist

logger = logging.getLogger(__name__)

BASE_URL = "https://api.deezer.com"
MAX_TOP_TRACKS = 100
# Deezer allows about 50 requests per 5 seconds.
MIN_REQUEST_INTERVAL = 0.1
QUOTA_ERROR = 4
NO_DATA_ERROR = 800
_QUOTA_RETRIES = 3
_QUOTA_WAIT_SECONDS = 5.0
ID_CACHE_TTL_SECONDS = 90 * 86400

_DEEZER_ARTIST_URL = re.compile(r"deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?artist/(\d+)")


class DeezerProvider(TopSongsProvider):
    def __init__(
        self,
        musicbrainz: MusicBrainzClient | None = None,
        state_dir: Path | None = None,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 1.0,
        max_tracks: int = 200,
        min_request_interval: float = 0.0,
        transport: httpx.BaseTransport | None = None,
        clock=time.time,
    ) -> None:
        self._musicbrainz = musicbrainz
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_tracks = min(max_tracks, MAX_TOP_TRACKS)
        self._throttle = Throttle(max(min_request_interval, MIN_REQUEST_INTERVAL))
        self._client = httpx.Client(timeout=timeout_seconds, transport=transport)
        self._clock = clock
        self._id_cache_path = state_dir / "deezer_artist_ids.json" if state_dir else None
        self._id_cache_lock = threading.Lock()
        self._id_cache: dict[str, dict] = self._load_id_cache()
        self._id_cache_dirty = False

    @property
    def name(self) -> str:
        return "deezer"

    def close(self) -> None:
        self._save_id_cache()
        self._client.close()

    def __enter__(self) -> "DeezerProvider":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def get_top_tracks(self, artist: JellyfinArtist) -> list[ProviderTrack]:
        deezer_id = self._artist_id(artist)
        payload = self._get(f"/artist/{deezer_id}/top", {"limit": str(self._max_tracks)})
        tracks = ranked_tracks(
            (entry.get("title_short") or entry.get("title") for entry in payload.get("data") or []),
            self._max_tracks,
        )
        if not tracks:
            raise ProviderNoDataError(f"deezer: no top tracks for '{artist.name}'")
        logger.debug(
            "provider=deezer artist=%s deezer_id=%s returned_tracks=%s",
            sanitize_untrusted_text(artist.name),
            deezer_id,
            len(tracks),
        )
        return tracks

    # -- artist lookup ------------------------------------------------------

    def _artist_id(self, artist: JellyfinArtist) -> int:
        lookup_error = None
        if artist.mbid:
            try:
                linked = self._linked_artist_id(artist)
            except ProviderError as exc:
                # The name search may still find the artist. Not cached, so the
                # next run asks MusicBrainz again.
                logger.info(
                    "provider=deezer event=musicbrainz_lookup_failed artist=%s error=%s",
                    sanitize_untrusted_text(artist.name),
                    exc,
                )
                lookup_error, linked = exc, None
            if linked is not None:
                return linked
        found = self._search_artist_id(artist.name)
        if found is not None:
            return found
        if lookup_error is not None:
            # Unknown whether MusicBrainz would have linked it: a failure, so the
            # artist keeps its playlist, not "no data", which would drop it.
            raise ProviderError(f"deezer: artist '{artist.name}' not found") from lookup_error
        raise ProviderNoDataError(f"deezer: no artist named '{artist.name}'")

    def _linked_artist_id(self, artist: JellyfinArtist) -> int | None:
        """The Deezer id MusicBrainz links to artist.mbid, cached in the state dir.

        Keyed by id and name: whether the link counts depends on the name
        (a namesake holding the same id must not inherit it).
        """
        key = f"{artist.mbid} {name_key(artist.name)}"
        with self._id_cache_lock:
            cached = self._id_cache.get(key)
        if cached and self._clock() - cached.get("at", 0) < ID_CACHE_TTL_SECONDS:
            return cached.get("deezer_id")
        if self._musicbrainz is None:
            return None
        data = self._musicbrainz.get_artist(artist.mbid or "", inc="url-rels+aliases")
        deezer_id = None
        if names_artist(data, artist.name):
            deezer_id = _deezer_id_from_relations(data.get("relations") or [])
        with self._id_cache_lock:
            self._id_cache[key] = {"deezer_id": deezer_id, "at": self._clock()}
            self._id_cache_dirty = True
        return deezer_id

    def _search_artist_id(self, name: str) -> int | None:
        payload = self._get("/search/artist", {"q": name, "limit": "10"})
        for entry in payload.get("data") or []:
            if entry.get("id") and same_artist_name(name, entry.get("name") or ""):
                return int(entry["id"])
        return None

    def _load_id_cache(self) -> dict[str, dict]:
        if self._id_cache_path is None:
            return {}
        try:
            data = json.loads(self._id_cache_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("event=deezer_id_cache_read_failed error=%s", exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _save_id_cache(self) -> None:
        with self._id_cache_lock:
            if self._id_cache_path is None or not self._id_cache_dirty:
                return
            try:
                self._id_cache_path.parent.mkdir(parents=True, exist_ok=True)
                self._id_cache_path.write_text(json.dumps(self._id_cache), encoding="utf-8")
                self._id_cache_dirty = False
            except OSError as exc:
                logger.warning("event=deezer_id_cache_write_failed error=%s", exc)

    # -- HTTP ---------------------------------------------------------------

    def _get(self, path: str, params: dict[str, str]) -> dict:
        for attempt in range(_QUOTA_RETRIES + 1):
            payload = self._get_once(path, params)
            error = payload.get("error")
            if not error:
                return payload
            code = error.get("code") if isinstance(error, dict) else None
            if code == NO_DATA_ERROR:
                return {}
            if code != QUOTA_ERROR:
                raise ProviderError(f"deezer: error {code} for {path}: {error}")
            if attempt < _QUOTA_RETRIES:
                time.sleep(_QUOTA_WAIT_SECONDS * (attempt + 1))
        raise ProviderError(f"deezer: quota exceeded for {path}")

    def _get_once(self, path: str, params: dict[str, str]) -> dict:
        def send() -> httpx.Response:
            self._throttle.wait()
            response = self._client.get(f"{BASE_URL}{path}", params=params)
            response.raise_for_status()
            return response

        try:
            response = send_with_retries(
                send,
                max_retries=self._max_retries,
                backoff_seconds=self._retry_backoff_seconds,
                log_context=f"provider=deezer path={path}",
                retry_statuses=frozenset({429}),
            )
        except REQUEST_ERRORS as exc:
            raise ProviderError(f"deezer: request failed for {path}: {exc}") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"deezer: invalid JSON for {path}") from exc
        return payload if isinstance(payload, dict) else {}


def _deezer_id_from_relations(relations: list[dict]) -> int | None:
    for relation in relations:
        resource = (relation.get("url") or {}).get("resource") or ""
        found = _DEEZER_ARTIST_URL.search(resource)
        if found:
            return int(found.group(1))
    return None
