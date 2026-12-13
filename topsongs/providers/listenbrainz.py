"""ListenBrainz: an artist's most listened recordings, by MusicBrainz id.

API reference: https://listenbrainz.readthedocs.io — the popularity endpoint
needs a user token (free account, Settings → User token), sent in the
``Authorization`` header and never in the URL. A 429 waits for the reset
announced in ``X-RateLimit-Reset-In``.
"""
from __future__ import annotations

import logging

import httpx

from ..http import REQUEST_ERRORS, Throttle, send_with_retries
from ..models import JellyfinArtist, ProviderTrack
from ..sanitize import sanitize_untrusted_text
from .base import (
    ProviderError,
    ProviderNoDataError,
    TopSongsProvider,
    ranked_tracks,
    same_artist_name,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://api.listenbrainz.org/1"


class ListenBrainzProvider(TopSongsProvider):
    def __init__(
        self,
        token: str,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 1.0,
        max_tracks: int = 200,
        min_request_interval: float = 0.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_tracks = max_tracks
        self._throttle = Throttle(min_request_interval)
        self._client = httpx.Client(
            timeout=timeout_seconds,
            headers={"Authorization": f"Token {token}", "Accept": "application/json"},
            transport=transport,
        )

    @property
    def name(self) -> str:
        return "listenbrainz"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ListenBrainzProvider":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def get_top_tracks(self, artist: JellyfinArtist) -> list[ProviderTrack]:
        if not artist.mbid:
            raise ProviderNoDataError(f"listenbrainz: no MusicBrainz id for '{artist.name}'")
        recordings = self._get(f"/popularity/top-recordings-for-artist/{artist.mbid}")
        if not isinstance(recordings, list):
            recordings = []
        credited = _credited_names(recordings, artist.mbid)
        if credited and not any(same_artist_name(artist.name, name) for name in credited):
            # The library holds a namesake's id (e.g. Merle Haggard for Haggard).
            raise ProviderNoDataError(
                f"listenbrainz: MusicBrainz id {artist.mbid} belongs to "
                f"'{sanitize_untrusted_text(sorted(credited)[0])}', not '{artist.name}'"
            )
        titles = (entry.get("recording_name") for entry in recordings)
        tracks = ranked_tracks(titles, self._max_tracks)
        if not tracks:
            raise ProviderNoDataError(f"listenbrainz: no recordings for '{artist.name}'")
        logger.debug(
            "provider=listenbrainz artist=%s returned_tracks=%s",
            sanitize_untrusted_text(artist.name),
            len(tracks),
        )
        return tracks

    def _get(self, path: str):
        def send() -> httpx.Response:
            self._throttle.wait()
            response = self._client.get(f"{BASE_URL}{path}")
            response.raise_for_status()
            return response

        try:
            response = send_with_retries(
                send,
                max_retries=self._max_retries,
                backoff_seconds=self._retry_backoff_seconds,
                log_context=f"provider=listenbrainz path={path}",
                retry_statuses=frozenset({429}),
            )
        except REQUEST_ERRORS as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                raise ProviderNoDataError(f"listenbrainz: unknown artist for {path}") from exc
            raise ProviderError(f"listenbrainz: request failed for {path}: {exc}") from exc
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"listenbrainz: invalid JSON for {path}") from exc


def _credited_names(recordings: list[dict], mbid: str) -> set[str]:
    """The names this MBID is credited under across the recordings."""
    names: set[str] = set()
    for entry in recordings:
        for credit in entry.get("artists") or []:
            if credit.get("artist_mbid") == mbid and credit.get("artist_credit_name"):
                names.add(str(credit["artist_credit_name"]))
    return names

