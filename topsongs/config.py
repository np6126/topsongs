from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .ownership import LIVE_TAG
from .providers.musicbrainz import DEFAULT_CONTACT

CsvList = Annotated[list[str], NoDecode]

# Resolve appdata/.env relative to the repository so `topsongs` finds the same
# config file regardless of the working directory it is invoked from. In the
# container the package is installed elsewhere and this path does not exist;
# config there comes from environment variables exported by the entrypoint.
_ENV_FILE = Path(__file__).resolve().parent.parent / "appdata" / ".env"


class LanguageSettings(BaseSettings):
    """The language alone, readable before the rest is configured: the CLIs
    need it for their --help."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    # Every text a person reads: CLI output and help, the dashboard, and what
    # live playlists show on the music server. The servers keep no display
    # language per user, so it is one language for all. Logs stay English.
    language: Literal["de", "en"] = Field(default="en", alias="TOPSONGS_LANGUAGE")


class Settings(LanguageSettings):
    # The music server whose playlists topsongs makes.
    library_backend: Literal["jellyfin", "navidrome"] = Field(
        default="jellyfin", alias="LIBRARY_BACKEND"
    )
    jellyfin_url: str | None = Field(default=None, alias="JELLYFIN_URL")
    jellyfin_api_key: str | None = Field(default=None, alias="JELLYFIN_API_KEY")
    # Navidrome must trust topsongs as a reverse proxy (ND_EXTAUTH_TRUSTEDSOURCES);
    # requests that belong to no user go out as this admin.
    navidrome_url: str | None = Field(default=None, alias="NAVIDROME_URL")
    navidrome_admin_user: str | None = Field(default=None, alias="NAVIDROME_ADMIN_USER")
    # Optional: with a token, ListenBrainz ranks the top tracks and Deezer only
    # stands in where it knows too little; without one, Deezer alone.
    listenbrainz_token: str | None = Field(default=None, alias="LISTENBRAINZ_TOKEN")
    # MusicBrainz asks every application to name a contact in its User-Agent.
    musicbrainz_contact: str = Field(default=DEFAULT_CONTACT, alias="MUSICBRAINZ_CONTACT")

    min_tracks_per_artist: int = Field(default=10, alias="MIN_TRACKS_PER_ARTIST")
    min_track_duration_seconds: int = Field(default=60, alias="MIN_TRACK_DURATION_SECONDS")
    state_dir: Path = Field(default=Path("state"), alias="STATE_DIR")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    request_timeout_seconds: float = Field(default=20.0, alias="REQUEST_TIMEOUT_SECONDS")
    request_max_retries: int = Field(default=2, alias="REQUEST_MAX_RETRIES")
    retry_backoff_seconds: float = Field(default=1.0, alias="RETRY_BACKOFF_SECONDS")
    run_concurrency: int = Field(default=1, alias="RUN_CONCURRENCY")
    min_request_interval: float = Field(default=0.0, alias="MIN_REQUEST_INTERVAL")
    max_provider_tracks: int = Field(default=200, alias="MAX_PROVIDER_TRACKS")
    personalization_weight: float = Field(default=0.6, alias="PERSONALIZATION_WEIGHT")
    # Unset (or empty, via env_ignore_empty) means no bonus.
    recency_bonus: float | None = Field(default=None, alias="RECENCY_BONUS")
    # Only how the names read; the tag marks a playlist as the nightly run's.
    playlist_name_prefix: str = Field(default="", alias="PLAYLIST_NAME_PREFIX")
    playlist_managed_tag: str = Field(default="topsongs", alias="PLAYLIST_MANAGED_TAG")
    append_unmatched_songs: bool = Field(default=True, alias="APPEND_UNMATCHED_SONGS")
    dry_run: bool = Field(default=False, alias="DRY_RUN")

    # Live playlists from setlist.fm, created on request only. Without a key
    # the feature is off: the CLI refuses and the dashboard hides its view.
    setlistfm_api_key: str | None = Field(default=None, alias="SETLISTFM_API_KEY")
    live_playlist_prefix: str = Field(default="Live - ", alias="LIVE_PLAYLIST_PREFIX")

    artist_allowlist: CsvList = Field(default_factory=list, alias="ARTIST_ALLOWLIST")
    artist_denylist: CsvList = Field(default_factory=list, alias="ARTIST_DENYLIST")
    user_allowlist: CsvList = Field(default_factory=list, alias="USER_ALLOWLIST")
    user_denylist: CsvList = Field(default_factory=list, alias="USER_DENYLIST")
    library_path_allowlist: CsvList = Field(default_factory=list, alias="LIBRARY_PATH_ALLOWLIST")
    library_path_denylist: CsvList = Field(default_factory=list, alias="LIBRARY_PATH_DENYLIST")

    @field_validator(
        "artist_allowlist",
        "artist_denylist",
        "user_allowlist",
        "user_denylist",
        "library_path_allowlist",
        "library_path_denylist",
        mode="before",
    )
    @classmethod
    def split_csv(cls, value: str | list[str] | None) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [item.strip() for item in value.split(",") if item.strip()]

    @field_validator("jellyfin_url", "navidrome_url")
    @classmethod
    def strip_trailing_slash(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value

    @model_validator(mode="after")
    def backend_is_configured(self) -> Settings:
        required = {
            "jellyfin": {
                "JELLYFIN_URL": self.jellyfin_url,
                "JELLYFIN_API_KEY": self.jellyfin_api_key,
            },
            "navidrome": {
                "NAVIDROME_URL": self.navidrome_url,
                "NAVIDROME_ADMIN_USER": self.navidrome_admin_user,
            },
        }[self.library_backend]
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(
                f"LIBRARY_BACKEND={self.library_backend} needs {', '.join(missing)}"
            )
        return self

    @field_validator("personalization_weight", "recency_bonus")
    @classmethod
    def clamp_to_unit_range(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return min(1.0, max(0.0, value))

    @field_validator("run_concurrency")
    @classmethod
    def clamp_run_concurrency(cls, value: int) -> int:
        # Lower bound 1: ThreadPoolExecutor(max_workers=0) raises, and 1 keeps
        # the sequential default. Upper bound 16: a typo must not flood the
        # homeserver with worker threads.
        return min(16, max(1, value))

    @field_validator("min_request_interval")
    @classmethod
    def clamp_min_request_interval(cls, value: float) -> float:
        return max(0.0, value)

    @field_validator("playlist_managed_tag")
    @classmethod
    def managed_tag_is_not_live_tag(cls, value: str) -> str:
        if value == LIVE_TAG:
            raise ValueError(f"PLAYLIST_MANAGED_TAG must not be '{LIVE_TAG}' (live playlists)")
        return value
