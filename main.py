import logging
import os
from collections.abc import Callable
from typing import Any

import dotenv
import httpx
from telegram import Update
from telegram.ext import (
    AIORateLimiter,
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

import consts
import handlers
import handlers.albums
import handlers.artists
import handlers.lyrics
import handlers.songs
import handlers.video
from repos import track_files

logger = logging.getLogger(__name__)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logging.getLogger("ddgs").setLevel(logging.WARNING)
logging.getLogger("primp").setLevel(logging.WARNING)

CONNECT_TIMEOUT = 15.0
READ_TIMEOUT = 30.0
POOL_TIMEOUT = 10.0
CONNECTION_RETRIES = 3


def make_request(connection_pool_size: int) -> HTTPXRequest:
    """Build a request with longer timeouts and retries for unstable connections."""
    return HTTPXRequest(
        connection_pool_size=connection_pool_size,
        connect_timeout=CONNECT_TIMEOUT,
        read_timeout=READ_TIMEOUT,
        write_timeout=READ_TIMEOUT,
        pool_timeout=POOL_TIMEOUT,
        httpx_kwargs={
            "transport": httpx.AsyncHTTPTransport(
                retries=CONNECTION_RETRIES,
                limits=httpx.Limits(max_connections=connection_pool_size),
            )
        },
    )


def add_query_handler(
    application: Application,
    command: str,
    handler: Callable[[Update, ContextTypes.DEFAULT_TYPE], Any],
) -> None:
    application.add_handler(
        ConversationHandler(
            entry_points=[CommandHandler(command, handler)],
            states={
                consts.CONVERSATION_HANDLER_REPEAT: [
                    CommandHandler(command, handler),
                    MessageHandler(filters.TEXT & (~filters.COMMAND), handler),
                ]
            },
            fallbacks=[
                MessageHandler(filters.ALL, handlers.cancel_search_handler),
            ],
        )
    )


if __name__ == "__main__":
    if not dotenv.load_dotenv():
        logger.info(".env file not found, using system environment variables")
    token = os.environ.get(consts.TG_TOKEN_VAR)
    if token is None:
        raise RuntimeError(f"{consts.TG_TOKEN_VAR} env variable is not present")

    track_files.init_db()

    application = (
        ApplicationBuilder()
        .token(token)
        .concurrent_updates(True)
        .rate_limiter(AIORateLimiter())
        .request(make_request(256))
        .get_updates_request(make_request(1))
        .build()
    )

    application.add_error_handler(handlers.error_handler)
    add_query_handler(application, consts.TRACK_COMMAND, handlers.songs.search_handler)
    add_query_handler(application, consts.LYRICS_COMMAND, handlers.lyrics.search_handler)
    add_query_handler(application, consts.VIDEO_COMMAND, handlers.video.search_handler)
    add_query_handler(application, consts.ALBUM_COMMAND, handlers.albums.search_handler)
    add_query_handler(application, consts.ARTIST_COMMAND, handlers.artists.search_handler)

    application.add_handler(CommandHandler(consts.START_COMMAND, handlers.start_handler))
    application.add_handler(CommandHandler(consts.HELP_COMMAND, handlers.help_handler))
    application.add_handler(MessageHandler(filters.VOICE, handlers.songs.voice_handler))
    application.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handlers.message_handler))
    application.add_handler(CallbackQueryHandler(handlers.callback_handler))

    if os.environ.get("MIGRATION") == "true":
        application.add_handler(CommandHandler(consts.MIGRATE_COMMAND, handlers.migration_handler))
    else:
        logger.info("MIGRATION variable is not set to true")

    application.run_polling()
