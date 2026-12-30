import asyncio
import logging
from dataclasses import dataclass

import shazamio

logger = logging.getLogger(__name__)

RECOGNIZE_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class RecognizedTrack:
    title: str
    artists: list[str]
    url: str | None = None


async def recognize(data: bytes) -> RecognizedTrack | None:
    try:
        async with shazamio.Shazam() as shazam:
            result = await asyncio.wait_for(
                shazam.recognize(data), timeout=RECOGNIZE_TIMEOUT_SECONDS
            )
    except Exception:
        logger.exception("Shazam recognition failed")
        return None

    track = result.get("track")
    if not isinstance(track, dict):
        return None

    title = str(track.get("title") or "").strip()
    if not title:
        return None
    artist = str(track.get("subtitle") or "").strip()
    artists = [a.strip() for a in artist.split('&')]

    url = None
    share = track.get("share")
    if isinstance(share, dict):
        url = str(share.get("href") or "").strip() or None
    if url is None:
        url = str(track.get("url") or "").strip() or None

    return RecognizedTrack(title=title, artists=artists, url=url)
