from urllib.parse import urlsplit, urlunsplit

import validators
from telegram import Update
from telegram.ext import ContextTypes
from yt_dlp.extractor.youtube import YoutubeIE

import services


async def download_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    assert chat is not None

    message = update.message or update.edited_message
    assert message is not None

    url = message.text
    assert url is not None
    assert validators.url(url)

    parts = urlsplit(url)
    normalized = urlunsplit(("https", parts.hostname, parts.path, parts.query, ""))
    if match := YoutubeIE._match_valid_url(normalized):
        video_id = match.group("id")
        await services.download_and_send_track(
            video_id,
            None,
            update,
            context,
            chat.id,
            parse_video_title=parts.hostname != "music.youtube.com",
        )
    else:
        await context.bot.send_message(
            chat.id, "Простите, я могу скачивать по ссылке только c Youtube 😭"
        )
