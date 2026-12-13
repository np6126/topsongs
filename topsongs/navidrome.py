"""Navidrome as the music library, through its native API (/api).

Navidrome returns play counts and favorites only for the user who makes the
request. topsongs therefore reaches Navidrome as a trusted reverse proxy
(ND_EXTAUTH_TRUSTEDSOURCES) and names that user in the Remote-User header. A
user's id here is their user name. Requests that belong to no user, such as
listing the users or deleting a playlist, are sent as the admin user.

Navidrome playlists have no tags. The tags that mark topsongs' playlists go on
the last line of the playlist comment as hashtags, below any description.
"""
from __future__ import annotations

import logging

import httpx

from .http import REQUEST_ERRORS, send_with_retries
from .models import (
    JellyfinArtist,
    JellyfinPlaylist,
    JellyfinTrack,
    JellyfinUser,
    JellyfinUserPolicy,
    PlaybackEvent,
)

logger = logging.getLogger(__name__)

USER_HEADER = "Remote-User"
_PAGE_SIZE = 500
_TICKS_PER_SECOND = 10_000_000


def split_comment(comment: str | None) -> tuple[str, list[str]]:
    """The description and the tags of a playlist comment."""
    text = (comment or "").rstrip()
    head, _, last = text.rpartition("\n")
    words = last.split()
    if words and all(len(word) > 1 and word.startswith("#") for word in words):
        return head.rstrip(), [word[1:] for word in words]
    return text, []


def join_comment(description: str, tags: list[str]) -> str:
    tag_line = " ".join(f"#{tag}" for tag in tags)
    return "\n\n".join(part for part in (description, tag_line) if part)


class NavidromeClient:
    def __init__(
        self,
        base_url: str,
        admin_user: str,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 1.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_user = admin_user
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self._client = httpx.Client(
            timeout=timeout_seconds,
            headers={"Accept": "application/json"},
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> NavidromeClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def get_users(self) -> list[JellyfinUser]:
        users = self._request("GET", "/api/user", self.admin_user).json()
        return [
            JellyfinUser(
                id=item["userName"],
                name=item["userName"],
                policy=JellyfinUserPolicy(is_administrator=bool(item.get("isAdmin"))),
            )
            for item in users
            if item.get("userName")
        ]

    def get_artists(self, user_id: str) -> list[JellyfinArtist]:
        items = self._get_all(
            "/api/artist", user_id, {"role": "albumartist", "_sort": "name", "_order": "ASC"}
        )
        return [
            JellyfinArtist(
                id=item["id"],
                name=item["name"],
                sort_name=item.get("orderArtistName"),
                mbid=item.get("mbzArtistId") or None,
            )
            for item in items
            if item.get("id") and item.get("name")
        ]

    def get_tracks_for_artist(self, user_id: str, artist: JellyfinArtist) -> list[JellyfinTrack]:
        # artists_id matches the artist as track artist or album artist, like
        # Jellyfin's ArtistIds.
        items = self._get_all(
            "/api/song", user_id, {"artists_id": artist.id, "_sort": "album", "_order": "ASC"}
        )
        return [self._track(item) for item in items if item.get("id") and item.get("title")]

    def get_audio_playback_events(self) -> list[PlaybackEvent]:
        """None: Navidrome counts a play only once a client scrobbles it, which
        clients do after half the song or four minutes, so skips never count."""
        return []

    def get_playlists_for_user(
        self, user_id: str, media_types: str | None = "Audio"
    ) -> list[JellyfinPlaylist]:
        # Every Navidrome playlist holds songs, so media_types changes nothing.
        # A user also sees other users' public playlists, and an admin sees all.
        items = self._get_all("/api/playlist", user_id, {"_sort": "name", "_order": "ASC"})
        return [
            JellyfinPlaylist(
                id=item["id"], name=item["name"], tags=split_comment(item.get("comment"))[1]
            )
            for item in items
            if item.get("ownerName") == user_id and item.get("id") and item.get("name")
        ]

    def create_playlist(
        self, user_id: str, playlist_name: str, item_ids: list[str], public: bool = False
    ) -> str:
        created = self._request(
            "POST", "/api/playlist", user_id, json={"name": playlist_name, "public": public}
        ).json()
        playlist_id = created.get("id")
        if not playlist_id:
            raise RuntimeError(f"Playlist creation for '{playlist_name}' did not return an id.")
        try:
            self._request(
                "POST", f"/api/playlist/{playlist_id}/tracks", user_id, json={"ids": item_ids}
            )
        except Exception:
            # An empty playlist would stay behind untagged, invisible to later runs.
            self.delete_playlist(playlist_id)
            raise
        return str(playlist_id)

    def delete_playlist(self, playlist_id: str) -> None:
        self._request("DELETE", f"/api/playlist/{playlist_id}", self.admin_user)

    def rename_playlist(self, user_id: str, playlist_id: str, new_name: str) -> None:
        self._update(user_id, playlist_id, {"name": new_name})

    def add_managed_tag(self, user_id: str, playlist_id: str, tag: str) -> None:
        description, tags = self._comment(user_id, playlist_id)
        if tag in tags:
            return
        self._update(user_id, playlist_id, {"comment": join_comment(description, [*tags, tag])})

    def set_overview(self, user_id: str, playlist_id: str, overview: str) -> None:
        _, tags = self._comment(user_id, playlist_id)
        self._update(user_id, playlist_id, {"comment": join_comment(overview, tags)})

    def _comment(self, user_id: str, playlist_id: str) -> tuple[str, list[str]]:
        playlist = self._request("GET", f"/api/playlist/{playlist_id}", user_id).json()
        return split_comment(playlist.get("comment"))

    def _update(self, user_id: str, playlist_id: str, fields: dict) -> None:
        # Navidrome changes only the fields the body names.
        self._request("PUT", f"/api/playlist/{playlist_id}", user_id, json=fields)

    def _get_all(self, path: str, user: str, params: dict[str, str]) -> list[dict]:
        items: list[dict] = []
        while True:
            response = self._request(
                "GET",
                path,
                user,
                params={**params, "_start": str(len(items)), "_end": str(len(items) + _PAGE_SIZE)},
            )
            page = response.json()
            items.extend(page)
            total = int(response.headers.get("X-Total-Count", len(items)))
            if not page or len(items) >= total:
                return items

    def _request(
        self,
        method: str,
        path: str,
        user: str,
        params: dict[str, str] | None = None,
        json: dict | None = None,
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"

        def send() -> httpx.Response:
            response = self._client.request(
                method, url, params=params, json=json, headers={USER_HEADER: user}
            )
            response.raise_for_status()
            return response

        log_context = f"service=navidrome method={method} url={url}"
        try:
            return send_with_retries(
                send,
                max_retries=self.max_retries,
                backoff_seconds=self.retry_backoff_seconds,
                log_context=log_context,
            )
        except REQUEST_ERRORS as exc:
            raise RuntimeError(f"{log_context} message=request_failed error={exc}") from exc

    @staticmethod
    def _track(item: dict) -> JellyfinTrack:
        participants = (item.get("participants") or {}).get("artist", [])
        artists = [a["name"] for a in participants]
        if not artists and item.get("artist"):
            artists = [item["artist"]]
        duration = item.get("duration")
        return JellyfinTrack(
            id=item["id"],
            name=item["title"],
            artists=artists,
            album=item.get("album"),
            path=item.get("path"),
            runtime_ticks=int(duration * _TICKS_PER_SECOND) if duration is not None else None,
            index_number=item.get("trackNumber"),
            parent_index_number=item.get("discNumber"),
            year=item.get("year") or None,
            play_count=int(item.get("playCount") or 0),
            is_favorite=bool(item.get("starred")),
        )
