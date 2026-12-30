import logging
import os
import sqlite3
import tempfile
from typing import Any

import music_tag
from telegram import Update
from telegram.ext import ContextTypes

import consts
from services.lrclib import fetch_lyrics
from services.lyrics import get_lyrics_from_video_id
from services.yt_cache import CachedYTMusic as YTMusic

logger = logging.getLogger(__name__)


def _get_db_path() -> str:
    return os.environ.get("SQLITE_PATH", "jukebox.db")


def _first_tag_value(tag_editor: Any, key: str) -> str:
    value = tag_editor[key].first
    return str(value).strip() if value is not None else ""


def _duration_seconds(tag_editor: Any) -> int | None:
    value = tag_editor["#length"].first
    if isinstance(value, (int, float)):
        return int(value)
    return None


async def _find_lyrics(
    video_id: str, title: str, artist: str, album: str, duration: int | None
) -> str | None:
    ytmusic = YTMusic(consts.YT_MUSIC_HEADERS_PATH)
    try:
        result = await get_lyrics_from_video_id(ytmusic, video_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("YT lyrics lookup failed for %s: %s", video_id, e)
        result = None

    if result is not None:
        if result.instrumental:
            return None
        if result.text:
            return result.text

    artists = [a.strip() for a in artist.split(", ") if a.strip()]
    if not title or not artists:
        return None

    result = await fetch_lyrics(
        title=title,
        artists=artists,
        album=album or None,
        duration=duration,
    )
    if result is None or result.instrumental:
        return None
    return result.text


async def migrate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    assert chat is not None

    with sqlite3.connect(_get_db_path()) as conn:
        rows = conn.execute(
            "SELECT id, video_id, browse_id, file_id FROM tracks"
        ).fetchall()
        logger.info("FOUND %d TRACKS", len(rows))

        for index, (row_id, video_id, browse_id, file_id) in enumerate(rows, 1):
            logger.info(
                "PROCESSING %d/%d `%s` `%s` `%s`",
                index,
                len(rows),
                row_id,
                video_id,
                file_id,
            )
            try:
                file = await context.bot.get_file(file_id)
                with tempfile.TemporaryDirectory() as tmp_dir:
                    path = await file.download_to_drive(
                        os.path.join(tmp_dir, "file.mp3")
                    )
                    tag_editor = music_tag.load_file(path)

                    lyrics = _first_tag_value(tag_editor, "lyrics")
                    if lyrics:
                        logger.info("SKIPPING, lyrics already present `%s`", video_id)
                        continue

                    title = _first_tag_value(tag_editor, "tracktitle")
                    artist = _first_tag_value(tag_editor, "artist")
                    album = _first_tag_value(tag_editor, "album")
                    logger.info(
                        "LOOKING UP LYRICS `%s` `%s` `%s` `%s`",
                        video_id,
                        title,
                        artist,
                        album,
                    )
                    fetched = await _find_lyrics(
                        video_id,
                        title,
                        artist,
                        album,
                        _duration_seconds(tag_editor),
                    )
                    if not fetched:
                        logger.warning("NO LYRICS FOUND `%s` `%s`", video_id, title)
                        continue

                    tag_editor["lyrics"] = fetched
                    tag_editor.save()

                    res = await context.bot.send_audio(
                        chat.id,
                        path,
                        title=title or None,
                        performer=artist or None,
                        write_timeout=6400,
                    )
                    if res.audio is None:
                        logger.warning("NO AUDIO IN UPLOAD RESPONSE `%s`", video_id)
                        continue

                    conn.execute(
                        "UPDATE tracks SET file_id = ? WHERE id = ?",
                        (res.audio.file_id, row_id),
                    )
                    conn.commit()
                    logger.info(
                        "UPDATED `%s` `%s` -> `%s`",
                        video_id,
                        file_id,
                        res.audio.file_id,
                    )
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "FAILED TO UPDATE `%s` `%s`: %s",
                    row_id,
                    video_id,
                    e,
                )
