import unittest

from roamkeep.archive.layout import ArchiveLayout


class ArchiveLayoutTests(unittest.TestCase):
    def test_template_and_multidisc(self):
        layout = ArchiveLayout("{album}/{artist}/{track_prefix}{title}")
        self.assertEqual(
            layout.path({"disc": "1/2", "track": "3"}, ".mp3", title="Track", artist="Singer", album="Record"),
            "Library/Record/Singer/01-03 - Track.mp3",
        )
