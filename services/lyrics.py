import asyncio
import html
import typing

from telegram import Bot
from telegram.constants import ParseMode
from ytmusicapi.models import Lyrics

import consts
import utils
from services.lrclib import LyricsResult, fetch_lyrics
from services.yt_cache import CachedYTMusic as YTMusic


async def get_lyrics_from_video_id(
    ytmusic: YTMusic, video_id: str
) -> LyricsResult | None:
    watch_playlist = await asyncio.to_thread(
        ytmusic.get_watch_playlist, video_id, limit=1
    )
    return await get_lyrics_from_playlist(ytmusic, watch_playlist)


async def get_lyrics_from_playlist(
    ytmusic: YTMusic, watch_playlist: dict
) -> LyricsResult | None:
    lyrics_id = watch_playlist["lyrics"]
    if lyrics_id is not None:
        assert isinstance(lyrics_id, str)
        lyrics = await asyncio.to_thread(
            ytmusic.get_lyrics, lyrics_id, timestamps=False
        )
        if lyrics is not None:
            text = typing.cast(Lyrics, lyrics)["lyrics"]
            if text:
                return LyricsResult(text=text)

    tracks = watch_playlist.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        return None
    track = tracks[0]
    if not isinstance(track, dict):
        return None

    return await fetch_lyrics(
        title=str(track.get("title") or ""),
        artists=[str(artist["name"]) for artist in track.get("artists", [])],
        album=_album_name(track),
        duration=_parse_duration(track),
    )


def _album_name(track: dict) -> str | None:
    album = track.get("album")
    if isinstance(album, dict):
        name = album.get("name")
        return str(name) if name else None
    if isinstance(album, str) and album:
        return album
    return None


def _parse_duration(track: dict) -> int | None:
    seconds = track.get("duration_seconds")
    if isinstance(seconds, (int, float)):
        return int(seconds)

    length = track.get("length")
    if not isinstance(length, str):
        return None
    parts = length.split(":")
    if not 2 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        return None
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


async def send_lyrics(
    lyrics: LyricsResult | None,
    artists: str,
    title: str,
    bot: Bot,
    chat_id: int,
):
    artists_title_str = f"{artists} {consts.SEP} {title}"
    escaped = html.escape(artists_title_str)

    if lyrics is None or (not lyrics.instrumental and not lyrics.text):
        await bot.send_message(
            chat_id,
            f"У <b>{escaped}</b> нет слов в источнике 😭",
            parse_mode=ParseMode.HTML,
        )
        return

    if lyrics.instrumental:
        await bot.send_message(
            chat_id,
            f"<b>{escaped}</b> - инструментальный трек",
            parse_mode=ParseMode.HTML,
        )
        return

    assert lyrics.text is not None
    text = f"<b>{escaped}</b>\n\n{html.escape(lyrics.text)}"
    await utils.send_long_message(bot, chat_id, text, parse_mode=ParseMode.HTML)
