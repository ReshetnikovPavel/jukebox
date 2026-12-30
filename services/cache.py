import functools
import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Hashable
from dataclasses import dataclass
from typing import Any

MISSING: Any = object()


@dataclass
class _Entry:
    expires_at: float
    value: Any


class TTLCache:
    def __init__(self, ttl: float, max_size: int = 200) -> None:
        if ttl <= 0:
            raise ValueError("ttl must be positive")
        if max_size <= 0:
            raise ValueError("max_size must be positive")
        self._ttl = ttl
        self._max_size = max_size
        self._entries: OrderedDict[Hashable, _Entry] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> Any:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return MISSING
            if entry.expires_at <= time.monotonic():
                del self._entries[key]
                return MISSING
            self._entries.move_to_end(key)
            return entry.value

    def set(self, key: Hashable, value: Any, ttl: float | None = None) -> None:
        entry_ttl = self._ttl if ttl is None else ttl
        if entry_ttl <= 0:
            raise ValueError("ttl must be positive")
        expires_at = time.monotonic() + entry_ttl
        with self._lock:
            if key in self._entries:
                del self._entries[key]
            elif len(self._entries) >= self._max_size:
                self._entries.popitem(last=False)
            self._entries[key] = _Entry(expires_at, value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def _make_key(method_name: str, args: tuple, kwargs: dict) -> str:
    data = {
        "method": method_name,
        "args": args,
        "kwargs": tuple(sorted(kwargs.items())),
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def cache_methods(methods: list[str], cache: TTLCache | None = None):
    shared_cache = cache or TTLCache(ttl=300, max_size=200)

    def decorator(cls: type) -> type:
        for method_name in methods:
            original_method = getattr(cls, method_name)
            if not callable(original_method):
                continue
            full_name = f"{cls.__qualname__}.{method_name}"

            @functools.wraps(original_method)
            def cached_method(
                self,
                *args,
                _method_name: str = full_name,
                _original_method: Any = original_method,
                **kwargs,
            ):
                key = _make_key(_method_name, args, kwargs)
                cached = shared_cache.get(key)
                if cached is not MISSING:
                    return cached
                result = _original_method(self, *args, **kwargs)
                shared_cache.set(key, result)
                return result

            setattr(cls, method_name, cached_method)

        return cls

    return decorator
