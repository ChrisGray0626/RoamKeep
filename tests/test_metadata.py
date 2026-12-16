import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from roamkeep.discovery.download.track_metadata import add_album_artist, add_cover, public_cover_url
from roamkeep.common.audio import probe
from roamkeep.discovery.types import Audio
from roamkeep.discovery.download.go_music import GoMusic


class CoverURLTests(unittest.TestCase):
    def test_cover_restricted_to_provider_cdn(self):
        official = 'https://p1.music.126.net/example.jpg'
        self.assertEqual(public_cover_url('netease', official), official)
        for bad in ('http://127.0.0.1/a', 'https://music.126.net.evil.test/a',
                    'https://p1.music.126.net:8080/a', 'https://u@p1.music.126.net/a'):
            self.assertEqual(public_cover_url('netease', bad), '')
        self.assertEqual(public_cover_url('qq', official), '')

@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires FFmpeg and FFprobe')
class CoverTests(unittest.TestCase):
    def run_ffmpeg(self, *args):
        return subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)],
                              check=True, capture_output=True).stdout

    def test_flac_mp3_preserve_audio_and_original_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cover = tmp / 'cover.png'
            self.run_ffmpeg('-f', 'lavfi', '-i', 'color=c=red:s=32x32:d=0.04',
                            '-frames:v', '1', '-threads', '1', cover)
            for ext in ('.flac', '.mp3'):
                with self.subTest(ext=ext):
                    track = tmp / ('song' + ext)
                    self.run_ffmpeg('-f', 'lavfi', '-i', 'sine=duration=1', '-metadata',
                                    'title=Original', '-metadata', 'date=2024', track)
                    before = self.run_ffmpeg('-i', track, '-map', '0:a:0', '-c', 'copy', '-f', 'hash', '-')
                    enriched = add_cover(track, ext, 'https://example.test/cover.png',
                                         lambda *_, **__: io.BytesIO(cover.read_bytes()))
                    self.assertNotEqual(enriched, track)
                    after = self.run_ffmpeg('-i', enriched, '-map', '0:a:0', '-c', 'copy', '-f', 'hash', '-')
                    self.assertEqual(before, after)
                    self.assertEqual(probe(enriched)[3]['title'], 'Original')
                    self.assertEqual(probe(enriched)[3]['date'], '2024')
                    before_picture = self.run_ffmpeg('-i', enriched, '-map', '0:v:0', '-c', 'copy', '-f', 'hash', '-')
                    tagged = add_album_artist(enriched, ext, 'Artiste Ensemble')
                    self.assertEqual(probe(tagged)[3].get('album_artist'), 'Artiste Ensemble')
                    self.assertEqual(self.run_ffmpeg('-i', tagged, '-map', '0:a:0', '-c', 'copy', '-f', 'hash', '-'), before)
                    self.assertEqual(self.run_ffmpeg('-i', tagged, '-map', '0:v:0', '-c', 'copy', '-f', 'hash', '-'), before_picture)
                    source = GoMusic('http://api.local', 'qq', tmp)
                    with (patch.object(source, 'album_artist_for') as album_request,
                          patch('roamkeep.discovery.download.go_music.lyrics_for', return_value='')):
                        material = source.enrich(Audio(tagged, 'song' + ext), {'source': 'qq', 'album_id': 'ID'})
                        album_request.assert_not_called()
                        self.assertEqual(material.path, tagged)
                    enriched = tagged
                    self.assertTrue(self.run_ffmpeg('-i', enriched, '-map', '0:v:0', '-f', 'hash', '-'))
                    with patch('builtins.open', side_effect=AssertionError('artwork already exists')):
                        self.assertEqual(add_cover(enriched, ext, 'https://example.test/no', None), enriched)
