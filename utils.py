import os
import re
import threading
from contextlib import contextmanager
from typing import Any

import telegram
import yt_dlp
from telegram import CallbackQuery, Message

import consts

# yt-dlp loads the cookie jar on construction and writes it back to the shared
# cookiefile on close. That write is not atomic, so concurrent instances could
# read a partially written file or overwrite each other's refreshed cookies.
# Serialize construction/close while still allowing downloads to run in parallel.
_COOKIE_LOCK = threading.Lock()


@contextmanager
def ytdl(opts: dict):
    with _COOKIE_LOCK:
        instance = yt_dlp.YoutubeDL(opts)
    try:
        yield instance
    finally:
        with _COOKIE_LOCK:
            instance.close()


def default_yt_dlp_opts() -> dict:
    return {
        "js_runtimes": {"deno": {}, "node": {}},
        "cookiefile": consts.YT_COOKIES_PATH,
        "extractor_args": {
            "youtubepot-bgutilhttp": {
                "base_url": [
                    os.environ.get(
                        consts.BGUTIL_PROVIDER_URL_VAR, "http://127.0.0.1:4416"
                    )
                ],
            },
        },
    }


def mp3_yt_dlp_opts() -> dict:
    return {
        "format": "ba[acodec^=mp3]/ba/b",
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "5",
            }
        ],
    }


def split_command(s: str) -> tuple[str | None, str]:
    if s.startswith("/"):
        splits = s.split(maxsplit=1)
        if len(splits) == 1:
            return (splits[0].strip(), "")
        else:
            return (splits[0].strip(), splits[1].strip())
    return (None, s.strip())


def chunks(s: str, chunk_len: int) -> list[str]:
    assert chunk_len >= 0
    return [s[i : i + chunk_len] for i in range(0, len(s), chunk_len)]


async def send_long_message(
    bot: telegram.Bot, chat_id: int | str, text: str, **kwargs
) -> None:
    for chunk in chunks(text, 4096):
        await bot.send_message(chat_id, chunk, **kwargs)


def get_selected_button_text(callback_query: CallbackQuery, id: str) -> str | None:
    message = callback_query.message
    assert message is not None
    assert isinstance(message, Message)

    reply_markup = message.reply_markup
    assert reply_markup is not None

    for line in reply_markup.inline_keyboard:
        button = line[0]
        data = button.callback_data
        assert isinstance(data, str)

        if data.find(id) != -1:
            return button.text


def get_performer_and_title_from_reply(message: Message) -> tuple[str, str] | None:
    reply = message.reply_to_message
    if reply is None:
        return None
    audio = reply.audio
    if audio is None:
        return None
    title = audio.title
    performer = audio.performer

    if audio.file_name and (title is None or performer is None):
        name, _ext = os.path.splitext(audio.file_name)
        for sep in [consts.SEP, "-"]:
            if sep in name:
                parts = name.split(sep, maxsplit=1)
                performer = performer or parts[0].strip()
                title = title or parts[1].strip()
                break

    if title is None or performer is None:
        return None

    return performer, title


def get_song_from_search_response(
    tracks: list[dict[str, Any]],
    artist: str,
    title: str,
) -> dict[str, Any] | None:
    artists = set(artist.split(", "))
    for track in tracks:
        track_artists = {a["name"] for a in track["artists"]}
        if track["title"] == title and track_artists == artists:
            return track


def sanitize_filename(name: str, default: str) -> str:
    return name.replace("/", "-").replace("\\", "-") or default


def collapse_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def contains_phrase(haystack: str, needle: str) -> bool:
    if not needle:
        return False
    return f" {needle} " in f" {haystack} "
