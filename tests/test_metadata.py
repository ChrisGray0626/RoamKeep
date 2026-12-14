import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from roamkeep.metadata import add_album_artist, add_cover, lyrics_for, public_cover_url
from roamkeep.sources import Audio, GoMusic, probe


class LyricsTests(unittest.TestCase):
    def test_cover_restricted_to_provider_cdn(self):
        official = 'https://p1.music.126.net/example.jpg'
        self.assertEqual(public_cover_url('netease', official), official)
        for bad in ('http://127.0.0.1/a', 'https://music.126.net.evil.test/a',
                    'https://p1.music.126.net:8080/a', 'https://u@p1.music.126.net/a'):
            self.assertEqual(public_cover_url('netease', bad), '')
        self.assertEqual(public_cover_url('qq', official), '')

    @patch('roamkeep.metadata.json_get')
    def test_timed_lyrics_and_original_id(self, request):
        request.return_value = {'code': 200, 'data': {'lyric': '\ufeff[00:01.25]文字\r\n'}}
        args = {'id': '111', 'source': 'netease'}
        self.assertEqual(lyrics_for('http://api.local', args), '[00:01.25]文字\n')
        request.assert_called_once_with('http://api.local/api/v1/music/lyric', args, 6)
        request.return_value = {'code': 200, 'data': {'lyric': 'plain text'}}
        self.assertEqual(lyrics_for('http://api.local', args), '')
        request.side_effect = TimeoutError
        self.assertEqual(lyrics_for('http://api.local', args), '')


class AlbumArtistTests(unittest.TestCase):
    @patch('roamkeep.sources.json_get')
    def test_album_artist_same_source_id_name_only_and_cached(self, request):
        match = {'source': 'qq', 'album_id': 'MID', 'album': 'Exact Album'}
        source = GoMusic('http://api.local', 'qq', Path('.'))
        def row(platform, ident, name, artist):
            return {'source': platform, 'id': ident, 'name': name, 'creator': artist,
                    'extra': {'album_id': 'MID'}}
        rows = [row('netease', 'MID', 'Exact Album', 'Wrong provider'),
                row('qq', 'Other', 'Exact Album', 'Wrong release'),
                row('qq', 'MID', 'Wrong Name', 'Wrong album'),
                row('qq', 'MID', ' exact  album ', 'Album Artist')]
        request.return_value = {'code': 200, 'data': {'albums': rows}}
        self.assertEqual(source.album_artist_for(match), 'Album Artist')
        self.assertEqual(source.album_artist_for(match), 'Album Artist')
        request.assert_called_once_with('http://api.local/api/v1/music/search',
                                        {'q': 'Exact Album', 'type': 'album', 'sources': ['qq']}, 6)
        source.album_artists.clear()
        rows.append(row('qq', 'MID', 'Exact Album', 'Conflicting Artist'))
        self.assertEqual(source.album_artist_for(match), '')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires FFmpeg and FFprobe')
class CoverTests(unittest.TestCase):
    def run_ffmpeg(self, *args):
        return subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)],
                              check=True, capture_output=True).stdout

    def test_flac_mp3_preserve_audio_and_original_tags(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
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
                          patch('roamkeep.sources.lyrics_for', return_value='')):
                        material = source.enrich(Audio(tagged, 'song' + ext), {'source': 'qq', 'album_id': 'ID'})
                        album_request.assert_not_called()
                        self.assertEqual(material.path, tagged)
                    enriched = tagged
                    self.assertTrue(self.run_ffmpeg('-i', enriched, '-map', '0:v:0', '-f', 'hash', '-'))
                    with patch('builtins.open', side_effect=AssertionError('artwork already exists')):
                        self.assertEqual(add_cover(enriched, ext, 'https://example.test/no', None), enriched)

    def test_exact_catalogue_album_id_namespaced_and_existing_tags_win(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            tmp = Path(tmp)
            track = tmp / 'fixture.flac'
            self.run_ffmpeg('-f', 'lavfi', '-i', 'sine=duration=1', '-metadata', 'date=2024', track)
            part = track.with_suffix('.part')
            track.rename(part)
            source = GoMusic('http://api.local', 'netease', tmp)
            row = {'id': '111', 'album_id': '12345', 'source': 'netease', 'duration': 1,
                   'name': 'Title', 'artist': 'Artist', 'album': 'Album'}
            candidate = SimpleNamespace(title='Title', artist='Artist', album='Album', duration=1)
            with patch('roamkeep.sources.fetch', return_value=part):
                audio = source.download(row, 'lossless')
            tags = probe(audio.path)[3]
            self.assertEqual(tags['netease_album_id'], '12345')
            self.assertEqual(tags['date'], '2024')
            self.assertEqual(tags['album'], 'Album')
            self.assertNotIn('track', tags)
            self.assertNotIn('disc', tags)

    def test_bad_image_keeps_original_unchanged(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            track = Path(tmp) / 'song.flac'
            self.run_ffmpeg('-f', 'lavfi', '-i', 'sine=duration=1', track)
            before = track.read_bytes()
            result = add_cover(track, '.flac', 'https://example.test/no', lambda *_, **__: io.BytesIO(b'<html>'))
            self.assertEqual(result.read_bytes(), before)
