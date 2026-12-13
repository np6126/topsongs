"""The client for the configured music server (LIBRARY_BACKEND)."""
from __future__ import annotations

from .config import Settings
from .jellyfin import JellyfinClient
from .navidrome import NavidromeClient


def library_client(
    settings: Settings, *, timeout: float | None = None
) -> JellyfinClient | NavidromeClient:
    common = {
        "timeout_seconds": timeout if timeout is not None else settings.request_timeout_seconds,
        "max_retries": settings.request_max_retries,
        "retry_backoff_seconds": settings.retry_backoff_seconds,
    }
    if settings.library_backend == "navidrome":
        return NavidromeClient(
            base_url=settings.navidrome_url, admin_user=settings.navidrome_admin_user, **common
        )
    return JellyfinClient(
        base_url=settings.jellyfin_url, api_key=settings.jellyfin_api_key, **common
    )
