import unittest
from unittest.mock import AsyncMock, patch

from services.lyrics import lrclib, models, verify


def _results(*items: tuple[str, str, str]) -> list[dict[str, str]]:
    return [{"title": title, "href": href, "body": body} for title, href, body in items]


class ClassifyResultsTest(unittest.TestCase):
    def test_accepts_matching_title_and_artist(self) -> None:
        results = _results(
            (
                "The Doors - Light My Fire Lyrics | Genius",
                "https://genius.com/The-doors-light-my-fire-lyrics",
                "Light My Fire by The Doors",
            ),
        )
        verdict = verify.classify_results(results, "Light My Fire", ["The Doors"])
        self.assertTrue(verdict.is_accepted())
        self.assertEqual(verdict.positives, 1)

    def test_accepts_artist_in_snippet(self) -> None:
        results = _results(
            (
                "No Money Lyrics",
                "https://example.com/no-money",
                "No Money is sung by Hassan Bohmide.",
            ),
        )
        verdict = verify.classify_results(results, "No Money", ["Hassan Bohmide"])
        self.assertTrue(verdict.is_accepted())

    def test_accepts_the_prefix_variation(self) -> None:
        results = _results(
            (
                "The Seatbelts – Time to know~Be waltz Lyrics",
                "https://example.com/track",
                "",
            ),
        )
        verdict = verify.classify_results(
            results, "Time to Know - Be Waltz", ["Seatbelts"]
        )
        self.assertTrue(verdict.is_accepted())

    def test_accepts_transliterated_artist(self) -> None:
        results = _results(
            (
                "Крылья — Nautilus Pompilius | Last.fm",
                "https://www.last.fm/music/Nautilus+Pompilius/_/Крылья",
                "",
            ),
        )
        verdict = verify.classify_results(
            results, "Крылья", ["Наутилус Помпилиус"]
        )
        self.assertTrue(verdict.is_accepted())

    def test_rejects_misattributed_opeth_lyrics(self) -> None:
        results = _results(
            (
                "Opeth – Era Lyrics | Genius",
                "https://genius.com/Opeth-era-lyrics",
                "There's a sign in the rain",
            ),
            (
                "Opeth - Era Lyrics | AZLyrics.com",
                "https://www.azlyrics.com/lyrics/opeth/era.html",
                "",
            ),
            (
                "Opeth - Era Lyrics | Musixmatch",
                "https://www.musixmatch.com/lyrics/Opeth/Era",
                "",
            ),
        )
        verdict = verify.classify_results(results, "Marrow of the Earth", ["Opeth"])
        self.assertFalse(verdict.is_accepted())
        self.assertEqual(verdict.positives, 0)
        self.assertEqual(verdict.conflicts, 3)

    def test_rejects_when_misattributed_page_loses_to_conflicts(self) -> None:
        results = _results(
            (
                "Marrow of the Earth Lyrics — Opeth | Dork",
                "https://readdork.com/lyrics/opeth-marrow-of-the-earth",
                "",
            ),
            (
                "Opeth – Era Lyrics | Genius",
                "https://genius.com/Opeth-era-lyrics",
                "",
            ),
            (
                "Opeth - Era Lyrics | AZLyrics.com",
                "https://www.azlyrics.com/lyrics/opeth/era.html",
                "",
            ),
        )
        verdict = verify.classify_results(results, "Marrow of the Earth", ["Opeth"])
        self.assertFalse(verdict.is_accepted())
        self.assertEqual(verdict.positives, 1)
        self.assertEqual(verdict.conflicts, 2)

    def test_rejects_paul_desmond_wave_by_other_artists(self) -> None:
        results = _results(
            (
                "Frank Sinatra - Wave Lyrics | Genius",
                "https://genius.com/Frank-sinatra-wave-lyrics",
                "",
            ),
            (
                "Wave Lyrics - Antonio Carlos Jobim",
                "https://www.songlyrics.com/antonio-carlos-jobim/wave-lyrics/",
                "So close your eyes",
            ),
        )
        verdict = verify.classify_results(results, "Wave", ["Paul Desmond"])
        self.assertFalse(verdict.is_accepted())
        self.assertEqual(verdict.positives, 0)

    def test_ignores_unrelated_results(self) -> None:
        results = _results(
            (
                "Singin' in the Rain - Wikipedia",
                "https://en.wikipedia.org/wiki/Singin'_in_the_Rain",
                "Singin' in the Rain is a 1952 film.",
            ),
        )
        verdict = verify.classify_results(results, "Marrow of the Earth", ["Opeth"])
        self.assertFalse(verdict.is_accepted())
        self.assertEqual(verdict.positives, 0)
        self.assertEqual(verdict.conflicts, 0)


class BuildQueriesTest(unittest.TestCase):
    def test_uses_full_lyrics_then_first_two_lines(self) -> None:
        text = "first line\n\nsecond line\nthird line"
        queries = verify._build_queries(text)
        self.assertEqual(queries, ["first line second line third line", "first line second line"])

    def test_does_not_duplicate_short_lyrics(self) -> None:
        queries = verify._build_queries("only line")
        self.assertEqual(queries, ["only line"])

    def test_caps_query_lengths_on_word_boundaries(self) -> None:
        lines = ["word " * 100, "second " * 100]
        self.assertGreater(len(" ".join(lines)), verify.PRIMARY_QUERY_MAX_CHARS)
        queries = verify._build_queries("\n".join(lines))
        self.assertEqual(len(queries), 2)
        for query in queries:
            self.assertLessEqual(len(query), verify.PRIMARY_QUERY_MAX_CHARS)
        self.assertLessEqual(len(queries[1]), verify.FALLBACK_QUERY_MAX_CHARS)
        self.assertFalse(queries[0].endswith(" "))
        self.assertFalse(queries[1].endswith(" "))


class FetchLyricsVerificationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        lrclib._CACHE.clear()

    async def test_accepts_verified_lyrics(self) -> None:
        result = models.LyricsResult(text="some lyrics")
        with (
            patch.object(
                lrclib, "_fetch_uncached", AsyncMock(return_value=result)
            ),
            patch.object(
                verify, "verify_lyrics", AsyncMock(return_value=True)
            ) as verify_mock,
        ):
            got = await lrclib.fetch_lyrics("Title", ["Artist"])
        self.assertEqual(got, result)
        verify_mock.assert_awaited_once_with("some lyrics", "Title", ["Artist"])

    async def test_rejects_unverified_lyrics(self) -> None:
        result = models.LyricsResult(text="some lyrics")
        with (
            patch.object(
                lrclib, "_fetch_uncached", AsyncMock(return_value=result)
            ),
            patch.object(
                verify, "verify_lyrics", AsyncMock(return_value=False)
            ),
        ):
            got = await lrclib.fetch_lyrics("Title", ["Artist"])
        self.assertIsNone(got)

    async def test_verification_error_fails_closed(self) -> None:
        result = models.LyricsResult(text="some lyrics")
        with (
            patch.object(
                lrclib, "_fetch_uncached", AsyncMock(return_value=result)
            ),
            patch.object(
                verify, "verify_lyrics", AsyncMock(side_effect=RuntimeError)
            ),
        ):
            got = await lrclib.fetch_lyrics("Title", ["Artist"])
        self.assertIsNone(got)

    async def test_instrumental_skips_verification(self) -> None:
        result = models.LyricsResult(text=None, instrumental=True)
        with (
            patch.object(
                lrclib, "_fetch_uncached", AsyncMock(return_value=result)
            ),
            patch.object(verify, "verify_lyrics", AsyncMock()) as verify_mock,
        ):
            got = await lrclib.fetch_lyrics("Title", ["Artist"])
        self.assertEqual(got, result)
        verify_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
