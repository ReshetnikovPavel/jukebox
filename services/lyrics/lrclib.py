import asyncio
import logging
import os
import re
import time
from difflib import SequenceMatcher
from typing import Any

import httpx

import consts
from services import cache
from services.lyrics import models, utils, verify

logger = logging.getLogger(__name__)

LRCLIB_BASE_URL = "https://lrclib.net"
DEFAULT_USER_AGENT = "JukeboxBot/0.1 (+https://github.com/ReshetnikovPavel/jukebox)"
REQUEST_TIMEOUT_SECONDS = 8.0
MIN_REQUEST_INTERVAL_SECONDS = 0.25
CACHE_TTL_SECONDS = 24 * 60 * 60
NEGATIVE_CACHE_TTL_SECONDS = 10 * 60
CACHE_MAX_SIZE = 512
SEARCH_DURATION_TOLERANCE_SECONDS = 5

_LRC_TAG_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]")

_LOCK = asyncio.Lock()
_last_request_at = 0.0
_blocked_until = 0.0
_CACHE = cache.TTLCache(ttl=CACHE_TTL_SECONDS, max_size=CACHE_MAX_SIZE)


class _LrclibUnavailable(Exception):
    pass


def _parse_retry_after(value: str | None) -> float:
    try:
        return max(float(value), 1.0) if value is not None else 1.0
    except ValueError:
        return 1.0


async def _get_json(path: str, params: dict[str, Any]) -> Any | None:
    global _last_request_at, _blocked_until

    async with _LOCK:
        now = time.monotonic()
        if now < _blocked_until:
            raise _LrclibUnavailable("rate limited")
        wait = MIN_REQUEST_INTERVAL_SECONDS - (now - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at = time.monotonic()

        headers = {
            "User-Agent": os.environ.get(
                consts.LRCLIB_USER_AGENT_VAR, DEFAULT_USER_AGENT
            )
        }
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                response = await client.get(
                    f"{LRCLIB_BASE_URL}{path}", params=params, headers=headers
                )
        except httpx.HTTPError as exc:
            logger.warning("LRCLIB request failed: %s", exc)
            raise _LrclibUnavailable("request failed") from exc

        if response.status_code in (429, 503):
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            _blocked_until = time.monotonic() + retry_after
            logger.warning(
                "LRCLIB returned %s; pausing %ss",
                response.status_code,
                retry_after,
            )
            raise _LrclibUnavailable("rate limited")
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            logger.warning("LRCLIB returned %s", response.status_code)
            raise _LrclibUnavailable(f"unexpected status {response.status_code}")

        try:
            return response.json()
        except ValueError as exc:
            logger.warning("LRCLIB returned invalid JSON")
            raise _LrclibUnavailable("invalid JSON") from exc


def _record_to_result(record: dict[str, Any]) -> models.LyricsResult | None:
    if record.get("instrumental"):
        return models.LyricsResult(text=None, instrumental=True)

    plain = record.get("plainLyrics")
    if isinstance(plain, str) and plain.strip():
        return models.LyricsResult(text=plain)

    synced = record.get("syncedLyrics")
    if isinstance(synced, str) and synced.strip():
        lines = (_LRC_TAG_RE.sub("", line).strip() for line in synced.splitlines())
        text = "\n".join(line for line in lines if line)
        if text:
            return models.LyricsResult(text=text)

    return None


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _matches(
    record: dict[str, Any],
    title: str,
    artists: list[str],
    duration: int | None,
) -> tuple[bool, float]:
    raw_title = record.get("trackName") or record.get("name") or ""
    record_title = utils.normalize(str(raw_title))
    title_score = max(
        (
            _similarity(record_title, utils.normalize(candidate))
            for candidate in utils.title_candidates(title)
        ),
        default=0.0,
    )
    if title_score < 0.85:
        return False, 0.0

    record_artist = utils.normalize(str(record.get("artistName") or ""))
    artist_score = max(
        (
            _similarity(record_artist, utils.normalize(candidate))
            for candidate in utils.artist_candidates(artists)
        ),
        default=0.0,
    )
    if artist_score < 0.8:
        return False, 0.0

    diff = 0.0
    record_duration = record.get("duration")
    if isinstance(record_duration, (int, float)) and duration is not None:
        diff = abs(record_duration - duration)
        if diff > SEARCH_DURATION_TOLERANCE_SECONDS:
            return False, 0.0

    return True, title_score * 2 + artist_score - diff * 0.05


def _get_attempts(
    title: str, artists: list[str], album: str | None
) -> list[tuple[str, str, str | None]]:
    titles = utils.title_candidates(title)
    artist_options = utils.artist_candidates(artists)
    attempts: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(t: str, a: str, al: str | None) -> None:
        key = (utils.normalize(t), utils.normalize(a), utils.normalize(al or ""))
        if key not in seen:
            seen.add(key)
            attempts.append((t, a, al))

    if not titles or not artist_options:
        return []
    primary = artist_options[0]
    if album:
        add(titles[0], primary, album)
    add(titles[0], primary, None)
    for candidate in titles[1:]:
        add(candidate, primary, None)
    for candidate in artist_options[1:3]:
        add(titles[0], candidate, None)
    return attempts[:4]


async def _fetch_uncached(
    title: str,
    artists: list[str],
    album: str | None,
    duration: int | None,
) -> models.LyricsResult | None:
    for title_candidate, artist_candidate, album_candidate in _get_attempts(
        title, artists, album
    ):
        params: dict[str, Any] = {
            "track_name": title_candidate,
            "artist_name": artist_candidate,
        }
        if album_candidate:
            params["album_name"] = album_candidate
        if duration is not None:
            params["duration"] = duration

        record = await _get_json("/api/get", params)
        if isinstance(record, dict):
            result = _record_to_result(record)
            if result is not None:
                return result

    title_options = utils.title_candidates(title)
    artist_options = utils.artist_candidates(artists)
    if not title_options or not artist_options:
        return None

    response = await _get_json(
        "/api/search",
        {
            "track_name": title_options[0],
            "artist_name": artist_options[0],
        },
    )
    if not isinstance(response, list):
        return None

    best_record: dict[str, Any] | None = None
    best_score = 0.0
    for record in response:
        if not isinstance(record, dict):
            continue
        ok, score = _matches(record, title, artists, duration)
        if ok and score > best_score:
            best_record = record
            best_score = score

    if best_record is None:
        return None
    return _record_to_result(best_record)


async def fetch_lyrics(
    title: str,
    artists: list[str],
    album: str | None = None,
    duration: int | None = None,
) -> models.LyricsResult | None:
    if not title.strip() or not artists:
        return None

    key = (
        utils.normalize(title),
        tuple(utils.normalize(a) for a in artists),
        utils.normalize(album or ""),
        duration,
    )
    cached = _CACHE.get(key)
    if cached is not cache.MISSING:
        return cached

    try:
        result = await _fetch_uncached(title, artists, album, duration)
    except _LrclibUnavailable:
        return None

    if result is not None and not result.instrumental and result.text:
        try:
            verified = await verify.verify_lyrics(result.text, title, artists)
        except Exception:
            logger.exception("lyrics verification failed for %s - %s", artists, title)
            verified = False
        if not verified:
            result = None

    _CACHE.set(
        key,
        result,
        ttl=NEGATIVE_CACHE_TTL_SECONDS if result is None else None,
    )
    return result
