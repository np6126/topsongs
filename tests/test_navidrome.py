import json

import httpx
import pytest
from pydantic import ValidationError

from topsongs.config import Settings
from topsongs.models import JellyfinArtist
from topsongs.navidrome import NavidromeClient, join_comment, split_comment


class FakeNavidrome:
    """Navidrome's native API over in-memory playlists; records every request."""

    def __init__(self, songs=(), playlists=None, fail_tracks=False) -> None:
        self.songs = list(songs)
        self.playlists = playlists if playlists is not None else {}
        self.fail_tracks = fail_tracks
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        user = request.headers["Remote-User"]
        body = json.loads(request.content) if request.content else {}
        if path == "/api/user":
            users = [{"userName": "admin", "isAdmin": True}, {"userName": "alice"}]
            return httpx.Response(200, json=users)
        if path == "/api/song":
            start, end = int(request.url.params["_start"]), int(request.url.params["_end"])
            return httpx.Response(
                200, json=self.songs[start:end], headers={"X-Total-Count": str(len(self.songs))}
            )
        if path == "/api/playlist" and method == "GET":
            return httpx.Response(200, json=list(self.playlists.values()))
        if path == "/api/playlist" and method == "POST":
            new_id = f"pl{len(self.playlists) + 1}"
            self.playlists[new_id] = {"id": new_id, "ownerName": user, "comment": "", **body}
            return httpx.Response(200, json={"id": new_id})
        playlist_id = path.split("/")[3]
        if path.endswith("/tracks"):
            if self.fail_tracks:
                return httpx.Response(400)
            self.playlists[playlist_id]["tracks"] = body["ids"]
            return httpx.Response(200, json={"added": len(body["ids"])})
        if method == "GET":
            return httpx.Response(200, json=self.playlists[playlist_id])
        if method == "PUT":
            self.playlists[playlist_id].update(body)
            return httpx.Response(200, json={"id": playlist_id})
        if method == "DELETE":
            del self.playlists[playlist_id]
            return httpx.Response(200, json={})
        return httpx.Response(404)


def client(fake: FakeNavidrome) -> NavidromeClient:
    return NavidromeClient(
        base_url="http://navidrome:4533/",
        admin_user="admin",
        retry_backoff_seconds=0,
        transport=httpx.MockTransport(fake),
    )


def test_users_are_their_names_and_listed_as_admin() -> None:
    fake = FakeNavidrome()

    users = client(fake).get_users()

    assert [(u.id, u.name, u.policy.is_administrator) for u in users] == [
        ("admin", "admin", True),
        ("alice", "alice", False),
    ]
    assert fake.requests[0].headers["Remote-User"] == "admin"


def test_tracks_come_as_the_user_with_their_plays_and_page_through() -> None:
    songs = [
        {
            "id": f"s{i}",
            "title": f"Song {i}",
            "artist": "Haggard",
            "participants": {"artist": [{"name": "Haggard"}, {"name": "Guest"}]},
            "album": "Eppur Si Muove",
            "path": "Haggard/Eppur Si Muove/song.mp3",
            "duration": 61.5,
            "trackNumber": 3,
            "discNumber": 1,
            "year": 2004,
            "playCount": 7 if i == 0 else None,
            "starred": i == 1,
        }
        for i in range(501)
    ]
    fake = FakeNavidrome(songs=songs)

    tracks = client(fake).get_tracks_for_artist("alice", JellyfinArtist(id="a1", name="Haggard"))

    assert len(tracks) == 501
    first, second = tracks[0], tracks[1]
    assert first.artists == ["Haggard", "Guest"]
    assert first.runtime_ticks == 615_000_000
    assert (first.play_count, first.is_favorite) == (7, False)
    assert (second.play_count, second.is_favorite) == (0, True)
    assert {r.headers["Remote-User"] for r in fake.requests} == {"alice"}
    assert fake.requests[0].url.params["artists_id"] == "a1"


def test_track_without_participants_keeps_its_artist() -> None:
    fake = FakeNavidrome(songs=[{"id": "s1", "title": "Song", "artist": "Haggard"}])

    [track] = client(fake).get_tracks_for_artist("alice", JellyfinArtist(id="a1", name="Haggard"))

    assert track.artists == ["Haggard"]


def test_playlists_are_only_the_users_own_with_tags_from_the_comment() -> None:
    fake = FakeNavidrome(
        playlists={
            "p1": {"id": "p1", "name": "Haggard", "ownerName": "alice", "comment": "#topsongs"},
            "p2": {"id": "p2", "name": "Mix", "ownerName": "admin", "comment": "#topsongs"},
            "p3": {"id": "p3", "name": "Own", "ownerName": "alice", "comment": "my #1 mix"},
        }
    )

    playlists = client(fake).get_playlists_for_user("alice")

    assert [(p.id, p.tags) for p in playlists] == [("p1", ["topsongs"]), ("p3", [])]


def test_create_tag_and_describe_a_playlist() -> None:
    fake = FakeNavidrome()
    nd = client(fake)

    playlist_id = nd.create_playlist("alice", "Haggard", ["s2", "s1"])
    nd.add_managed_tag("alice", playlist_id, "topsongs-live")
    nd.set_overview("alice", playlist_id, "Wacken 2024")
    nd.add_managed_tag("alice", playlist_id, "topsongs-live")

    stored = fake.playlists[playlist_id]
    assert stored["ownerName"] == "alice"
    assert (stored["tracks"], stored["public"]) == (["s2", "s1"], False)
    assert stored["comment"] == "Wacken 2024\n\n#topsongs-live"
    assert [p.tags for p in nd.get_playlists_for_user("alice")] == [["topsongs-live"]]


def test_failed_track_add_deletes_the_empty_playlist() -> None:
    fake = FakeNavidrome(fail_tracks=True)

    with pytest.raises(RuntimeError):
        client(fake).create_playlist("alice", "Haggard", ["s1"])

    assert fake.playlists == {}
    assert fake.requests[-1].method == "DELETE"
    assert fake.requests[-1].headers["Remote-User"] == "admin"


def test_rename_changes_only_the_name() -> None:
    fake = FakeNavidrome(
        playlists={"p1": {"id": "p1", "name": "Old", "ownerName": "alice", "comment": "#topsongs"}}
    )

    client(fake).rename_playlist("alice", "p1", "New")

    assert json.loads(fake.requests[-1].content) == {"name": "New"}
    assert fake.playlists["p1"]["comment"] == "#topsongs"


@pytest.mark.parametrize(
    ("comment", "expected"),
    [
        (None, ("", [])),
        ("#topsongs", ("", ["topsongs"])),
        ("Text\n\n#topsongs #topsongs-live", ("Text", ["topsongs", "topsongs-live"])),
        ("Text with #hash inside", ("Text with #hash inside", [])),
        ("#", ("#", [])),
    ],
)
def test_split_comment(comment, expected) -> None:
    assert split_comment(comment) == expected


def test_join_comment_round_trips() -> None:
    text = "Line 1\nLine 2"
    assert split_comment(join_comment(text, ["a", "b"])) == (text, ["a", "b"])
    assert join_comment("", ["a"]) == "#a"
    assert join_comment("Text", []) == "Text"


def test_navidrome_backend_needs_url_and_admin(monkeypatch) -> None:
    for name in ("JELLYFIN_URL", "JELLYFIN_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIBRARY_BACKEND", "navidrome")
    monkeypatch.setenv("NAVIDROME_URL", "http://navidrome:4533/")

    with pytest.raises(ValidationError, match="NAVIDROME_ADMIN_USER"):
        Settings(_env_file=None)

    monkeypatch.setenv("NAVIDROME_ADMIN_USER", "admin")
    settings = Settings(_env_file=None)
    assert settings.navidrome_url == "http://navidrome:4533"
    assert settings.jellyfin_url is None


def test_jellyfin_backend_still_needs_its_url_and_key(monkeypatch) -> None:
    for name in ("JELLYFIN_URL", "JELLYFIN_API_KEY", "LIBRARY_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JELLYFIN_URL", "http://jellyfin:8096")

    with pytest.raises(ValidationError, match="JELLYFIN_API_KEY"):
        Settings(_env_file=None)
