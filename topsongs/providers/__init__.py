"""The sources topsongs asks, and how the settings pick them.

Top tracks come from Deezer, which needs no account. With a ListenBrainz
token, ListenBrainz ranks first and Deezer stands in where ListenBrainz knows
too little (see Planner). Discographies come from MusicBrainz.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING

from .base import (
    ProviderError,
    ProviderNoDataError,
    TopSongsProvider,
)
from .deezer import DeezerProvider
from .listenbrainz import ListenBrainzProvider
from .musicbrainz import MusicBrainzClient, MusicBrainzDiscography

if TYPE_CHECKING:
    from ..config import Settings

__all__ = [
    "DeezerProvider",
    "ListenBrainzProvider",
    "MusicBrainzClient",
    "MusicBrainzDiscography",
    "ProviderError",
    "ProviderNoDataError",
    "TopSongsProvider",
    "musicbrainz_client",
    "top_tracks_providers",
]


def musicbrainz_client(settings: Settings) -> MusicBrainzClient:
    """For discographies: patient, since MusicBrainz is often busy for a while."""
    return MusicBrainzClient(
        contact=settings.musicbrainz_contact,
        timeout_seconds=settings.request_timeout_seconds,
    )


@contextmanager
def top_tracks_providers(
    settings: Settings,
) -> Iterator[tuple[TopSongsProvider, TopSongsProvider | None]]:
    """(primary, fallback) for the nightly run; closes their HTTP clients on exit."""
    common = {
        "timeout_seconds": settings.request_timeout_seconds,
        "max_retries": settings.request_max_retries,
        "retry_backoff_seconds": settings.retry_backoff_seconds,
    }
    tracks = {
        **common,
        "max_tracks": settings.max_provider_tracks,
        "min_request_interval": settings.min_request_interval,
    }
    with ExitStack() as stack:
        # Only finds Deezer pages; when busy, the name search stands in, so no
        # long waits here.
        musicbrainz = stack.enter_context(
            MusicBrainzClient(contact=settings.musicbrainz_contact, **common)
        )
        deezer = stack.enter_context(
            DeezerProvider(musicbrainz=musicbrainz, state_dir=settings.state_dir, **tracks)
        )
        if not settings.listenbrainz_token:
            yield deezer, None
            return
        listenbrainz = stack.enter_context(
            ListenBrainzProvider(token=settings.listenbrainz_token, **tracks)
        )
        yield listenbrainz, deezer
