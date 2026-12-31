import asyncio
import html
import logging
from io import BytesIO

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

import consts
import services
from handlers.error import report
from services import shazam
from services.yt_cache import CachedYTMusic as YTMusic

logger = logging.getLogger(__name__)


async def voice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message or update.edited_message
    assert message is not None
    voice = message.voice
    assert voice is not None

    status = await message.reply_text("Распознаю трек...")
    try:
        tg_file = await context.bot.get_file(voice.file_id)
        data = await tg_file.download_as_bytearray()
        shzm_track = await shazam.recognize(bytes(data))
    except Exception:
        logger.exception("Failed to download voice message for Shazam recognition")
        shzm_track = None

    if shzm_track is None:
        await status.delete()
        await message.reply_text(
            "Не удалось распознать трек 😭",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    ytmusic = YTMusic(consts.YT_MUSIC_HEADERS_PATH)
    yt_track = await search_track(ytmusic, shzm_track.title, shzm_track.artists)
    if yt_track is None:
        label = (
            f"{', '.join(shzm_track.artists)} {consts.SEP} {shzm_track.title}"
            if shzm_track.artists
            else shzm_track.title
        )
        text = f"<b>{html.escape(label)}</b>"
        await status.delete()
        await message.reply_text(
            text, parse_mode=ParseMode.HTML, disable_web_page_preview=True
        )
        return

    album_id = yt_track["album"]["id"] if yt_track["album"] is not None else ""
    album_name = yt_track["album"]["name"] if yt_track["album"] is not None else ""
    thumbnail = (
        await get_thumbnail(ytmusic, album_id, update, context) if album_id else None
    )

    label = (
        f"{', '.join(shzm_track.artists)} {consts.SEP} {shzm_track.title}"
        if shzm_track.artists
        else shzm_track.title
    )
    text = []
    text.append(f"<b>{html.escape(label)}</b>")
    if album_name:
        text.append(html.escape(album_name))
    if yt_track["year"]:
        text.append(html.escape(yt_track["year"]))
    if yt_track["duration"]:
        text.append(html.escape(yt_track["duration"]))
    text = "\n".join(text)

    keyboard = [
        [
            InlineKeyboardButton(
                f"{', '.join(a['name'] for a in yt_track['artists'])} {consts.SEP} {yt_track['title']}",
                callback_data=f"{consts.SONG_DOWNLOAD} {yt_track['videoId']} {album_id}",
            )
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await status.delete()
    if thumbnail:
        await message.reply_photo(
            photo=InputFile(BytesIO(thumbnail), filename="cover.jpg"),
            caption=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
    else:
        await message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=reply_markup,
        )


async def search_track(ytmusic: YTMusic, title: str, artists: list[str]) -> dict | None:
    query = f"{title} {artists[0]}"
    tracks = await asyncio.to_thread(ytmusic.search, query, filter="songs")
    for track in tracks:
        if track["title"] != title or "artists" not in track:
            continue
        track_artists = {a["name"] for a in track["artists"] if "name" in a}
        if track_artists & set(artists):
            return track
    return None


async def get_thumbnail(
    ytmusic: YTMusic, browse_id: str, update: Update, context: ContextTypes.DEFAULT_TYPE
) -> bytes | None:
    album = await asyncio.to_thread(ytmusic.get_album, browse_id)
    try:
        return await services.get_widest_thumbnail(album["thumbnails"])
    except Exception as e:  # noqa: BLE001
        await report(e, update, context, "WARN: не получилось найти обложку альбома")
        return None
