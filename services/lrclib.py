import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

import httpx

import consts
from services.cache import MISSING, TTLCache

logger = logging.getLogger(__name__)

LRCLIB_BASE_URL = "https://lrclib.net"
DEFAULT_USER_AGENT = "JukeboxBot/0.1 (+https://github.com/ReshetnikovPavel/jukebox)"
REQUEST_TIMEOUT_SECONDS = 8.0
MIN_REQUEST_INTERVAL_SECONDS = 0.25
CACHE_TTL_SECONDS = 24 * 60 * 60
NEGATIVE_CACHE_TTL_SECONDS = 10 * 60
CACHE_MAX_SIZE = 512
SEARCH_DURATION_TOLERANCE_SECONDS = 5

_NOISE_BRACKETS_RE = re.compile(
    r"\s*[\(\[][^()\[\]]*\b("
    r"official\s+(?:video|audio|music\s+video)|"
    r"lyrics?|visuali[sz]er|audio|"
    r"remaster(?:ed)?(?:\s+\d{4})?|"
    r"\d{4}\s+remaster(?:ed)?|"
    r"feat\.?|ft\.?|featuring|"
    r"explicit|clean|mono|stereo"
    r")\b[^()\[\]]*[\)\]]",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(
    r"\s+[-–—]\s+(?:remaster(?:ed)?(?:\s+\d{4})?|\d{4}\s+remaster(?:ed)?|\d+)$",
    re.IGNORECASE,
)
_NON_WORD_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES_RE = re.compile(r"\s+")
_LRC_TAG_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]")

_LOCK = asyncio.Lock()
_last_request_at = 0.0
_blocked_until = 0.0
_CACHE = TTLCache(ttl=CACHE_TTL_SECONDS, max_size=CACHE_MAX_SIZE)


class _LrclibUnavailable(Exception):
    pass


@dataclass(frozen=True)
class LyricsResult:
    text: str | None
    instrumental: bool = False


def _normalize(text: str) -> str:
    text = text.casefold()
    text = _NON_WORD_RE.sub(" ", text)
    return _SPACES_RE.sub(" ", text).strip()


def _strip_title_noise(title: str) -> str:
    cleaned = _NOISE_BRACKETS_RE.sub("", title)
    cleaned = _TRAILING_NOISE_RE.sub("", cleaned)
    return cleaned.strip() or title.strip()


def _dedup(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = _normalize(value)
        if key and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def _title_candidates(title: str) -> list[str]:
    return _dedup([_strip_title_noise(title), title.strip()])


def _artist_candidates(artists: list[str]) -> list[str]:
    cleaned = [a.strip() for a in artists if a and a.strip()]
    if not cleaned:
        return []
    candidates = [cleaned[0], " & ".join(cleaned), ", ".join(cleaned)]
    candidates.extend(cleaned[1:])
    return _dedup(candidates)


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


def _record_to_result(record: dict[str, Any]) -> LyricsResult | None:
    if record.get("instrumental"):
        return LyricsResult(text=None, instrumental=True)

    plain = record.get("plainLyrics")
    if isinstance(plain, str) and plain.strip():
        return LyricsResult(text=plain)

    synced = record.get("syncedLyrics")
    if isinstance(synced, str) and synced.strip():
        lines = (_LRC_TAG_RE.sub("", line).strip() for line in synced.splitlines())
        text = "\n".join(line for line in lines if line)
        if text:
            return LyricsResult(text=text)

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
    record_title = _normalize(str(raw_title))
    title_score = max(
        (
            _similarity(record_title, _normalize(candidate))
            for candidate in _title_candidates(title)
        ),
        default=0.0,
    )
    if title_score < 0.85:
        return False, 0.0

    record_artist = _normalize(str(record.get("artistName") or ""))
    artist_score = max(
        (
            _similarity(record_artist, _normalize(candidate))
            for candidate in _artist_candidates(artists)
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
    titles = _title_candidates(title)
    artist_candidates = _artist_candidates(artists)
    attempts: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(t: str, a: str, al: str | None) -> None:
        key = (_normalize(t), _normalize(a), _normalize(al or ""))
        if key not in seen:
            seen.add(key)
            attempts.append((t, a, al))

    if not titles or not artist_candidates:
        return []
    primary = artist_candidates[0]
    if album:
        add(titles[0], primary, album)
    add(titles[0], primary, None)
    for candidate in titles[1:]:
        add(candidate, primary, None)
    for candidate in artist_candidates[1:3]:
        add(titles[0], candidate, None)
    return attempts[:4]


async def _fetch_uncached(
    title: str,
    artists: list[str],
    album: str | None,
    duration: int | None,
) -> LyricsResult | None:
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

    title_candidates = _title_candidates(title)
    artist_candidates = _artist_candidates(artists)
    if not title_candidates or not artist_candidates:
        return None

    response = await _get_json(
        "/api/search",
        {
            "track_name": title_candidates[0],
            "artist_name": artist_candidates[0],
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
) -> LyricsResult | None:
    if not title.strip() or not artists:
        return None

    key = (
        _normalize(title),
        tuple(_normalize(a) for a in artists),
        _normalize(album or ""),
        duration,
    )
    cached = _CACHE.get(key)
    if cached is not MISSING:
        return cached

    try:
        result = await _fetch_uncached(title, artists, album, duration)
    except _LrclibUnavailable:
        return None

    _CACHE.set(
        key,
        result,
        ttl=NEGATIVE_CACHE_TTL_SECONDS if result is None else None,
    )
    return result
