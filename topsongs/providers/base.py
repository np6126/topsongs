from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable

from ..models import JellyfinArtist, ProviderTrack
from ..normalize import name_key, normalize_name
from ..sanitize import sanitize_untrusted_text


class ProviderError(RuntimeError):
    """A source could not be asked: network, HTTP or payload failure."""


class ProviderNoDataError(ProviderError):
    """The source has nothing usable for this artist.

    No id to ask with, no tracks, or an id that belongs to another artist.
    Unlike other errors this is an answer, not a failure: the run goes on
    without a playlist for the artist (or with the fallback source).
    """


class TopSongsProvider(ABC):
    @property
    @abstractmethod
    def name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def get_top_tracks(self, artist: JellyfinArtist) -> list[ProviderTrack]:
        """The artist's songs, most popular first; raises ProviderNoDataError if unknown."""
        raise NotImplementedError


def same_artist_name(local: str, remote: str) -> bool:
    """True if two spellings name the same artist.

    Compares the normalized forms (case, accents, punctuation folded). A name
    without Latin letters or digits normalizes to nothing; such names are
    compared case-insensitively as written instead, so two different Arabic
    names never count as equal.
    """
    local_key, remote_key = normalize_name(local), normalize_name(remote)
    if local_key and remote_key:
        return local_key == remote_key
    return local.strip().casefold() == remote.strip().casefold()


def ranked_tracks(titles: Iterable[str], max_tracks: int) -> list[ProviderTrack]:
    """Ranked ProviderTracks from titles in popularity order.

    Recordings of the same song (studio take, live, remaster) collapse onto the
    first, most popular one; at most max_tracks songs are kept.
    """
    seen: set[str] = set()
    tracks: list[ProviderTrack] = []
    for raw in titles:
        title = sanitize_untrusted_text(str(raw or "").strip())
        key = name_key(title)
        if not title or key in seen:
            continue
        seen.add(key)
        tracks.append(ProviderTrack(title=title, rank=len(tracks) + 1))
        if len(tracks) >= max_tracks:
            break
    return tracks
