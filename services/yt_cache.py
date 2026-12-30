from ytmusicapi import YTMusic

from services.cache import TTLCache, cache_methods

_YT_CACHE = TTLCache(ttl=300, max_size=200)


@cache_methods(
    [
        "get_album",
        "get_artist",
        "get_artist_albums",
        "get_lyrics",
        "get_playlist",
        "get_watch_playlist",
        "search",
    ],
    cache=_YT_CACHE,
)
class CachedYTMusic(YTMusic):
    pass
