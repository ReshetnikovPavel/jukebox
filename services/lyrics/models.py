from dataclasses import dataclass


@dataclass(frozen=True)
class LyricsResult:
    text: str | None
    instrumental: bool = False
