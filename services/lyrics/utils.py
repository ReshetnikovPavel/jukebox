import re

_NOISE_BRACKETS_RE = re.compile(
    r"\s*[\(\[][^()\[\]]*\b("
    r"official\s+(?:video|audio|music\s+video)|"
    r"lyrics?|visuali[sz]er|audio|"
    r"remaster(?:ed)?(?:\s+\d{4})?|"
    r"\d{4}\s+remaster(?:ed)?|"
    r"feat\.?|ft\.?|featuring|"
    r"explicit|clean|mono|stereo"
    r")\b[^()\[\]]*[\)\]]",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(
    r"\s+[-–—]\s+(?:remaster(?:ed)?(?:\s+\d{4})?|\d{4}\s+remaster(?:ed)?|\d+)$",
    re.IGNORECASE,
)
_NON_WORD_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES_RE = re.compile(r"\s+")

_CYRILLIC_TRANSLIT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "i",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "iu",
    "я": "ia",
}


def _transliterate(text: str) -> str:
    return "".join(_CYRILLIC_TRANSLIT.get(char, char) for char in text)


def normalize(text: str) -> str:
    text = text.casefold().replace("ё", "е").replace("&", " and ")
    text = _NON_WORD_RE.sub(" ", text)
    text = _SPACES_RE.sub(" ", text).strip()
    return _transliterate(text)


def dedup(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = normalize(value)
        if key and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def strip_title_noise(title: str) -> str:
    cleaned = _NOISE_BRACKETS_RE.sub("", title)
    cleaned = _TRAILING_NOISE_RE.sub("", cleaned)
    return cleaned.strip() or title.strip()


def title_candidates(title: str) -> list[str]:
    return dedup([strip_title_noise(title), title.strip()])


def artist_candidates(artists: list[str]) -> list[str]:
    cleaned = [artist.strip() for artist in artists if artist and artist.strip()]
    if not cleaned:
        return []
    candidates = [cleaned[0], " & ".join(cleaned), ", ".join(cleaned), *cleaned[1:]]
    return dedup(candidates)
