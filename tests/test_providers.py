"""Deezer, ListenBrainz and MusicBrainz clients against canned HTTP answers."""
import json

import httpx
import pytest

from topsongs.models import JellyfinArtist
from topsongs.providers import (
    DeezerProvider,
    ListenBrainzProvider,
    MusicBrainzClient,
    MusicBrainzDiscography,
    ProviderError,
    ProviderNoDataError,
)
from topsongs.providers.base import ranked_tracks, same_artist_name
from topsongs.providers.musicbrainz import artist_mbid, usual_tracklist

HAGGARD_MBID = "4ea2fd64-834c-4d78-8f4c-2a900c439031"


class Routes:
    """A MockTransport over (path -> handler or JSON); records every request."""

    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.routes[request.url.path]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def _musicbrainz(routes: Routes) -> MusicBrainzClient:
    return MusicBrainzClient(
        contact="https://example.org/topsongs",
        min_request_interval=0.0,
        retry_backoff_seconds=0.0,
        transport=routes.transport(),
    )


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #


def test_same_artist_name_folds_case_accents_and_punctuation() -> None:
    assert same_artist_name("AC_DC", "AC/DC")
    assert same_artist_name("Týr", "Tyr")
    assert same_artist_name("Blackmore’s Night", "Blackmore's Night")
    assert not same_artist_name("Haggard", "Merle Haggard")
    assert not same_artist_name("Rainking", "The Rainkings")


def test_same_artist_name_compares_non_latin_names_as_written() -> None:
    assert same_artist_name("إليسا", "إليسا")
    assert not same_artist_name("إليسا", "نجوى كرم")


def test_ranked_tracks_collapses_recordings_of_one_song_and_caps() -> None:
    tracks = ranked_tracks(["Nemo", "Nemo (Live)", "", "Amaranth", "Wishmaster"], 2)

    assert [(t.title, t.rank) for t in tracks] == [("Nemo", 1), ("Amaranth", 2)]


# --------------------------------------------------------------------------- #
# Deezer
# --------------------------------------------------------------------------- #


def _deezer(routes: Routes, musicbrainz=None, **kwargs) -> DeezerProvider:
    return DeezerProvider(musicbrainz=musicbrainz, transport=routes.transport(), **kwargs)


def test_deezer_finds_the_artist_through_its_musicbrainz_link(sleeps, tmp_path) -> None:
    mb_routes = Routes(
        {
            f"/ws/2/artist/{HAGGARD_MBID}": {
                "name": "Haggard",
                "relations": [{"url": {"resource": "https://www.deezer.com/artist/4017"}}],
            }
        }
    )
    routes = Routes(
        {"/artist/4017/top": {"data": [{"title_short": "Awaking the Centuries"}]}}
    )
    artist = JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)

    with _deezer(routes, _musicbrainz(mb_routes), state_dir=tmp_path) as provider:
        tracks = provider.get_top_tracks(artist)

    assert [t.title for t in tracks] == ["Awaking the Centuries"]
    assert routes.paths() == ["/artist/4017/top"]
    # The link is kept: a second provider does not ask MusicBrainz again.
    cached = json.loads((tmp_path / "deezer_artist_ids.json").read_text())
    assert cached[f"{HAGGARD_MBID} haggard"]["deezer_id"] == 4017
    with _deezer(routes, _musicbrainz(mb_routes), state_dir=tmp_path) as provider:
        provider.get_top_tracks(artist)
    assert len(mb_routes.requests) == 1


def test_deezer_accepts_the_link_of_a_renamed_band(sleeps) -> None:
    mb_routes = Routes(
        {
            "/ws/2/artist/m-rof": {
                "name": "Rhapsody of Fire",
                "aliases": [{"name": "Rhapsody"}],
                "relations": [{"url": {"resource": "https://www.deezer.com/artist/12061"}}],
            }
        }
    )
    routes = Routes({"/artist/12061/top": {"data": [{"title": "Emerald Sword"}]}})

    tracks = _deezer(routes, _musicbrainz(mb_routes)).get_top_tracks(
        JellyfinArtist(id="a", name="Rhapsody", mbid="m-rof")
    )

    assert [t.title for t in tracks] == ["Emerald Sword"]
    assert mb_routes.requests[0].url.params["inc"] == "url-rels+aliases"


def test_deezer_ignores_the_link_of_a_namesake_and_searches_by_name(sleeps) -> None:
    mb_routes = Routes(
        {
            f"/ws/2/artist/{HAGGARD_MBID}": {
                "name": "Merle Haggard",
                "relations": [{"url": {"resource": "https://www.deezer.com/artist/999"}}],
            }
        }
    )
    routes = Routes(
        {
            "/search/artist": {"data": [{"id": 4017, "name": "Haggard"}]},
            "/artist/4017/top": {"data": [{"title": "Herr Mannelig"}]},
        }
    )
    artist = JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)

    tracks = _deezer(routes, _musicbrainz(mb_routes)).get_top_tracks(artist)

    assert [t.title for t in tracks] == ["Herr Mannelig"]


def test_deezer_search_accepts_only_the_exact_name(sleeps) -> None:
    routes = Routes({"/search/artist": {"data": [{"id": 1, "name": "The Rainkings"}]}})

    with pytest.raises(ProviderNoDataError):
        _deezer(routes).get_top_tracks(JellyfinArtist(id="a", name="Rainking"))

    assert routes.paths() == ["/search/artist"]


def test_deezer_caps_the_request_at_100_and_dedupes(sleeps) -> None:
    routes = Routes(
        {
            "/search/artist": {"data": [{"id": 7, "name": "Nightwish"}]},
            "/artist/7/top": {
                "data": [{"title_short": "Nemo"}, {"title_short": "Nemo"}, {"title": "Amaranth"}]
            },
        }
    )

    tracks = _deezer(routes, max_tracks=200).get_top_tracks(
        JellyfinArtist(id="a", name="Nightwish")
    )

    assert [t.title for t in tracks] == ["Nemo", "Amaranth"]
    assert routes.requests[-1].url.params["limit"] == "100"


def test_deezer_waits_out_a_quota_error_in_the_body(sleeps) -> None:
    answers = [{"error": {"code": 4, "message": "Quota limit exceeded"}}, {"data": []}]
    routes = Routes({"/search/artist": lambda request: httpx.Response(200, json=answers.pop(0))})

    with pytest.raises(ProviderNoDataError):
        _deezer(routes).get_top_tracks(JellyfinArtist(id="a", name="Nightwish"))

    assert len(routes.requests) == 2
    assert 5.0 in sleeps


def test_deezer_gives_up_on_a_lasting_quota_error(sleeps) -> None:
    routes = Routes({"/search/artist": {"error": {"code": 4, "message": "Quota"}}})

    with pytest.raises(ProviderError, match="quota"):
        _deezer(routes).get_top_tracks(JellyfinArtist(id="a", name="Nightwish"))


def test_deezer_no_data_error_means_unknown_artist(sleeps) -> None:
    routes = Routes({"/search/artist": {"error": {"code": 800, "message": "no data"}}})

    with pytest.raises(ProviderNoDataError):
        _deezer(routes).get_top_tracks(JellyfinArtist(id="a", name="Nightwish"))


# --------------------------------------------------------------------------- #
# ListenBrainz
# --------------------------------------------------------------------------- #


def _recording(title: str, credit: str = "Haggard", mbid: str = HAGGARD_MBID) -> dict:
    return {
        "recording_name": title,
        "artists": [{"artist_credit_name": credit, "artist_mbid": mbid}],
    }


def _listenbrainz(routes: Routes, **kwargs) -> ListenBrainzProvider:
    return ListenBrainzProvider(token="secret-token", transport=routes.transport(), **kwargs)


LB_PATH = f"/1/popularity/top-recordings-for-artist/{HAGGARD_MBID}"


def test_listenbrainz_sends_the_token_as_header_only(sleeps) -> None:
    routes = Routes({LB_PATH: [_recording("Herr Mannelig"), _recording("Herr Mannelig (Live)")]})

    tracks = _listenbrainz(routes).get_top_tracks(
        JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)
    )

    assert [t.title for t in tracks] == ["Herr Mannelig"]
    request = routes.requests[0]
    assert request.headers["Authorization"] == "Token secret-token"
    assert "secret-token" not in str(request.url)


def test_listenbrainz_needs_a_musicbrainz_id() -> None:
    routes = Routes({})

    with pytest.raises(ProviderNoDataError):
        _listenbrainz(routes).get_top_tracks(JellyfinArtist(id="a", name="Haggard"))

    assert routes.requests == []


def test_listenbrainz_rejects_a_namesakes_id(sleeps) -> None:
    routes = Routes({LB_PATH: [_recording("Mama Tried", credit="Merle Haggard")]})

    with pytest.raises(ProviderNoDataError, match="Merle Haggard"):
        _listenbrainz(routes).get_top_tracks(
            JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)
        )


def test_listenbrainz_waits_for_the_rate_limit_reset(sleeps) -> None:
    answers = [
        httpx.Response(429, headers={"X-RateLimit-Reset-In": "3"}),
        httpx.Response(200, json=[_recording("Herr Mannelig")]),
    ]
    routes = Routes({LB_PATH: lambda request: answers.pop(0)})

    tracks = _listenbrainz(routes).get_top_tracks(
        JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)
    )

    assert [t.title for t in tracks] == ["Herr Mannelig"]
    assert sleeps == [3.0]


def test_listenbrainz_gives_up_on_a_lasting_rate_limit(sleeps) -> None:
    routes = Routes({LB_PATH: httpx.Response(429)})

    with pytest.raises(ProviderError, match="429"):
        _listenbrainz(routes).get_top_tracks(
            JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)
        )


def test_listenbrainz_bad_token_is_an_error_not_missing_data(sleeps) -> None:
    routes = Routes({LB_PATH: httpx.Response(401, json={"code": 401})})

    with pytest.raises(ProviderError) as excinfo:
        _listenbrainz(routes).get_top_tracks(
            JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)
        )
    assert not isinstance(excinfo.value, ProviderNoDataError)


def test_listenbrainz_caps_the_list(sleeps) -> None:
    routes = Routes({LB_PATH: [_recording(f"Song {i}") for i in range(10)]})

    tracks = _listenbrainz(routes, max_tracks=3).get_top_tracks(
        JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID)
    )

    assert [t.title for t in tracks] == ["Song 0", "Song 1", "Song 2"]


# --------------------------------------------------------------------------- #
# MusicBrainz
# --------------------------------------------------------------------------- #


def test_musicbrainz_names_the_application_and_contact(sleeps) -> None:
    routes = Routes({f"/ws/2/artist/{HAGGARD_MBID}": {"name": "Haggard"}})

    _musicbrainz(routes).get_artist(HAGGARD_MBID, inc="aliases")

    agent = routes.requests[0].headers["User-Agent"]
    assert agent.startswith("topsongs/") and agent.endswith("( https://example.org/topsongs )")
    assert routes.requests[0].url.params["fmt"] == "json"


def test_musicbrainz_retries_while_busy(sleeps) -> None:
    answers = [httpx.Response(503), httpx.Response(503), httpx.Response(200, json={"name": "X"})]
    routes = Routes({f"/ws/2/artist/{HAGGARD_MBID}": lambda request: answers.pop(0)})

    assert _musicbrainz(routes).get_artist(HAGGARD_MBID, inc="aliases") == {"name": "X"}
    assert len(routes.requests) == 3


def test_musicbrainz_busy_for_too_long_is_a_rate_limit(sleeps) -> None:
    routes = Routes({f"/ws/2/artist/{HAGGARD_MBID}": httpx.Response(503)})

    with pytest.raises(ProviderError, match="503"):
        _musicbrainz(routes).get_artist(HAGGARD_MBID, inc="aliases")


def test_artist_mbid_accepts_an_alias_and_rejects_a_namesake(sleeps) -> None:
    routes = Routes(
        {
            f"/ws/2/artist/{HAGGARD_MBID}": {
                "name": "Merle Haggard",
                "aliases": [{"name": "The Hag"}],
            }
        }
    )
    client = _musicbrainz(routes)

    hag = JellyfinArtist(id="a", name="The Hag", mbid=HAGGARD_MBID)
    assert artist_mbid(client, hag) == HAGGARD_MBID
    with pytest.raises(ProviderNoDataError, match="Merle Haggard"):
        artist_mbid(client, JellyfinArtist(id="a", name="Haggard", mbid=HAGGARD_MBID))


def _release(date: str, titles: list[str], fmt: str = "CD", video: bool = False) -> dict:
    return {
        "date": date,
        "media": [
            {
                "format": fmt,
                "tracks": [{"title": t, "recording": {"video": video}} for t in titles],
            }
        ],
    }


def test_usual_tracklist_takes_the_most_common_edition() -> None:
    releases = [
        _release("1999-05-01", ["If You Had My Love (Si tuvieras mi amor)", "Una noche más"]),
        _release("1999-06-01", ["If You Had My Love", "Waiting for Tonight"]),
        _release("2000-01-01", ["If You Had My Love", "Waiting for Tonight"]),
    ]

    assert usual_tracklist(releases) == ["If You Had My Love", "Waiting for Tonight"]


def test_usual_tracklist_breaks_a_tie_by_the_earliest_release() -> None:
    releases = [_release("2005", ["B"]), _release("2001", ["A"]), _release("", ["C"])]

    assert usual_tracklist(releases) == ["A"]


def test_usual_tracklist_leaves_out_video_media_and_tracks() -> None:
    release = _release("2016", ["Rulebreaker", "The End Is Near"])
    release["media"].append(
        {"format": "DVD-Video", "tracks": [{"title": "Making of", "recording": {}}]}
    )
    release["media"][0]["tracks"].append(
        {"title": "Angels of Mercy (video clip)", "recording": {"video": True}}
    )

    assert usual_tracklist([release]) == ["Rulebreaker", "The End Is Near"]


def test_discography_lists_studio_albums_and_eps_in_order(sleeps) -> None:
    groups = [
        {"id": "rg2", "title": "Eric the Red", "first-release-date": "2003-05-02"},
        {"id": "rg1", "title": "How Far to Asgaard", "first-release-date": "2002"},
        {"id": "rg3", "title": "Live in Wacken", "secondary-types": ["Live"]},
    ]
    tracklists = {"rg1": ["Hail to the Hammer"], "rg2": ["The Edge", "Regin smiður"]}

    def releases(request: httpx.Request) -> dict:
        group = request.url.params["release-group"]
        assert request.url.params["inc"] == "recordings"
        assert request.url.params["status"] == "official"
        return {"releases": [_release("2003", tracklists[group])], "release-count": 1}

    routes = Routes(
        {
            "/ws/2/artist/mbid-tyr": {"name": "Týr"},
            "/ws/2/release-group": {"release-groups": groups, "release-group-count": 3},
            "/ws/2/release": releases,
        }
    )

    discography = MusicBrainzDiscography(_musicbrainz(routes)).get_discography(
        JellyfinArtist(id="a", name="Tyr", mbid="mbid-tyr")
    )

    assert [(a.title, a.year, a.tracks) for a in discography.albums] == [
        ("How Far to Asgaard", 2002, ["Hail to the Hammer"]),
        ("Eric the Red", 2003, ["The Edge", "Regin smiður"]),
    ]
    group_request = next(r for r in routes.requests if r.url.path == "/ws/2/release-group")
    assert group_request.url.params["type"] == "album|ep"


def test_discography_all_types_keeps_live_albums(sleeps) -> None:
    routes = Routes(
        {
            "/ws/2/artist/m": {"name": "Týr"},
            "/ws/2/release-group": {
                "release-groups": [{"id": "rg3", "title": "Live", "secondary-types": ["Live"]}],
                "release-group-count": 1,
            },
            "/ws/2/release": {"releases": [_release("2010", ["Song"])], "release-count": 1},
        }
    )

    discography = MusicBrainzDiscography(_musicbrainz(routes)).get_discography(
        JellyfinArtist(id="a", name="Týr", mbid="m"), include_all_types=True
    )

    assert [a.title for a in discography.albums] == ["Live"]


def test_browse_reads_every_page(sleeps) -> None:
    def groups(request: httpx.Request) -> dict:
        offset = int(request.url.params["offset"])
        batch = [{"id": f"rg{offset + i}"} for i in range(100 if offset == 0 else 20)]
        return {"release-groups": batch, "release-group-count": 120}

    routes = Routes({"/ws/2/release-group": groups})

    entries = _musicbrainz(routes).browse("release-group", {"artist": "m"})

    assert len(entries) == 120
    assert [r.url.params["offset"] for r in routes.requests] == ["0", "100"]


def test_discography_reads_only_the_first_page_of_editions(sleeps) -> None:
    def releases(request: httpx.Request) -> dict:
        return {"releases": [_release("2000", ["Song"])] * 100, "release-count": 250}

    routes = Routes(
        {
            "/ws/2/artist/m": {"name": "Týr"},
            "/ws/2/release-group": {
                "release-groups": [{"id": "rg1", "title": "Album"}],
                "release-group-count": 1,
            },
            "/ws/2/release": releases,
        }
    )

    MusicBrainzDiscography(_musicbrainz(routes)).get_discography(
        JellyfinArtist(id="a", name="Týr", mbid="m")
    )

    assert routes.paths().count("/ws/2/release") == 1


@pytest.mark.parametrize(
    "wanted,found,expected",
    [
        (
            "Saltatio Mortis",
            [{"id": "m1", "name": "Saltatio Mortis"}, {"id": "m2", "name": "Saltatio"}],
            "m1",
        ),
        (
            "Rhapsody",
            [{"id": "m1", "name": "Rhapsody of Fire", "aliases": [{"name": "Rhapsody"}]}],
            "m1",
        ),
        ("Haggard", [{"id": "m1", "name": "Haggard"}, {"id": "m2", "name": "Haggard"}], "several"),
        ("Rainking", [{"id": "m2", "name": "The Rainkings"}], "no MusicBrainz artist"),
    ],
)
def test_artist_mbid_without_id_takes_only_a_single_exact_name(
    sleeps, wanted, found, expected
) -> None:
    routes = Routes({"/ws/2/artist": {"artists": found}})
    artist = JellyfinArtist(id="a", name=wanted)

    if expected == "m1":
        assert artist_mbid(_musicbrainz(routes), artist) == "m1"
    else:
        with pytest.raises(ProviderNoDataError, match=expected):
            artist_mbid(_musicbrainz(routes), artist)
    assert routes.requests[0].url.params["query"] == f'artist:"{wanted}" OR alias:"{wanted}"'


def test_deezer_link_is_not_shared_by_a_namesake_with_the_same_id(sleeps, tmp_path) -> None:
    mb_routes = Routes(
        {
            f"/ws/2/artist/{HAGGARD_MBID}": {
                "name": "Merle Haggard",
                "relations": [{"url": {"resource": "https://www.deezer.com/artist/999"}}],
            }
        }
    )
    routes = Routes(
        {
            "/artist/999/top": {"data": [{"title": "Mama Tried"}]},
            "/search/artist": {"data": [{"id": 4017, "name": "Haggard"}]},
            "/artist/4017/top": {"data": [{"title": "Herr Mannelig"}]},
        }
    )
    provider = _deezer(routes, _musicbrainz(mb_routes), state_dir=tmp_path)

    merle = provider.get_top_tracks(JellyfinArtist(id="m", name="Merle Haggard", mbid=HAGGARD_MBID))
    band = provider.get_top_tracks(JellyfinArtist(id="h", name="Haggard", mbid=HAGGARD_MBID))

    assert [t.title for t in merle] == ["Mama Tried"]
    assert [t.title for t in band] == ["Herr Mannelig"]


def test_deezer_busy_musicbrainz_and_no_name_hit_is_a_failure(sleeps) -> None:
    mb_routes = Routes({"/ws/2/artist/m-rof": httpx.Response(503)})
    routes = Routes({"/search/artist": {"data": [{"id": 5, "name": "Rhapsody Of Fire"}]}})
    artist = JellyfinArtist(id="a", name="Rhapsody", mbid="m-rof")

    with pytest.raises(ProviderError) as excinfo:
        _deezer(routes, _musicbrainz(mb_routes)).get_top_tracks(artist)

    # A failure keeps the artist's playlist; "no data" would drop it.
    assert not isinstance(excinfo.value, ProviderNoDataError)
