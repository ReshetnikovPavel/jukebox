import html

from telegram import Bot
from telegram.constants import ParseMode

import consts
import utils
from services.lyrics import models


async def send_lyrics(
    lyrics: models.LyricsResult | None,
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
