import asyncio
import json
import logging
import os
import tempfile
from contextlib import asynccontextmanager
from types import AsyncGeneratorType

import youtube_title_parse
import yt_dlp
from telegram import Update
from telegram.ext import ContextTypes

import consts
import handlers
import services
import utils
from repos import track_files
from services.metadata import TrackMetadata

logger = logging.getLogger(__name__)

# YouTube can intermittently return no audio formats (for example when the PO
# token provider is briefly unavailable). A fresh YoutubeDL instance re-checks
# the provider, so retrying usually recovers the track.
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY = 5.0


async def download_and_send_track(
    video_id: str,
    browse_id: str | None,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    artist: str | None = None,
    title: str | None = None,
    parse_video_title: bool = False,
) -> None:
    if file_id := await track_files.get_file_id(video_id, browse_id):
        await context.bot.send_audio(chat_id, file_id)
        return

    try:
        metadata = await services.get_metadata(video_id, browse_id)
        browse_id = metadata.browse_id
    except Exception as e:  # noqa: BLE001
        await context.bot.send_message(chat_id, "Не получилось найти метадату 😭")
        await handlers.error.report(e, update, context, "WARN: Unable to get metadata, skipping")
        metadata = None

    if metadata and (file_id := await track_files.get_file_id(video_id, browse_id)):
        await context.bot.send_audio(chat_id, file_id)
        return

    (artist, title) = __get_artist_title(metadata, title, artist, parse_video_title)
    if metadata:
        metadata.artist = artist
        metadata.title = title

    assert title is not None
    assert artist is not None
    async with download_track(video_id, artist, title, update, context) as audio_path:
        has_written_metadata = False
        try:
            if metadata:
                services.write_metadata(metadata, audio_path)
                has_written_metadata = True
        except Exception as e:  # noqa: BLE001
            await context.bot.send_message(
                chat_id, "Трек загрузился, но не получилось записать метадату 😭"
            )
            await handlers.error.report(e, update, context, "WARN: Unable to write metadata, skipping")

        res = await context.bot.send_audio(
            chat_id, audio_path, title=title, performer=artist, write_timeout=6400
        )
        assert res.audio is not None
        if has_written_metadata:
            await track_files.save_file_id(video_id, browse_id, res.audio.file_id)


def __get_artist_title(
    metadata: TrackMetadata | None,
    title: str | None,
    artist: str | None,
    parse_video_title: bool,
) -> tuple[str, str]:
    if metadata is not None and not metadata.is_video:
        return (metadata.artist, metadata.title)

    if metadata is not None:
        artist = metadata.artist
        title = metadata.title

    if parse_video_title and (
        parse_result := youtube_title_parse.get_artist_title(title)
    ):
        return parse_result

    assert artist is not None
    assert title is not None
    return (artist, title)


DOWNLOAD_SEMAPHORE = asyncio.Semaphore(2)


async def _download_audio(link: str, opts: dict) -> None:
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            async with DOWNLOAD_SEMAPHORE:
                with utils.ytdl(opts) as ytdl:
                    await asyncio.to_thread(ytdl.download, link)
            return
        except yt_dlp.utils.DownloadError as e:
            if attempt == DOWNLOAD_ATTEMPTS:
                raise
            delay = DOWNLOAD_RETRY_DELAY * attempt
            logger.warning(
                "Download attempt %d/%d failed for %s, retrying in %.0fs: %s",
                attempt,
                DOWNLOAD_ATTEMPTS,
                link,
                delay,
                e,
            )
            await asyncio.sleep(delay)


@asynccontextmanager
async def download_track(
    video_id: str,
    artist: str,
    title: str,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> AsyncGeneratorType[str]:
    chat = update.effective_chat
    assert chat is not None

    download_message = await context.bot.send_message(
        chat.id, f"Загружаю трек {artist} {consts.SEP} {title}"
    )

    try:
        link = f"https://music.youtube.com/watch?v={video_id}"
        filename_without_ext = utils.sanitize_filename(f"{artist} - {title}", "audio")
        with tempfile.TemporaryDirectory() as tmp_dir:
            outtmpl = os.path.join(tmp_dir, f"{filename_without_ext}.%(ext)s")
            opts = {
                "outtmpl": outtmpl,
                **utils.mp3_yt_dlp_opts(),
                **utils.default_yt_dlp_opts(),
            }

            await _download_audio(link, opts)

            mp3_path = os.path.join(tmp_dir, f"{filename_without_ext}.mp3")
            yield mp3_path
    finally:
        await download_message.delete()


async def download_and_send_audio_from_video(
    link: str,
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
) -> None:
    download_message = await context.bot.send_message(
        chat_id, "Скачиваю аудио из видео"
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        outtmpl = os.path.join(tmp_dir, "audio.%(ext)s")
        opts = {
            "outtmpl": outtmpl,
            "writeinfojson": True,
            "noplaylist": True,
            **utils.mp3_yt_dlp_opts(),
            **utils.default_yt_dlp_opts(),
        }

        await _download_audio(link, opts)

        def _read_metadata() -> dict:
            with open(os.path.join(tmp_dir, "audio.info.json")) as f:
                return json.load(f)

        metadata = await asyncio.to_thread(_read_metadata)
        title = metadata["title"]
        performer = metadata["uploader"]

        await context.bot.send_audio(
            chat_id, os.path.join(tmp_dir, "audio.mp3"), title=title, performer=performer
        )

    await download_message.delete()
