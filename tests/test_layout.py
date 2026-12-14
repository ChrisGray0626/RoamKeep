import unittest

from roamkeep.layout import ArchiveLayout, DEFAULT_ARCHIVE_PATH


class ArchiveLayoutTests(unittest.TestCase):
    def test_default_prefers_album_artist_but_ignores_track_number(self):
        layout = ArchiveLayout(DEFAULT_ARCHIVE_PATH)
        self.assertEqual(
            layout.path({"album_artist": "Release Artist", "TRACKNUMBER": "7/14"}, ".flac",
                        artist="Singer", album="Record", title="Track"),
            "Library/Release Artist - Record/Track.flac",
        )

    def test_template_and_multidisc(self):
        layout = ArchiveLayout("{album}/{artist}/{track_prefix}{title}")
        self.assertEqual(
            layout.path({"disc": "1/2", "track": "3"}, ".mp3", title="Track", artist="Singer", album="Record"),
            "Library/Record/Singer/01-03 - Track.mp3",
        )

    def test_unknown_track_is_not_guessed_and_separators_are_safe(self):
        layout = ArchiveLayout(DEFAULT_ARCHIVE_PATH)
        self.assertEqual(
            layout.path({}, ".flac", title="A/B?", artist="Singer", album="Record"),
            "Library/Singer - Record/A_B_.flac",
        )

    def test_rejects_absolute_unsafe_or_unknown_template(self):
        for template in ("/abs/{title}", "../{title}", "C:/abs/{title}", "{title.name}", "{unknown}"):
            with self.subTest(template=template), self.assertRaises(ValueError):
                ArchiveLayout(template)
