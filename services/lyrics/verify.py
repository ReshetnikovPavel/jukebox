import asyncio
import importlib
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from ddgs import DDGS

import utils
from services.lyrics import utils as lyrics_utils

logger = logging.getLogger(__name__)

PREFERRED_SEARCH_BACKENDS = (
    "bing",
    "yahoo",
    "startpage",
    "duckduckgo",
)
MAX_RESULTS = 8
SEARCH_TIMEOUT_SECONDS = 8.0
MAX_BACKEND_ATTEMPTS = 3
MIN_SEARCH_INTERVAL_SECONDS = 1.0
PRIMARY_QUERY_MAX_CHARS = 700
FALLBACK_QUERY_MAX_CHARS = 200

_LYRICS_HINT_RE = re.compile(r"\blyric", re.IGNORECASE)

_DISABLED_BACKENDS = (
    ("bing", "ddgs.engines.bing", "Bing"),
)

_LOCK = asyncio.Lock()
_last_search_at = 0.0


@dataclass(frozen=True)
class Verdict:
    positives: int
    conflicts: int

    def is_accepted(self) -> bool:
        return self.positives >= 1 and self.positives > self.conflicts


def _normalized_title_candidates(title: str) -> list[str]:
    result: list[str] = []
    for candidate in lyrics_utils.title_candidates(title):
        value = lyrics_utils.normalize(candidate)
        if value and value not in result:
            result.append(value)
    return result


def _normalized_artist_candidates(artists: list[str]) -> list[str]:
    normalized: list[str] = []
    for candidate in lyrics_utils.artist_candidates(artists):
        value = lyrics_utils.normalize(candidate)
        if value:
            normalized.append(value)
        if value.startswith("the "):
            without_the = value[4:].strip()
            if without_the:
                normalized.append(without_the)
    return list(dict.fromkeys(normalized))


def _build_queries(text: str) -> list[str]:
    lines = [utils.collapse_spaces(line) for line in text.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return []

    queries: list[str] = []

    full = " ".join(lines)
    primary = full[:PRIMARY_QUERY_MAX_CHARS]
    if len(full) > PRIMARY_QUERY_MAX_CHARS:
        cut = primary.rfind(" ")
        if cut > 0:
            primary = primary[:cut]
    if primary.strip():
        queries.append(primary.strip())

    full_fallback = " ".join(lines[:2])
    fallback = full_fallback[:FALLBACK_QUERY_MAX_CHARS]
    if len(full_fallback) > FALLBACK_QUERY_MAX_CHARS:
        cut = fallback.rfind(" ")
        if cut > 0:
            fallback = fallback[:cut]
    fallback = fallback.strip()
    if fallback and fallback not in queries:
        queries.append(fallback)

    return queries


def _is_lyrics_result(title: str, body: str) -> bool:
    combined = f"{title} {body}"
    return bool(_LYRICS_HINT_RE.search(combined))


def classify_results(
    results: list[dict[str, Any]],
    title: str,
    artists: list[str],
) -> Verdict:
    expected_titles = _normalized_title_candidates(title)
    expected_artists = _normalized_artist_candidates(artists)

    positives = 0
    conflicts = 0
    for result in results:
        if not isinstance(result, dict):
            continue
        raw_title = str(result.get("title") or "")
        raw_body = str(result.get("body") or "")
        norm_title = lyrics_utils.normalize(raw_title)
        norm_text = lyrics_utils.normalize(f"{raw_title} {raw_body}")

        title_match = any(
            utils.contains_phrase(norm_title, candidate)
            or utils.contains_phrase(norm_text, candidate)
            for candidate in expected_titles
        )
        artist_match = any(
            utils.contains_phrase(norm_text, candidate)
            for candidate in expected_artists
        )

        if title_match and artist_match:
            positives += 1
        elif (
            artist_match
            and not title_match
            and _is_lyrics_result(raw_title, raw_body)
        ):
            conflicts += 1

    return Verdict(positives=positives, conflicts=conflicts)


def _run_search(query: str, backend: str) -> list[dict[str, Any]]:
    results = DDGS(timeout=SEARCH_TIMEOUT_SECONDS).text(
        query, max_results=MAX_RESULTS, backend=backend
    )
    return results or []


async def _search(query: str, backend: str) -> list[dict[str, Any]] | None:
    global _last_search_at

    async with _LOCK:
        wait = MIN_SEARCH_INTERVAL_SECONDS - (time.monotonic() - _last_search_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_search_at = time.monotonic()
        try:
            results = await asyncio.to_thread(_run_search, query, backend)
        except Exception as exc:  # noqa: BLE001
            if "No results found" in str(exc):
                logger.debug("lyrics search backend %s returned no results", backend)
            else:
                logger.warning("lyrics search backend %s failed: %s", backend, exc)
            return None
        return results


def _enable_disabled_backends() -> None:
    try:
        from ddgs.engines import ENGINES

        text_engines = ENGINES.get("text")
        if not isinstance(text_engines, dict):
            return
        for name, module_name, class_name in _DISABLED_BACKENDS:
            if name in text_engines:
                continue
            try:
                module = importlib.import_module(module_name)
                engine_class = getattr(module, class_name)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "could not enable ddgs backend %s: %s", name, exc
                )
                continue
            if getattr(engine_class, "disabled", False):
                engine_class.disabled = False
            text_engines[name] = engine_class
    except Exception:  # noqa: BLE001
        return


def _available_backends() -> tuple[str, ...]:
    try:
        from ddgs.engines import ENGINES

        available = ENGINES.get("text", {})
    except Exception:  # noqa: BLE001
        available = {}
    backends = tuple(
        backend
        for backend in PREFERRED_SEARCH_BACKENDS
        if backend in available
    )
    return backends or ("auto",)


_enable_disabled_backends()


async def _check_query(
    query: str,
    title: str,
    artists: list[str],
) -> Verdict | None:
    attempts = 0
    for backend in _available_backends():
        if attempts >= MAX_BACKEND_ATTEMPTS:
            break
        attempts += 1
        results = await _search(query, backend)
        if not results:
            continue
        verdict = classify_results(results, title, artists)
        logger.info(
            "lyrics verification backend=%s positives=%d conflicts=%d",
            backend,
            verdict.positives,
            verdict.conflicts,
        )
        if verdict.positives or verdict.conflicts:
            return verdict
    return None


async def verify_lyrics(text: str, title: str, artists: list[str]) -> bool:
    if not text.strip() or not title.strip() or not artists:
        return False

    queries = _build_queries(text)
    if not queries:
        return False

    for query in queries:
        verdict = await _check_query(query, title, artists)
        if verdict is None:
            continue
        accepted = verdict.is_accepted()
        logger.info(
            "lyrics verification %s for %s - %s (positives=%d conflicts=%d)",
            "accepted" if accepted else "rejected",
            ", ".join(artists),
            title,
            verdict.positives,
            verdict.conflicts,
        )
        return accepted

    logger.info(
        "lyrics verification rejected for %s - %s: no confirming search results",
        ", ".join(artists),
        title,
    )
    return False
