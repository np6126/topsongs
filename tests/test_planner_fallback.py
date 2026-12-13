"""Which source ranks an artist: the primary one, or the fallback when it knows too little."""
import pytest
from fakes import SettingsStub

from topsongs.models import ArtistPlan, JellyfinArtist, JellyfinTrack, JellyfinUser, ProviderTrack
from topsongs.planner import Planner
from topsongs.providers import ProviderError, ProviderNoDataError

USER = JellyfinUser(id="u1", name="Alice")
ARTIST = JellyfinArtist(id="a1", name="Haggard", mbid="m1")
LOCAL = [JellyfinTrack(id=f"t{i}", name=f"Song {i}") for i in range(10)]


class Source:
    """A provider that answers with fixed titles, or raises the given error."""

    def __init__(self, name: str, titles=(), error: Exception | None = None) -> None:
        self.name = name
        self.titles = list(titles)
        self.error = error
        self.calls = 0

    def get_top_tracks(self, artist):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return [ProviderTrack(title=t, rank=i) for i, t in enumerate(self.titles, 1)]


def _songs(*numbers: int) -> list[str]:
    return [f"Song {n}" for n in numbers]


def _choose(primary, fallback=None):
    planner = Planner(
        settings=SettingsStub(), jellyfin=None, provider=primary, fallback_provider=fallback
    )
    plan = ArtistPlan(
        artist=ARTIST.name, local_track_count=10, eligible=True, provider=primary.name
    )
    return planner._choose_source(USER, ARTIST, LOCAL, plan), plan


def test_primary_with_half_the_songs_is_kept() -> None:
    primary = Source("listenbrainz", _songs(0, 1, 2, 3, 4))
    fallback = Source("deezer", _songs(*range(10)))

    (name, _, matches), _ = _choose(primary, fallback)

    assert name == "listenbrainz" and len(matches) == 5
    assert fallback.calls == 0


def test_fallback_replaces_a_primary_that_knows_too_few_songs() -> None:
    primary = Source("listenbrainz", _songs(0, 1) + ["Mama Tried"])
    fallback = Source("deezer", _songs(9, 8, 7, 6, 5, 4))

    (name, tracks, matches), plan = _choose(primary, fallback)

    assert name == "deezer"
    # Not mixed: only the fallback's own list, in its order.
    assert [t.title for t in tracks] == _songs(9, 8, 7, 6, 5, 4)
    assert [m.jellyfin_title for m in matches] == _songs(9, 8, 7, 6, 5, 4)
    assert any("deezer instead of listenbrainz" in note for note in plan.notes)


def test_fallback_that_matches_no_more_keeps_the_primary() -> None:
    primary = Source("listenbrainz", _songs(0, 1, 2))
    fallback = Source("deezer", _songs(5, 6))

    (name, _, matches), _ = _choose(primary, fallback)

    assert name == "listenbrainz" and len(matches) == 3


@pytest.mark.parametrize(
    "error", [ProviderNoDataError("namesake"), ProviderError("listenbrainz: 401")]
)
def test_fallback_steps_in_when_the_primary_has_nothing(error) -> None:
    primary = Source("listenbrainz", error=error)
    fallback = Source("deezer", _songs(3, 2, 1))

    (name, _, matches), _ = _choose(primary, fallback)

    assert name == "deezer" and len(matches) == 3


def test_without_fallback_a_weak_primary_is_still_used() -> None:
    (name, _, matches), _ = _choose(Source("deezer", _songs(0)))

    assert name == "deezer" and len(matches) == 1


def test_no_data_anywhere_leaves_a_note_and_no_source() -> None:
    primary = Source("listenbrainz", error=ProviderNoDataError("no recordings"))
    fallback = Source("deezer", error=ProviderNoDataError("no artist named 'Haggard'"))

    source, plan = _choose(primary, fallback)

    assert source is None
    assert any("No top tracks returned" in note for note in plan.notes)


@pytest.mark.parametrize(
    "primary_error,fallback_error",
    [
        (ProviderError("listenbrainz down"), ProviderNoDataError("unknown")),
        (ProviderNoDataError("unknown"), ProviderError("deezer down")),
        (ProviderError("listenbrainz down"), ProviderError("deezer down")),
    ],
)
def test_a_source_that_could_not_be_asked_fails_the_artist(primary_error, fallback_error) -> None:
    primary = Source("listenbrainz", error=primary_error)
    fallback = Source("deezer", error=fallback_error)

    # The artist fails, so its existing playlist is kept instead of dropped.
    with pytest.raises(RuntimeError, match="request_failed"):
        _choose(primary, fallback)


def test_without_fallback_a_failing_primary_fails_the_artist() -> None:
    with pytest.raises(RuntimeError, match="request_failed"):
        _choose(Source("deezer", error=ProviderError("deezer down")))


def test_failing_fallback_keeps_a_weak_primary() -> None:
    primary = Source("listenbrainz", _songs(0))
    fallback = Source("deezer", error=ProviderError("deezer down"))

    (name, _, matches), _ = _choose(primary, fallback)

    assert name == "listenbrainz" and len(matches) == 1


def test_provider_names_show_the_fallback() -> None:
    planner = Planner(
        settings=SettingsStub(),
        jellyfin=None,
        provider=Source("listenbrainz"),
        fallback_provider=Source("deezer"),
    )

    assert planner._provider_names() == "listenbrainz+deezer"


def test_artists_with_non_latin_names_do_not_share_a_cache_entry() -> None:
    class ByName:
        name = "deezer"

        def get_top_tracks(self, artist):
            return [ProviderTrack(title=f"{artist.name} hit", rank=1)]

    provider = ByName()
    planner = Planner(settings=SettingsStub(), jellyfin=None, provider=provider)

    kino = planner._get_provider_tracks(provider, JellyfinArtist(id="1", name="Кино"))
    aria = planner._get_provider_tracks(provider, JellyfinArtist(id="2", name="Ария"))

    assert [t.title for t in kino] == ["Кино hit"]
    assert [t.title for t in aria] == ["Ария hit"]
