import unittest
from urllib.parse import parse_qs, urlsplit

from roamkeep.release_meta import ReleaseMetadata


MBID = "93bcd5d2-aab3-48cc-a1d5-59c26e584b0e"
RELEASE = "92bcd5d2-aab3-48cc-a1d5-59c26e584b0e"
OTHER = "91bcd5d2-aab3-48cc-a1d5-59c26e584b0e"


class Fake:
    def __init__(self, numbers):
        self.numbers = numbers
        self.calls = 0
        self.truncated = False
        self.recording = MBID

    def __call__(self, url):
        self.calls += 1
        request = urlsplit(url)
        if request.path.endswith("/release"):
            assert parse_qs(request.query)["recording"] == [MBID]
            return {"release-count": len(self.numbers) + int(self.truncated),
                    "releases": [self.edition(r) for r in self.numbers]}
        ident = request.path.split("/")[-1]
        return self.edition(ident) | {
            "artist-credit": [{"name": "Artist A", "joinphrase": " & "}, {"name": "Artist B"}],
            "media": [{"position": 1, "tracks": [{"number": self.numbers[ident], "position": 3,
                                               "recording": {"id": self.recording}}]}],
        }

    @staticmethod
    def edition(ident):
        return {"id": ident, "status": "Official", "title": "Café Album"}


class ReleaseMetadataTests(unittest.TestCase):
    def test_lookup_uses_album_artist_and_printed_number_and_caches(self):
        fake = Fake({RELEASE: "04", OTHER: "4"})
        service = ReleaseMetadata(get=fake)
        self.assertEqual(service.lookup(MBID, "Cafe\u0301  album"),
                         {"album_artist": "Artist A & Artist B", "track": "4", "disc": "1", "disctotal": "1"})
        self.assertEqual(service.lookup(MBID, "Café Album")["track"], "4")
        self.assertEqual(fake.calls, 3)

    def test_conflicting_editions_discard_track_number(self):
        self.assertNotIn("track", ReleaseMetadata(get=Fake({RELEASE: "4", OTHER: "5"})).lookup(MBID, "Café Album"))

    def test_never_uses_numeric_position_for_non_numeric_track_number(self):
        self.assertNotIn("track", ReleaseMetadata(get=Fake({RELEASE: "A4"})).lookup(MBID, "Café Album"))

    def test_recording_and_normalized_album_must_match(self):
        fake = Fake({RELEASE: "4"})
        service = ReleaseMetadata(get=fake)
        self.assertEqual(service.lookup(MBID, "Café Album (Deluxe)"), {})
        fake.recording = OTHER
        self.assertEqual(service.lookup(MBID, "Café Album"), {})

    def test_verified_album_can_be_on_second_page(self):
        fake = Fake({RELEASE: "4"})
        def pages(url):
            request = urlsplit(url)
            if request.path.endswith("/release"):
                offset = int(parse_qs(request.query).get("offset", ["0"])[0])
                rows = [fake.edition(RELEASE)] if offset == 100 else [{"title": "Other Album"}] * 100
                return {"release-count": 101, "release-offset": offset, "releases": rows}
            return fake(url)
        self.assertEqual(ReleaseMetadata(get=pages).lookup(MBID, "Cafe\u0301 Album")["track"], "4")

    def test_truncated_list_abstains(self):
        fake = Fake({RELEASE: "4"})
        fake.truncated = True
        self.assertEqual(ReleaseMetadata(get=fake).lookup(MBID, "Café Album"), {})


if __name__ == "__main__":
    unittest.main()
