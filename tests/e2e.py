import hashlib, json, os, pathlib, socket, sqlite3, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlparse, parse_qs
from urllib.request import Request, urlopen
exe=[sys.executable, "-m", "roamkeep"] if sys.argv[1]=="--python" else [str(pathlib.Path(sys.argv[1]).resolve())]
recid="93bcd5d2-aab3-48cc-a1d5-59c26e584b0e"
pid="ccf95035-d37a-4e0a-b2a9-47144f1f773a"
title="Verified RoamKeep Test Track"
artist="RoamKeep Fixture"
album="Test Album"
duration=75
album_artist="RoamKeep Album Artist"
custom_layout="--custom-layout" in sys.argv
with_lyrics="--with-lyrics" in sys.argv or "--expire" in sys.argv
lrc_text="[00:01.00]RoamKeep fixture lyric"
provider_failover="--provider-failover" in sys.argv
use_go_music="--go-music" in sys.argv or provider_failover
relaxed = "--relaxed-match" in sys.argv
assert not relaxed or use_go_music
source_mbid = "93bcd5d2-aab3-48cc-a1d5-59c26e584b0f" if relaxed else recid
use_jamendo="--jamendo-live-audio" in sys.argv
use_real_go="--go-live-audio" in sys.argv
live_audio=use_jamendo or use_real_go
jamendo_download="https://prod-1.storage.jamendo.com/download/track/1848357/mp32/"
providers=["qq","migu","kugou","kuwo"] if provider_failover else ["netease"]
cache_rel="Intake/New" if "--custom-dirs" in sys.argv else "Cache/Discovery"
library_rel="Saved" if "--custom-dirs" in sys.argv else "Library"
reuse="--reuse" in sys.argv
separate_libraries="--separate-libraries" in sys.argv
stream_attempts=[]
if live_audio:
 title, artist, album, duration="mañana será tarde","fankel","mañana será tarde",272
if use_real_go:
 # Use the official sample that explicitly permits downloads; no user credentials
 # and no general go-music-api Jamendo switch are needed for this positive control.
 go_origin=os.environ["GO_MUSIC_TEST_URL"].rstrip("/")
 query=urlencode({"q":artist+" "+title,"type":"song","sources":"jamendo"})
 with urlopen(go_origin+"/api/v1/music/search?"+query,timeout=35) as result:
  rows=json.load(result)["data"]["songs"]
 candidate=next(row for row in rows if row["id"]=="1848357" and row["source"]=="jamendo")
 assert (candidate["name"],candidate["artist"],candidate["album"],candidate["duration"])==(title,artist,album,duration)
 go_audio=go_origin+"/api/v1/music/stream?"+urlencode({
  "id":candidate["id"],"source":"jamendo","quality":"standard","name":title,"artist":artist,
  "album":album,"duration":duration})
recommended_title = title + " (Live)" if relaxed else title
recommended_artist = artist.replace(" ", " - ") if relaxed else artist
recommended_album = "Different recommended release" if relaxed else album
recommended_duration = duration + 55 if relaxed else duration
base=None
d=pathlib.Path(tempfile.mkdtemp(prefix="roamkeep-e2e-"))
for path in ("music/"+cache_rel,"music/"+library_rel,"inbox","state","navidrome"):
 (d/path).mkdir(parents=True)
def make_audio(path,title,frequency,mbid=None):
 command=["ffmpeg","-y","-v","error","-f","lavfi","-i",f"sine=frequency={frequency}:duration=75","-metadata",f"TITLE={title}","-metadata",f"ARTIST={artist}","-metadata",f"ALBUM={album}"]
 if mbid:
  command+=["-metadata",f"MUSICBRAINZ_TRACKID={mbid}","-metadata",f"album_artist={album_artist}",
            "-metadata","track=3/12"]
 subprocess.run(command+[str(path)],check=True)
inbox=d/"inbox"/recid/("candidate.ogg" if use_real_go else "candidate.mp3" if use_jamendo else "candidate.flac")
inbox.parent.mkdir()
if live_audio:
 # Official Jamendo API example, audiodownload_allowed=true. Test data only.
 with urlopen(go_audio if use_real_go else jamendo_download,timeout=60) as sample:
  assert sample.status==200
  inbox.write_bytes(sample.read())
else:
 make_audio(inbox,title,440,source_mbid)
control=d/"music"/library_rel/"control.flac"
make_audio(control,"Unmanaged Track",620)
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
original=sha(inbox); control_sha=sha(control); audio=inbox.read_bytes()
if reuse:
 inbox.rename(d/"music"/library_rel/"existing.flac")
class Mock(BaseHTTPRequestHandler):
 def do_GET(self):
  path=urlparse(self.path).path
  if path.endswith("/playlists/createdfor"):
   v={"playlists":[{"playlist":{"title":"Weekly Exploration for Fixture","identifier":f"https://listenbrainz.org/playlist/{pid}","date":"2026-12-13T00:00:00Z"}}]}
  elif path.endswith("/playlist/"+pid):
   v={"playlist":{"title":"Weekly Exploration for Fixture","track":[{"identifier":[f"https://musicbrainz.org/recording/{recid}"],"title":recommended_title,"creator":recommended_artist,"duration":recommended_duration*1000,"album":recommended_album}]}}
  elif path=="/approved.flac":
   self.send_response(200); self.send_header("Content-Type","audio/flac"); self.send_header("Content-Length",str(len(audio)));self.end_headers();self.wfile.write(audio);return
  elif path=="/v3.0/tracks/" and use_jamendo:
   v={"headers":{"status":"success"},"results":[{"name":title,"artist_name":artist,"album_name":album,
       "duration":duration,"audiodownload_allowed":True,"audiodownload":jamendo_download}]}
  elif path=="/api/v1/music/search":
   q=parse_qs(urlparse(self.path).query)
   requested=q.get("sources",[])
   if len(requested)!=1 or requested[0] not in providers or q.get("q")!=[recommended_artist+" "+recommended_title] or q.get("type")!=["song"]:
    self.send_error(400);return
   provider=requested[0]
   if provider=="qq" and provider_failover:
    self.send_error(503);return
   v={"code":200,"data":{"songs":[{"id":"roamkeep-test-"+provider,"name":title,"artist":artist,
      "album":album,"source":provider,"duration":duration,"is_vip":False,"is_invalid":False,
      "extra":{"song_id":"fixture-id","unrelated_url":"https://example.invalid/"}}]}}
  elif path=="/api/v1/music/lyric":
   v={"code":200,"data":{"lyric":lrc_text if with_lyrics else ""}}
  elif path=="/api/v1/music/stream":
   q=parse_qs(urlparse(self.path).query)
   source=q.get("source",[None])[0]
   if source not in providers or q.get("id")!=["roamkeep-test-"+source] or q.get("quality",[None])[0] not in ("lossless","standard"):
    self.send_error(400);return
   stream_attempts.append(source)
   if source=="migu":
    if json.loads(q.get("extra",["{}"])[0])!={"song_id":"fixture-id"} or "url" in q:
     self.send_error(400);return
    self.send_error(404);return
   if source=="kugou":
    self.send_response(200);self.send_header("X-Audio-Quality","preview")
    self.send_header("Content-Length","0");self.end_headers();return
   self.send_response(200);self.send_header("Content-Type","audio/flac");self.send_header("X-Audio-Quality","standard");self.send_header("Content-Length",str(len(audio)));self.end_headers();self.wfile.write(audio);return
  else:self.send_error(404);return
  payload=json.dumps(v).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(payload)));self.end_headers(); self.wfile.write(payload)
 def log_message(self,*a):pass
mock=ThreadingHTTPServer(("127.0.0.1",0),Mock);threading.Thread(target=mock.serve_forever,daemon=True).start()
if use_go_music or live_audio:
 inbox.unlink(); inbox.parent.rmdir()
if "--remote" in sys.argv or use_real_go:
 if not use_real_go:
  inbox.unlink(); inbox.parent.rmdir()
 (d/"inbox/sources.json").write_text(json.dumps({recid:{
  "url":go_audio if use_real_go else f"http://127.0.0.1:{mock.server_port}/approved.flac",
  "title":title,"artist":artist,"duration":duration,"filename":inbox.name}}))
def port():
 with socket.socket() as s:s.bind(("127.0.0.1",0));return s.getsockname()[1]
port_nd=port()
base=f"http://127.0.0.1:{port_nd}"
pw="Fixture-Local-Only83!"
scan_root=d/"music"/cache_rel if separate_libraries else d/"music"
cfg=d/"navidrome.toml";cfg.write_text(f'Address="127.0.0.1"\nPort={port_nd}\nDataFolder={json.dumps((d/"navidrome").as_posix())}\nMusicFolder={json.dumps(scan_root.as_posix())}\nScanner.WatcherWait="0s"\nScanner.PurgeMissing="never"\nSubsonic.DefaultReportRealPath=true\n')
def request(url,data=None,token=None):
 headers={"Content-Type":"application/json"} if data is not None else {}
 if token:
  headers["X-ND-Authorization"]="Bearer "+token
 req=Request(url,data=json.dumps(data).encode() if data is not None else None,headers=headers)
 with urlopen(req,timeout=10) as f:return f.read()
def ndapi(endpoint,baseurl=base, fmt="json",**kw):
 s="fixture"; t=hashlib.md5((pw+s).encode()).hexdigest()
 params=dict(u="fixture",s=s,t=t,v="1.16.1",c="roamkeep-e2e",**kw)
 if fmt:params["f"]=fmt
 blob=request(baseurl+"/rest/"+endpoint+".view?"+urlencode(params))
 if fmt!="json":return blob
 v=json.loads(blob)["subsonic-response"]
 assert v["status"]=="ok",v
 return v
def wait_for(f):
 deadline=time.time()+25
 while time.time()<deadline:
  try:
   v=f()
   if v:return v
  except Exception as e:last=e
  time.sleep(.25)
 raise Exception(f"timed out: {locals().get('last','condition false')}")
def nativepath(sid):
 return pathlib.Path(ndapi("getSong",id=sid)["song"]["path"]).relative_to(d/"music").as_posix()
env=dict((k,v) for k,v in os.environ.items() if not k.startswith(("NAVIDROME_", "GO_MUSIC_", "JAMENDO_", "LISTENBRAINZ_", "ROAM_")))
env.update(NAVIDROME_URL=base,NAVIDROME_LIBRARY_ID="1",NAVIDROME_USER="fixture",NAVIDROME_PASSWORD=pw,LISTENBRAINZ_USER="fixture",LISTENBRAINZ_URL=f"http://127.0.0.1:{mock.server_port}",INBOX_DIR=str(d/"inbox"),STATE_DIR=str(d/"state"),PLAYLIST_NAME="RoamKeep · 发现")
env.update(DISCOVERY_DIR=str(d/"music"/cache_rel), LIBRARY_DIR=str(d/"music"/library_rel))
for key in ("ARCHIVE_PATH_FORMAT", "ARCHIVE_LOOKUP_RELEASE", "DISCOVERY_LIMIT"):
 env.pop(key, None)
if custom_layout:
 env["ARCHIVE_PATH_FORMAT"]="{album}/{track_prefix}{title}"
if use_go_music:
 env.update(GO_MUSIC_API_URL=f"http://127.0.0.1:{mock.server_port}",GO_MUSIC_SOURCES=",".join(providers))
if use_jamendo:
 env.update(JAMENDO_URL=f"http://127.0.0.1:{mock.server_port}",JAMENDO_CLIENT_ID="fixture-id")
def command(*a):
 print("COMMAND",a,flush=True)
 subprocess.run([*exe,*a],env=env,cwd=d,check=True,timeout=60)
def track(search):
 return ndapi("search3",query=search)["searchResult3"]["song"][0]
with open(d/'navidrome.log','w') as nlog:
 np=subprocess.Popen([str(pathlib.Path(os.environ.get("NAVIDROME_TEST_BIN", "navidrome")).resolve()),"-c",str(cfg)],stdout=nlog,stderr=nlog,cwd=d)
 cp=None
 try:
  wait_for(lambda:request(base))
  admin=json.loads(request(base+"/auth/createAdmin",{"username":"fixture","password":pw,"name":"Fixture"}))
  if separate_libraries:
   token=admin.get("token") or json.loads(request(base+"/auth/login",{"username":"fixture","password":pw}))["token"]
   request(base+"/api/library",{"name":"Archive fixture","path":str(d/"music"/library_rel)},token=token)
   folders=ndapi("getMusicFolders")["musicFolders"]["musicFolder"]
   assert len(folders)==2,folders
   print("Fixture uses two separately scanned Navidrome libraries",flush=True)
  ndapi("startScan");wait_for(lambda:track("Unmanaged Track"))
  control_id=track("Unmanaged Track")["id"]
  if reuse:
   existing=wait_for(lambda:track(title))
   assert existing.get("musicBrainzId")==recid,existing
   command("refresh")
   records=ndapi("getPlaylists")["playlists"]["playlist"]
   managed=next(p for p in records if p["name"]==env["PLAYLIST_NAME"])
   assert [s["id"] for s in ndapi("getPlaylist",id=managed["id"])["playlist"]["entry"]]==[existing["id"]]
   assert not any((d/"music"/cache_rel).rglob("*.flac"))
   print("PASS reused existing recording by MusicBrainz ID over API",flush=True)
   sys.exit(0)
  personal=ndapi("createPlaylist",name="User Playlist",songId=control_id)["playlist"]["id"]
  if "--worker" in sys.argv:
   worker_log=d/"worker.log"
   env["ARCHIVE_SECONDS"]="1"
   with worker_log.open("w",encoding="utf-8") as out:
    cp=subprocess.Popen([*exe,"run"],env=env,cwd=d,stdout=out,stderr=out)
   wait_for(lambda:"published 1 recommendations" in worker_log.read_text(encoding="utf-8"))
   duplicate=subprocess.run([*exe,"run"],env=env,cwd=d,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
   assert duplicate.returncode==1 and cp.poll() is None
  else:
   command("refresh")
  candidate=wait_for(lambda:track(title)); id=candidate["id"]
  assert hashlib.sha256(ndapi("stream",fmt=None,id=id,format="raw")).hexdigest()==original
  if relaxed:
   assert (candidate["title"],candidate["artist"],candidate["album"],candidate["musicBrainzId"])==(title,artist,album,source_mbid),candidate
   print("PASS relaxed title search kept actual source labels and recording ID",flush=True)
  if provider_failover:
   assert stream_attempts==["migu","migu","kugou","kugou","kuwo"],stream_attempts
   print("PASS ordered failover: search failure, stream 404 and preview skipped, next complete source cached",flush=True)
  assert nativepath(id).startswith(cache_rel+"/"),nativepath(id)
  assert sha(d/"music"/nativepath(id))==original
  allpl=ndapi("getPlaylists")["playlists"]["playlist"]
  managed=next(p for p in allpl if p["name"]==env["PLAYLIST_NAME"])
  assert [s["id"] for s in ndapi("getPlaylist",id=managed["id"])["playlist"]["entry"]]==[id]
  cached_audio=d/"music"/nativepath(id)
  cached_lyric=cached_audio.with_suffix(".lrc")
  if with_lyrics:
   assert cached_lyric.read_text(encoding="utf-8").strip()==lrc_text
   assert "RoamKeep fixture lyric" in json.dumps(ndapi("getLyricsBySongId",id=id))
  if "--expire" in sys.argv:
   with sqlite3.connect(d/"state"/"roamkeep.db") as state:
    state.execute("UPDATE tracks SET cached_at=? WHERE mbid=?",(int(time.time())-8*86400,recid))
   command("cleanup")
   assert cached_audio.is_file() and cached_lyric.is_file(), "current playlist must protect expired tracks"
   ndapi("updatePlaylist",playlistId=managed["id"],songIndexToRemove=0)
   command("cleanup","--dry-run")
   assert cached_audio.is_file() and cached_lyric.is_file(), "preview must not delete"
   command("cleanup")
   assert not cached_audio.exists() and not cached_lyric.exists() and sha(control)==control_sha
   with sqlite3.connect(d/"state"/"roamkeep.db") as state:
    assert state.execute("SELECT status FROM tracks WHERE mbid=?",(recid,)).fetchone()[0]=="expired"
   print("PASS real Navidrome: expired unstarred audio and LRC removed, playlist/current archive protected",flush=True)
   sys.exit(0)
  ndapi("updatePlaylist",playlistId=personal,songIdToAdd=id)
  ndapi("scrobble",id=id,submission="true")
  if not cp: command("archive")
  assert nativepath(id).startswith(cache_rel+"/")
  print("Playlist and scrobble did not promote",flush=True)
  ndapi("star",id=id)
  expected_album = album if custom_layout else f"{album_artist} - {album}"
  expected_name = f"03 - {title}.flac" if custom_layout else f"{title}.flac"
  target = d/"music"/library_rel/expected_album/expected_name
  if live_audio:
   # Provider test fixtures may have no track number or expose a different codec.
   with sqlite3.connect(d/"state/roamkeep.db") as state:
    planned=state.execute("SELECT target FROM tracks WHERE mbid=?",(recid,)).fetchone()[0]
   target=d/"music"/library_rel/pathlib.PurePosixPath(planned).relative_to("Library")
  target.parent.mkdir(parents=True,exist_ok=True)
  if "--collision" in sys.argv:
   target.write_bytes(b"do not overwrite")
   try: command("archive")
   except subprocess.CalledProcessError: pass
   else: raise AssertionError("collision must not be silently overwritten")
   assert target.read_bytes()==b"do not overwrite" and sha(d/"music"/nativepath(id))==original
   assert nativepath(id).startswith(cache_rel+"/") and sha(control)==control_sha
   print("PASS collision: original cached audio and existing destination untouched",flush=True)
   sys.exit(0)
  if "--resume" in sys.argv:
   cached=d/"music"/nativepath(id)
   db=d/"state/roamkeep.db"
   with sqlite3.connect(db) as state:
    state.execute("UPDATE tracks SET status='moving',plays=1 WHERE mbid=?",(recid,))
   cached.rename(target)
  if cp:
   wait_for(lambda:"INFO archived" in worker_log.read_text(encoding="utf-8"))
   cp.terminate();cp.wait(timeout=10);cp=None
   print("PASS headless worker refreshed and archived through direct Navidrome APIs",flush=True)
  else:
   command("archive")
  libpath=nativepath(id); assert (d/"music"/libpath)==target,(libpath,str(target))
  if with_lyrics:
   final_lyric=(d/"music"/libpath).with_suffix(".lrc")
   assert final_lyric.read_text(encoding="utf-8").strip()==lrc_text and not cached_lyric.exists()
   assert "RoamKeep fixture lyric" in json.dumps(ndapi("getLyricsBySongId",id=id))
   print("PASS real Navidrome: same-name LRC follows the audio to the archive",flush=True)
  song=ndapi("getSong",id=id)["song"]; assert song.get("playCount")==1 and song.get("starred")
  assert [s["id"] for s in ndapi("getPlaylist",id=personal)["playlist"]["entry"]]==[control_id,id]
  assert sha(d/"music"/libpath)==original and sha(control)==control_sha
  assert hashlib.sha256(ndapi("stream",fmt=None,id=id,format="raw")).hexdigest()==original
  ndapi("unstar",id=id)
  command("archive")
  assert nativepath(id)==libpath and (d/"music"/libpath).exists()
  command("refresh")
  assert len([p for p in (d/"music").rglob("*") if p.suffix in (".flac",".mp3",".ogg")])==2
  print("PASS real Navidrome: cache, playlist, star-only promotion, playback data, no duplicate, no unstar deletion",flush=True)
 finally:
  if cp:
   cp.terminate();cp.wait(timeout=10)
  np.terminate();np.wait(timeout=10); print("E2E",d,flush=True)
