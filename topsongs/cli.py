"""topsongs / run-topsongs — build the top-tracks playlists on the music server.

The main entry point. For every targeted user of the music server (Jellyfin or
Navidrome) it plans and creates one playlist per eligible artist, named after
the artist (plus PLAYLIST_NAME_PREFIX), replacing the previous run's
playlists and deleting orphaned ones. Everything else is configured via
environment variables / appdata/.env (see topsongs.config.Settings); a run lock
prevents overlapping runs.

    topsongs              # or: run-topsongs
    topsongs --dry-run    # plan and log only, change nothing

Exit code is non-zero if any user or artist failed.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import i18n
from .config import Settings
from .i18n import t
from .library import library_client
from .logging_setup import configure_logging
from .models import RunReport
from .planner import Planner
from .providers import top_tracks_providers
from .reporter import Reporter
from .sanitize import sanitize_untrusted_text

logger = logging.getLogger(__name__)


_STALE_LOCK_SECONDS = 7200  # 2 hours


class RunAlreadyActiveError(RuntimeError):
    pass


def _maybe_clear_stale_lock(lock_path: Path) -> None:
    try:
        age = time.time() - lock_path.stat().st_mtime
    except FileNotFoundError:
        return
    if age > _STALE_LOCK_SECONDS:
        try:
            lock_path.unlink()
            logger.warning(
                "event=stale_lock_cleared age_seconds=%.0f lock_path=%s",
                age,
                lock_path,
            )
        except FileNotFoundError:
            pass


@contextmanager
def acquire_run_lock(state_dir: Path):
    lock_path = state_dir / ".run.lock"
    _maybe_clear_stale_lock(lock_path)
    fd: int | None = None
    acquired = False
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
            handle.write("\n")
        fd = None
        acquired = True
        yield lock_path
    except FileExistsError as exc:
        raise RunAlreadyActiveError(
            f"Another run is already active: lock_path={lock_path}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)
        if acquired and lock_path.exists():
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="topsongs",
        description=t(
            "Builds one playlist per artist for every user of the music server from the "
            "artist's top tracks, replacing the playlists of the previous run. Configured through "
            "environment variables or appdata/.env."
        ),
        epilog=t("Also available as run-topsongs."),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=t(
            "Only plan and log the run, without changing playlists on the music server. "
            "Overrides DRY_RUN from the configuration."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    i18n.use_configured_language()
    args = _build_parser().parse_args(argv)
    settings = Settings()
    if args.dry_run:
        settings.dry_run = True
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    configure_logging(settings.log_level)
    logger.info("event=start state_dir=%s dry_run=%s", settings.state_dir, settings.dry_run)

    report = RunReport.empty(provider="unknown")
    try:
        with acquire_run_lock(settings.state_dir):
            # Nested with-blocks (not the comma form): if building the providers
            # raised, a comma-form `with` would leak the already constructed
            # library client — nesting closes it on the way out.
            with library_client(settings) as jellyfin:
                with top_tracks_providers(settings) as (provider, fallback_provider):
                    planner = Planner(
                        settings=settings,
                        jellyfin=jellyfin,
                        provider=provider,
                        fallback_provider=fallback_provider,
                    )
                    report = planner.run()
    except RunAlreadyActiveError as exc:
        logger.warning("event=skip reason=run_lock error=%s", exc)
        return 0
    except Exception as exc:
        logger.exception("event=run_failed error=%s", exc)
        report.run_failed = True

    reporter = Reporter(settings.state_dir)
    last_run_path = reporter.write(report)

    logger.info("event=finish last_run_path=%s", last_run_path)
    logger.info(
        "event=summary users_seen=%s targeted_users=%s artists_seen=%s eligible=%s "
        "created=%s replaced=%s orphan_deleted=%s failed_users=%s failed_artists=%s "
        "unmatched_local=%s",
        report.user_count_seen,
        report.targeted_user_count,
        report.artist_count_seen,
        report.eligible_artist_count,
        report.created_playlist_count,
        report.replaced_playlist_count,
        report.orphan_deleted_count,
        report.failed_user_count,
        report.failed_artist_count,
        report.unmatched_local_track_count,
    )
    _log_unmatched_summary(report)

    if report.run_failed or report.failed_user_count or report.failed_artist_count:
        return 1
    return 0


def _log_unmatched_summary(report: RunReport) -> None:
    seen_local_tracks: set[tuple[str, str]] = set()

    for user in report.users:
        for artist in user.artists:
            safe_artist = sanitize_untrusted_text(artist.artist)
            for track_title in artist.unmatched_local_tracks:
                local_key = (artist.artist, track_title)
                if local_key in seen_local_tracks:
                    continue
                seen_local_tracks.add(local_key)
                logger.info(
                    "event=summary_unmatched type=local artist=%s track=%s",
                    safe_artist,
                    sanitize_untrusted_text(track_title),
                )


if __name__ == "__main__":
    sys.exit(main())
