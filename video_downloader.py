#!/usr/bin/env python3
"""
Universal Video & Audio Downloader (yt-dlp + Tkinter)
- Création automatique des sous-dossiers vidéos/ et music/
- Synchronisation directe des cookies YouTube depuis l'extension navigateur (/cookies)
- Métadonnées audio complètes (Artiste, Titre, Album, Année, Genre, Piste, Pochette)
  via yt-dlp + scraper iTunes/MusicBrainz, écrites en ID3v2.3 (MP3) et M4A (AAC)
- Gestion rapide des playlists piste par piste (extract_flat)
- File de jobs séquentielle ou parallèle avec vignettes et boutons individuels
- Sauvegarde automatique et reprise (.part)
- Pont HTTP local (127.0.0.1:58765) pour l'extension Chrome / Firefox
"""

import io
import os
import re
import sys
import json
import time
import shutil
import itertools
import threading
import unicodedata
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

# Ajoute le dossier bin du venv (où se trouve deno) et ~/.deno/bin au PATH
_venv_bin = os.path.dirname(sys.executable)
if _venv_bin and _venv_bin not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _venv_bin + os.pathsep + os.environ.get("PATH", "")
_deno_home = os.path.join(os.path.expanduser("~"), ".deno", "bin")
if os.path.isdir(_deno_home) and _deno_home not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _deno_home + os.pathsep + os.environ.get("PATH", "")

try:
    import yt_dlp
except ImportError:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(
        "Dépendance manquante",
        "Le module 'yt-dlp' est introuvable.\nInstallez-le avec : pip install -U \"yt-dlp[default,curl-cffi,deno]\""
    )
    sys.exit(1)

try:
    from PIL import Image, ImageTk, ImageOps
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1, TPE2, TALB, TDRC, TYER, TCON, TRCK, APIC
    from mutagen.mp4 import MP4, MP4Cover
    HAS_MUTAGEN = True
except ImportError:
    HAS_MUTAGEN = False

try:
    from yt_dlp.networking.impersonate import ImpersonateTarget
except ImportError:
    ImpersonateTarget = None

try:
    import curl_cffi  # noqa: F401
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
NOISE_RE = re.compile(
    r"\s*[\(\[]"
    r"(?:official\s*(?:music\s*)?video|official\s*audio|clip\s*officiel|lyric\s*video|lyrics?|audio|hd|hq|4k|8k|remastered(?:\s*\d{4})?|visualizer|live|explicit|mv)"
    r"[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
FEAT_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)

THUMB_W, THUMB_H = 128, 72
BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 58765
MAX_PLAYLIST_ITEMS = 100
APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(APP_DIR, ".video_downloader_state.json")


def strip_ansi(text):
    return ANSI_RE.sub("", str(text))


def normalize_user_path(path_str):
    """Convertit un chemin Windows (C:\\...) en chemin WSL (/mnt/c/...) si sous Linux."""
    path_str = (path_str or "").strip()
    if not path_str:
        return ""
    if os.name == "posix":
        m = re.match(r"^([A-Za-z]):[\\/](.*)$", path_str)
        if m:
            drive = m.group(1).lower()
            rest = m.group(2).replace("\\", "/")
            return f"/mnt/{drive}/{rest}"
    return path_str


def ensure_download_subdirs(base_dir):
    """Crée automatiquement les dossiers 'vidéos' et 'music' dans le dossier cible."""
    base_dir = normalize_user_path(base_dir) or APP_DIR
    os.makedirs(base_dir, exist_ok=True)
    videos_dir = os.path.join(base_dir, "vidéos")
    music_dir = os.path.join(base_dir, "music")
    os.makedirs(videos_dir, exist_ok=True)
    os.makedirs(music_dir, exist_ok=True)
    return videos_dir, music_dir


def sanitize_folder_name(name):
    name = (name or "").strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(" .")
    if not name or name.upper() in {"CON", "PRN", "AUX", "NUL"}:
        return ""
    return name[:100]


def _normalize_tokens(text):
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    ascii_txt = "".join(c for c in nfkd if not unicodedata.combining(c)).lower()
    return set(re.findall(r"[a-z0-9]{2,}", ascii_txt))


def clean_music_title(raw_title):
    t = str(raw_title or "").strip()
    t = re.split(r"\s+\|\s+|\s+//\s+", t)[0].strip()
    t = NOISE_RE.sub("", t)
    t = FEAT_RE.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—")
    return t


def _lookup_itunes_metadata(query, title_tokens):
    if not query:
        return None
    try:
        params = urllib.parse.urlencode({
            "term": query,
            "media": "music",
            "entity": "song",
            "limit": 5,
        })
        req = urllib.request.Request(
            f"https://itunes.apple.com/search?{params}",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        for item in data.get("results") or []:
            artist = (item.get("artistName") or "").strip()
            track = (item.get("trackName") or "").strip()
            if not artist:
                continue
            a_tok = _normalize_tokens(artist)
            t_tok = _normalize_tokens(track)
            if (a_tok and a_tok.issubset(title_tokens)) or (
                t_tok and len(t_tok & title_tokens) >= min(2, len(t_tok))
            ):
                rel_date = (item.get("releaseDate") or "").strip()
                year = rel_date[:4] if len(rel_date) >= 4 and rel_date[:4].isdigit() else ""
                art = (item.get("artworkUrl100") or "").strip()
                if art:
                    art = art.replace("100x100bb", "600x600bb")
                return {
                    "artist": artist,
                    "title": track,
                    "album": (item.get("collectionName") or "").strip(),
                    "year": year,
                    "genre": (item.get("primaryGenreName") or "").strip(),
                    "track_num": int(item.get("trackNumber") or 0),
                    "track_total": int(item.get("trackCount") or 0),
                    "cover_url": art,
                    "source": "scraper iTunes",
                }
    except Exception:
        pass
    return None


def _lookup_musicbrainz_metadata(query, title_tokens):
    if not query:
        return None
    try:
        params = urllib.parse.urlencode({
            "query": query,
            "fmt": "json",
            "limit": 5,
        })
        req = urllib.request.Request(
            f"https://musicbrainz.org/ws/2/recording/?{params}",
            headers={"User-Agent": "VideoDownloader/1.0 (local-desktop-app)"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        for rec in data.get("recordings") or []:
            score = int(rec.get("score") or 0)
            if score < 85:
                continue
            ac = rec.get("artist-credit") or []
            artist = ""
            if ac and isinstance(ac[0], dict):
                artist = (ac[0].get("name") or (ac[0].get("artist") or {}).get("name") or "").strip()
            track = (rec.get("title") or "").strip()
            if not artist or not (_normalize_tokens(track) & title_tokens):
                continue

            album = ""
            year = ""
            releases = rec.get("releases") or []
            if releases and isinstance(releases[0], dict):
                album = (releases[0].get("title") or "").strip()
                rdate = (releases[0].get("date") or rec.get("first-release-date") or "").strip()
                if len(rdate) >= 4 and rdate[:4].isdigit():
                    year = rdate[:4]

            return {
                "artist": artist,
                "title": track,
                "album": album,
                "year": year,
                "genre": "",
                "track_num": 0,
                "track_total": 0,
                "cover_url": "",
                "source": "scraper MusicBrainz",
            }
    except Exception:
        pass
    return None


def resolve_music_metadata(info, cancel_event=None):
    """Construit les métadonnées audio complètes depuis yt-dlp + scraper iTunes/MusicBrainz."""
    meta = {
        "artist": None,
        "album_artist": None,
        "title": "",
        "album": "",
        "year": "",
        "genre": "",
        "track_num": 0,
        "track_total": 0,
        "track_str": "",
        "cover_url": pick_thumbnail_url(info) or "",
        "source": None,
    }
    if not info:
        return meta

    try:
        artists_list = info.get("artists")
        if isinstance(artists_list, list) and artists_list:
            first_artist = str(artists_list[0]).strip()
            if first_artist:
                meta["artist"] = first_artist
                meta["source"] = "métadonnées"

        if not meta["artist"]:
            for key in ("artist", "album_artist", "creator"):
                val = (info.get(key) or "").strip()
                if val:
                    primary = val.split(",")[0].strip()
                    if primary:
                        meta["artist"] = primary
                        meta["source"] = "métadonnées"
                        break

        meta["album_artist"] = (info.get("album_artist") or "").strip() or None
        uploader = (info.get("uploader") or info.get("channel") or "").strip()
        if not meta["artist"] and uploader.endswith(" - Topic"):
            topic_artist = uploader[:-8].strip()
            if topic_artist:
                meta["artist"] = topic_artist
                meta["source"] = "métadonnées YouTube"

        raw_title = (info.get("title") or "").strip()
        cleaned_title = clean_music_title(raw_title)

        meta["title"] = (info.get("track") or "").strip() or cleaned_title or raw_title
        meta["album"] = (info.get("album") or "").strip()
        meta["genre"] = (info.get("genre") or "").strip()
        meta["track_num"] = int(info.get("track_number") or 0)

        rel_year = info.get("release_year")
        if rel_year:
            meta["year"] = str(rel_year)[:4]
        else:
            rel_date = (info.get("release_date") or info.get("upload_date") or "").strip()
            if len(rel_date) >= 4 and rel_date[:4].isdigit():
                meta["year"] = rel_date[:4]

        if cancel_event and cancel_event.is_set():
            return meta

        need_scrape = not meta["artist"] or not meta["album"] or not meta["genre"]
        if need_scrape and cleaned_title:
            query = f"{meta['artist']} {meta['title']}" if meta["artist"] else cleaned_title
            q_tokens = _normalize_tokens(query)
            scraped = _lookup_itunes_metadata(query, q_tokens)

            if not scraped and not meta["artist"] and " - " not in cleaned_title and uploader:
                if not (cancel_event and cancel_event.is_set()):
                    combined = f"{cleaned_title} {uploader}"
                    scraped = _lookup_itunes_metadata(combined, _normalize_tokens(combined))

            if not scraped and not meta["artist"]:
                if not (cancel_event and cancel_event.is_set()):
                    scraped = _lookup_musicbrainz_metadata(cleaned_title, _normalize_tokens(cleaned_title))

            if scraped:
                if not meta["artist"] and scraped.get("artist"):
                    meta["artist"] = scraped["artist"]
                    meta["source"] = scraped["source"]
                elif not meta["source"]:
                    meta["source"] = scraped["source"]

                if scraped.get("title"):
                    meta["title"] = scraped["title"]
                if not meta["album"] and scraped.get("album"):
                    meta["album"] = scraped["album"]
                if not meta["year"] and scraped.get("year"):
                    meta["year"] = scraped["year"]
                if not meta["genre"] and scraped.get("genre"):
                    meta["genre"] = scraped["genre"]
                if not meta["track_num"] and scraped.get("track_num"):
                    meta["track_num"] = scraped["track_num"]
                if not meta["track_total"] and scraped.get("track_total"):
                    meta["track_total"] = scraped["track_total"]
                if scraped.get("cover_url"):
                    meta["cover_url"] = scraped["cover_url"]

        if not meta["artist"]:
            for sep in (" - ", " – ", " — "):
                if sep in cleaned_title:
                    left, right = cleaned_title.split(sep, 1)
                    left, right = left.strip(), right.strip()
                    if 2 <= len(left) <= 60:
                        meta["artist"] = left
                        meta["source"] = "titre"
                        if right:
                            meta["title"] = right
                        break

        if meta["track_num"] > 0:
            meta["track_str"] = (
                f"{meta['track_num']}/{meta['track_total']}"
                if meta["track_total"] > 0 else str(meta["track_num"])
            )
    except Exception:
        pass

    return meta


def _download_jpeg_cover(cover_url):
    if not cover_url:
        return None
    try:
        req = urllib.request.Request(cover_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read()
        if HAS_PIL:
            img = Image.open(io.BytesIO(raw)).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            return buf.getvalue()
        if raw[:3] == b"\xff\xd8\xff":
            return raw
    except Exception:
        pass
    return None


def write_audio_metadata(filepath, meta):
    """Écrit les tags lisibles par l'Explorateur Windows (ID3v2.3 pour MP3, atomes MP4 pour M4A)."""
    if not HAS_MUTAGEN or not filepath or not os.path.isfile(filepath):
        return False

    ext = os.path.splitext(filepath)[1].lower()
    cover_bytes = _download_jpeg_cover(meta.get("cover_url"))

    if ext == ".mp3":
        try:
            tags = ID3(filepath)
        except ID3NoHeaderError:
            tags = ID3()

        if meta.get("title"):
            tags.delall("TIT2")
            tags.add(TIT2(encoding=1, text=meta["title"]))
        if meta.get("artist"):
            tags.delall("TPE1")
            tags.add(TPE1(encoding=1, text=meta["artist"]))
            tags.delall("TPE2")
            tags.add(TPE2(encoding=1, text=meta.get("album_artist") or meta["artist"]))
        if meta.get("album"):
            tags.delall("TALB")
            tags.add(TALB(encoding=1, text=meta["album"]))
        if meta.get("year"):
            tags.delall("TDRC")
            tags.delall("TYER")
            tags.add(TDRC(encoding=1, text=str(meta["year"])))
            tags.add(TYER(encoding=1, text=str(meta["year"])))
        if meta.get("genre"):
            tags.delall("TCON")
            tags.add(TCON(encoding=1, text=meta["genre"]))
        if meta.get("track_str"):
            tags.delall("TRCK")
            tags.add(TRCK(encoding=1, text=meta["track_str"]))
        if cover_bytes:
            tags.delall("APIC")
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover_bytes))

        tags.save(filepath, v2_version=3)
        return True

    if ext in (".m4a", ".mp4"):
        audio = MP4(filepath)
        if audio.tags is None:
            audio.add_tags()
        if meta.get("title"):
            audio.tags["\xa9nam"] = [meta["title"]]
        if meta.get("artist"):
            audio.tags["\xa9ART"] = [meta["artist"]]
            audio.tags["aART"] = [meta.get("album_artist") or meta["artist"]]
        if meta.get("album"):
            audio.tags["\xa9alb"] = [meta["album"]]
        if meta.get("year"):
            audio.tags["\xa9day"] = [str(meta["year"])]
        if meta.get("genre"):
            audio.tags["\xa9gen"] = [meta["genre"]]
        if meta.get("track_num", 0) > 0:
            audio.tags["trkn"] = [(int(meta["track_num"]), int(meta.get("track_total") or 0))]
        if cover_bytes:
            audio.tags["covr"] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
        return True

    return False


def truncate_text(text, max_len=76):
    text = str(text or "")
    return text if len(text) <= max_len else text[: max_len - 3] + "..."


def format_size(num_bytes):
    if not num_bytes or num_bytes <= 0:
        return ""
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / (1024 ** 3):.2f} GiB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / (1024 ** 2):.1f} MiB"
    return f"{num_bytes / 1024:.0f} KiB"


def format_duration(seconds):
    if not seconds:
        return "--:--"
    seconds = int(seconds)
    mins, secs = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_speed(speed):
    if not speed:
        return "--"
    if speed >= 1024 * 1024:
        return f"{speed / (1024 * 1024):.1f} MiB/s"
    return f"{speed / 1024:.0f} KiB/s"


def format_eta(eta):
    if eta is None:
        return "--"
    mins, secs = divmod(int(eta), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def pick_thumbnail_url(info):
    if not info:
        return None
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = info.get("thumbnails") or []
    for t in reversed(thumbs):
        if t.get("url"):
            return t["url"]
    return None


def estimate_format_bytes(fmt, duration):
    if not fmt:
        return 0, True
    exact = fmt.get("filesize")
    if exact and exact > 0:
        return int(exact), False
    approx = fmt.get("filesize_approx")
    if approx and approx > 0:
        return int(approx), True
    tbr = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr") or 0
    if tbr and duration and duration > 0:
        return int((tbr * 1000 / 8) * duration), True
    return 0, True


def resolve_flat_entry_url(entry):
    if not entry:
        return None
    u = entry.get("webpage_url") or entry.get("url")
    if not u:
        return None
    if not str(u).startswith("http"):
        ie_key = (entry.get("ie_key") or "").lower()
        if "youtube" in ie_key:
            return f"https://www.youtube.com/watch?v={u}"
    return u


class LocalBridgeServer(ThreadingHTTPServer):
    allow_reuse_address = True


class BridgeHandler(BaseHTTPRequestHandler):
    """Reçoit les requêtes HTTP de l'extension Chrome / Firefox."""

    def _send_json(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send_json(204, {})

    def do_GET(self):
        if self.path == "/ping":
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/cookies":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                cookies_txt = data.get("cookies_txt") or ""
                count = int(data.get("count") or 0)
                if not cookies_txt.strip() or count == 0:
                    self._send_json(400, {"error": "Aucun cookie reçu"})
                    return
                self.server.app.root.after(0, self.server.app.handle_extension_cookies, cookies_txt, count)
                self._send_json(200, {"status": "saved", "count": count})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if self.path != "/enqueue":
            self._send_json(404, {"error": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            url = (data.get("url") or "").strip()
            if not url:
                self._send_json(400, {"error": "Missing URL"})
                return
            self.server.app.root.after(0, self.server.app.handle_extension_request, data)
            self._send_json(200, {"status": "queued"})
        except Exception as e:
            self._send_json(400, {"error": str(e)})

    def log_message(self, _format, *_args):
        return


class YTDLPLogger:
    def __init__(self, log_callback, prefix=""):
        self.log_callback = log_callback
        self.prefix = f"{prefix} " if prefix else ""

    def debug(self, msg):
        msg = strip_ansi(msg)
        if msg.startswith("[debug] "):
            return
        if any(tag in msg for tag in ("[download] Destination:", "[download] Resuming", "[Merger]", "[ExtractAudio]")):
            self.log_callback(f"{self.prefix}{msg}")

    def warning(self, msg):
        self.log_callback(f"{self.prefix}[Attention] {strip_ansi(msg)}")

    def error(self, msg):
        self.log_callback(f"{self.prefix}[Erreur] {strip_ansi(msg)}")


class VideoDownloaderGUI:
    FORMAT_OPTIONS = {
        "Vidéo (Meilleure fusion)": "video",
        "Vidéo (MP4 compatible)": "mp4",
        "Audio MP3 (192 kbps)": "mp3",
        "Audio AAC / M4A (192 kbps)": "aac",
    }

    AUTO_CHOICE = {
        "label": "Meilleure disponible (Auto)",
        "mode": "auto",
        "value": None,
        "has_audio": True,
        "size": 0,
    }

    RESOLUTION_TAGS = {
        4320: "8K",
        2160: "4K",
        1440: "2K / QHD",
        1080: "Full HD",
        720: "HD",
    }

    def __init__(self, root):
        self.root = root
        self.root.title("Téléchargeur Vidéo & Audio — Multi-Jobs (yt-dlp)")
        self.root.geometry("950x670")
        self.root.minsize(800, 540)

        self.url_var = tk.StringVar()
        self.format_var = tk.StringVar(value="Vidéo (Meilleure fusion)")
        self.quality_var = tk.StringVar(value=self.AUTO_CHOICE["label"])
        self.download_path = tk.StringVar(value=APP_DIR)
        self.cookies_path = tk.StringVar(value="")
        self.playlist_var = tk.BooleanVar(value=False)
        self.impersonate_var = tk.BooleanVar(value=False)
        self.auto_resume_var = tk.BooleanVar(value=True)
        self.concurrency_var = tk.StringVar(value="2")
        self.show_logs_var = tk.BooleanVar(value=False)

        self.quality_choices = [self.AUTO_CHOICE]
        self.last_video_quality_label = self.AUTO_CHOICE["label"]
        self.analyzed_url = None
        self.analyzed_title = None
        self.analyzed_duration = 0
        self.analyzed_thumb_url = None
        self.is_analyzing = False
        self._is_loading_state = False
        self._path_save_after_id = None
        self.http_server = None

        self.placeholder_img = tk.PhotoImage(width=THUMB_W, height=THUMB_H)
        self.placeholder_img.put("#d6d6d6", to=(0, 0, THUMB_W, THUMB_H))

        self.next_job_id = 1
        self.jobs = {}
        self.pending_queue = deque()
        self.active_job_ids = set()

        self.create_widgets()
        self.url_var.trace_add("write", self._on_url_modified)
        self.download_path.trace_add("write", self._on_path_var_modified)
        self.cookies_path.trace_add("write", self._on_path_var_modified)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        self._load_state()
        self._ensure_current_subdirs()
        self._start_http_bridge()

        if not shutil.which("ffmpeg"):
            self.log("⚠️ FFmpeg introuvable : la fusion vidéo/audio et la conversion MP3/AAC risquent d'échouer.")
        if not HAS_MUTAGEN:
            self.log("ℹ️ Mutagen absent : installez-le avec 'pip install mutagen' pour les tags ID3v2.3 complets.")
        if not shutil.which("deno"):
            self.log("ℹ️ Deno absent : installez-le avec pip install -U \"yt-dlp[default,curl-cffi,deno]\" pour YouTube.")
        if not HAS_PIL:
            self.log("ℹ️ Pillow absent : installez-le avec 'pip install pillow' pour les vignettes et pochettes.")
        if not HAS_CURL_CFFI:
            self.log("ℹ️ curl_cffi absent : certains sites protégés peuvent nécessiter yt-dlp[default,curl-cffi,deno].")

    # --- Dossiers, Cookies & Persistance ---

    def _get_valid_cookiefile(self):
        p = normalize_user_path(self.cookies_path.get())
        if p and os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        s = line.strip()
                        if s and not s.startswith("#"):
                            return p
            except OSError:
                pass
        return None

    def _ensure_current_subdirs(self):
        target = normalize_user_path(self.download_path.get()) or APP_DIR
        try:
            ensure_download_subdirs(target)
        except OSError as e:
            self.log(f"⚠️ Impossible de créer vidéos/ et music/ dans {target} : {e}")

    def _on_path_commit(self, _event=None):
        normalized = normalize_user_path(self.download_path.get())
        if normalized and normalized != self.download_path.get():
            self.download_path.set(normalized)
        self._ensure_current_subdirs()
        self._save_state()

    def _on_cookies_commit(self, _event=None):
        normalized = normalize_user_path(self.cookies_path.get())
        if normalized != self.cookies_path.get():
            self.cookies_path.set(normalized)
        self._save_state()

    def _on_path_var_modified(self, *_args):
        if self._is_loading_state:
            return
        if self._path_save_after_id:
            self.root.after_cancel(self._path_save_after_id)
        self._path_save_after_id = self.root.after(400, self._save_state)

    def _save_state(self):
        self._path_save_after_id = None
        if self._is_loading_state:
            return

        persisted_jobs = []
        for job in self.jobs.values():
            if job["state"] in ("queued", "running", "cancelling", "paused"):
                persisted_jobs.append({
                    "url": job["url"],
                    "title": job["title"],
                    "output_format": job["output_format"],
                    "format_desc": job["format_desc"],
                    "quality_choice": job["quality_choice"],
                    "out_dir": job["out_dir"],
                    "resolved_out_dir": job.get("resolved_out_dir"),
                    "download_playlist": job["download_playlist"],
                    "use_impersonate": job["use_impersonate"],
                    "thumb_url": job["thumb_url"],
                })

        current_dir = normalize_user_path(self.download_path.get()) or APP_DIR
        current_cookies = normalize_user_path(self.cookies_path.get())

        payload = {
            "settings": {
                "auto_resume": self.auto_resume_var.get(),
                "concurrency": self.concurrency_var.get(),
                "download_path": current_dir,
                "cookies_file": current_cookies,
                "impersonate": self.impersonate_var.get(),
                "playlist": self.playlist_var.get(),
            },
            "jobs": persisted_jobs,
        }

        tmp_path = STATE_FILE + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, STATE_FILE)
        except Exception:
            try:
                with open(STATE_FILE, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
            except Exception as e:
                self.log(f"⚠️ Impossible de sauvegarder la file : {e}")

    def _load_state(self):
        if not os.path.exists(STATE_FILE):
            return
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            self.log(f"⚠️ Fichier de reprise illisible : {e}")
            return

        self._is_loading_state = True
        try:
            settings = data.get("settings") or {}
            if "auto_resume" in settings:
                self.auto_resume_var.set(bool(settings["auto_resume"]))
            if str(settings.get("concurrency")) in ("1", "2", "3", "4"):
                self.concurrency_var.set(str(settings["concurrency"]))

            saved_dir = normalize_user_path(settings.get("download_path"))
            if saved_dir:
                self.download_path.set(saved_dir)

            saved_cookies = normalize_user_path(settings.get("cookies_file"))
            if saved_cookies:
                self.cookies_path.set(saved_cookies)

            if "impersonate" in settings:
                self.impersonate_var.set(bool(settings["impersonate"]))
            if "playlist" in settings:
                self.playlist_var.set(bool(settings["playlist"]))

            saved_jobs = data.get("jobs") or []
            auto_resume = self.auto_resume_var.get()
            restored_count = 0

            for item in saved_jobs:
                url = (item.get("url") or "").strip()
                if not url:
                    continue
                out_dir = normalize_user_path(item.get("out_dir")) or self.download_path.get() or APP_DIR
                resolved_dir = normalize_user_path(item.get("resolved_out_dir")) or None
                q = item.get("quality_choice") or self.AUTO_CHOICE
                fmt = item.get("output_format") or "video"
                fmt_desc = item.get("format_desc") or fmt.upper()
                title = item.get("title") or url
                thumb_url = item.get("thumb_url")

                self._enqueue_job(
                    url=url,
                    output_format=fmt,
                    format_desc=fmt_desc,
                    quality_choice=q,
                    out_dir=out_dir,
                    download_playlist=bool(item.get("download_playlist", False)),
                    use_impersonate=bool(item.get("use_impersonate", False)),
                    initial_title=title,
                    initial_thumb=thumb_url,
                    resolved_out_dir=resolved_dir,
                    start_immediately=auto_resume,
                    save_after=False,
                )
                restored_count += 1
        finally:
            self._is_loading_state = False

        if self.cookies_path.get():
            if self._get_valid_cookiefile():
                self.log(f"🍪 Fichier cookies actif : {self.cookies_path.get()}")
            else:
                self.log(f"⚠️ Fichier cookies vide ou introuvable : {self.cookies_path.get()}")

        if saved_jobs:
            self._save_state()
            if self.auto_resume_var.get():
                self.log(f"♻️ {restored_count} téléchargement(s) interrompu(s) repris automatiquement.")
                self._dispatch_jobs()
            else:
                self.log(f"⏸ {restored_count} téléchargement(s) interrompu(s) restauré(s). Cliquez sur 'Reprendre'.")

    def _on_close_requested(self):
        unfinished = [
            j for j in self.jobs.values()
            if j["state"] in ("queued", "running", "cancelling")
        ]
        if unfinished:
            confirm = messagebox.askyesno(
                "Téléchargements en cours",
                f"{len(unfinished)} téléchargement(s) sont encore en cours ou en attente.\n\n"
                "Voulez-vous vraiment quitter ?\n"
                "Ils seront sauvegardés pour pouvoir être repris au prochain lancement."
            )
            if not confirm:
                return

        self._save_state()

        for j in unfinished:
            j["cancel_event"].set()

        try:
            if self.http_server:
                self.http_server.server_close()
        except Exception:
            pass

        self.root.destroy()

    # --- Pont HTTP extension ---

    def _start_http_bridge(self):
        try:
            server = LocalBridgeServer((BRIDGE_HOST, BRIDGE_PORT), BridgeHandler)
            server.app = self
            self.http_server = server
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.log(f"🌐 Pont extension actif sur http://{BRIDGE_HOST}:{BRIDGE_PORT}")
        except OSError as e:
            self.log(f"⚠️ Pont extension inactif (port {BRIDGE_PORT} occupé ?) : {e}")

    def handle_extension_cookies(self, cookies_txt, count):
        target_path = os.path.join(APP_DIR, "cookies.txt")
        try:
            with open(target_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(cookies_txt)
            self.cookies_path.set(target_path)
            self._save_state()
            self.log(f"🍪 {count} cookies YouTube synchronisés depuis le navigateur → {target_path}")
        except Exception as e:
            self.log(f"⚠️ Erreur lors de l'enregistrement des cookies : {e}")

    def handle_extension_request(self, data):
        url = (data.get("url") or "").strip()
        if not url:
            return
        action = data.get("action", "download")
        fmt = data.get("format", "video")
        if fmt not in ("video", "mp4", "mp3", "aac"):
            fmt = "video"

        if "playlist" in data:
            playlist_flag = bool(data.get("playlist"))
        else:
            playlist_flag = self.playlist_var.get()

        if action == "analyze":
            self.playlist_var.set(playlist_flag)
            self._save_state()
            self.url_var.set(url)
            self.root.deiconify()
            self.root.lift()
            self.start_analysis()
        else:
            out_dir = normalize_user_path(self.download_path.get()) or APP_DIR
            try:
                ensure_download_subdirs(out_dir)
            except OSError:
                out_dir = APP_DIR
                ensure_download_subdirs(out_dir)

            format_label_map = {
                "video": "VIDEO • Auto",
                "mp4": "MP4 • Auto",
                "mp3": "Audio MP3 (192 kbps)",
                "aac": "Audio AAC / M4A (192 kbps)",
            }
            desc = format_label_map[fmt] + (" (Playlist)" if playlist_flag else "")
            self._enqueue_job(
                url=url,
                output_format=fmt,
                format_desc=desc,
                quality_choice=self.AUTO_CHOICE,
                out_dir=out_dir,
                download_playlist=playlist_flag,
                use_impersonate=self.impersonate_var.get(),
                initial_title=url,
                initial_thumb=None,
            )

    # --- Interface graphique ---

    def create_widgets(self):
        self.main_frame = ttk.Frame(self.root, padding="12")
        self.main_frame.pack(fill=tk.BOTH, expand=True)
        self.main_frame.columnconfigure(1, weight=1)
        self.main_frame.rowconfigure(7, weight=3)
        self.main_frame.rowconfigure(8, weight=0)

        # Row 0 : URL + Analyser
        ttk.Label(self.main_frame, text="URL de la vidéo :").grid(row=0, column=0, sticky=tk.W, pady=5)
        self.url_entry = ttk.Entry(self.main_frame, textvariable=self.url_var)
        self.url_entry.grid(row=0, column=1, sticky=tk.EW, padx=(8, 6), pady=5)
        self.url_entry.focus_set()
        self.url_entry.bind("<Return>", lambda _e: self.start_analysis())

        self.analyze_btn = ttk.Button(self.main_frame, text="Analyser", command=self.start_analysis)
        self.analyze_btn.grid(row=0, column=2, sticky=tk.E, pady=5)

        # Row 1 : Format + Qualité
        ttk.Label(self.main_frame, text="Format & Qualité :").grid(row=1, column=0, sticky=tk.W, pady=5)
        format_frame = ttk.Frame(self.main_frame)
        format_frame.grid(row=1, column=1, columnspan=2, sticky=tk.EW, padx=(8, 0), pady=5)
        format_frame.columnconfigure(2, weight=1)

        self.format_combo = ttk.Combobox(
            format_frame,
            textvariable=self.format_var,
            values=list(self.FORMAT_OPTIONS.keys()),
            state="readonly",
            width=26,
        )
        self.format_combo.grid(row=0, column=0, sticky=tk.W)
        self.format_combo.bind("<<ComboboxSelected>>", self._on_format_changed)

        ttk.Label(format_frame, text="Qualité :").grid(row=0, column=1, padx=(12, 6), sticky=tk.W)

        self.quality_combo = ttk.Combobox(
            format_frame,
            textvariable=self.quality_var,
            values=[self.AUTO_CHOICE["label"]],
            state="readonly",
        )
        self.quality_combo.grid(row=0, column=2, sticky=tk.EW)

        # Row 2 : Options + Journaux
        opts_frame = ttk.Frame(self.main_frame)
        opts_frame.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=(8, 0), pady=2)

        ttk.Checkbutton(
            opts_frame,
            text="Playlist entière",
            variable=self.playlist_var,
            command=self._save_state,
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Checkbutton(
            opts_frame,
            text="Simuler Chrome",
            variable=self.impersonate_var,
            command=self._save_state,
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Checkbutton(
            opts_frame,
            text="Reprise auto au démarrage",
            variable=self.auto_resume_var,
            command=self._save_state,
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Checkbutton(
            opts_frame,
            text="Afficher les journaux",
            variable=self.show_logs_var,
            command=self._toggle_logs,
        ).pack(side=tk.RIGHT)

        # Row 3 : Dossier de destination
        ttk.Label(self.main_frame, text="Dossier racine :").grid(row=3, column=0, sticky=tk.W, pady=5)
        path_entry = ttk.Entry(self.main_frame, textvariable=self.download_path)
        path_entry.grid(row=3, column=1, sticky=tk.EW, padx=(8, 6), pady=5)
        path_entry.bind("<FocusOut>", self._on_path_commit)
        path_entry.bind("<Return>", self._on_path_commit)
        ttk.Button(self.main_frame, text="Parcourir...", command=self.browse_folder).grid(row=3, column=2, sticky=tk.E, pady=5)

        # Row 4 : Fichier cookies.txt (optionnel)
        ttk.Label(self.main_frame, text="Cookies (.txt) :").grid(row=4, column=0, sticky=tk.W, pady=4)
        cookies_entry = ttk.Entry(self.main_frame, textvariable=self.cookies_path)
        cookies_entry.grid(row=4, column=1, sticky=tk.EW, padx=(8, 6), pady=4)
        cookies_entry.bind("<FocusOut>", self._on_cookies_commit)
        cookies_entry.bind("<Return>", self._on_cookies_commit)

        cookies_btn_frame = ttk.Frame(self.main_frame)
        cookies_btn_frame.grid(row=4, column=2, sticky=tk.E, pady=4)
        ttk.Button(cookies_btn_frame, text="Choisir...", command=self.browse_cookies).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(cookies_btn_frame, text="Effacer", width=7, command=self.clear_cookies).pack(side=tk.LEFT)

        # Row 5 : Infos préanalyse
        self.video_info_label = ttk.Label(
            self.main_frame,
            text="Les fichiers sont rangés dans vidéos/ ou music/ (avec sous-dossier artiste + métadonnées).",
            foreground="#555555",
        )
        self.video_info_label.grid(row=5, column=0, columnspan=3, sticky=tk.W, pady=(4, 4))

        # Row 6 : Barre de commandes globale
        controls_frame = ttk.Frame(self.main_frame)
        controls_frame.grid(row=6, column=0, columnspan=3, sticky=tk.EW, pady=(4, 8))

        self.add_btn = ttk.Button(controls_frame, text="+ Ajouter à la file", command=self.enqueue_download)
        self.add_btn.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(controls_frame, text="Simultanés :").pack(side=tk.LEFT, padx=(0, 4))
        self.concurrency_spin = ttk.Spinbox(
            controls_frame,
            from_=1,
            to=4,
            textvariable=self.concurrency_var,
            width=3,
            state="readonly",
            command=lambda: self.root.after(0, self._on_concurrency_changed),
        )
        self.concurrency_spin.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(controls_frame, text="(1 = à la suite)", foreground="#666666").pack(side=tk.LEFT)

        ttk.Button(controls_frame, text="Nettoyer terminés", command=self.clear_finished_jobs).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(controls_frame, text="Annuler tout", command=self.cancel_all_jobs).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(controls_frame, text="Reprendre tout", command=self.resume_all_jobs).pack(side=tk.RIGHT)

        # Row 7 : Liste scrollable des téléchargements
        queue_frame = ttk.LabelFrame(self.main_frame, text="Téléchargements", padding="6")
        queue_frame.grid(row=7, column=0, columnspan=3, sticky=tk.NSEW, pady=(0, 6))
        queue_frame.columnconfigure(0, weight=1)
        queue_frame.rowconfigure(0, weight=1)

        self.queue_canvas = tk.Canvas(queue_frame, highlightthickness=0, borderwidth=0)
        queue_scroll = ttk.Scrollbar(queue_frame, orient="vertical", command=self.queue_canvas.yview)
        self.queue_canvas.configure(yscrollcommand=queue_scroll.set)

        self.queue_canvas.grid(row=0, column=0, sticky=tk.NSEW)
        queue_scroll.grid(row=0, column=1, sticky=tk.NS)

        self.cards_container = ttk.Frame(self.queue_canvas)
        self.canvas_window_id = self.queue_canvas.create_window((0, 0), window=self.cards_container, anchor="nw")

        self.cards_container.bind(
            "<Configure>",
            lambda _e: self.queue_canvas.configure(scrollregion=self.queue_canvas.bbox("all")),
        )
        self.queue_canvas.bind("<Configure>", self._on_canvas_configure)
        self.queue_canvas.bind("<Enter>", self._bind_mousewheel)
        self.queue_canvas.bind("<Leave>", self._unbind_mousewheel)

        self.empty_label = ttk.Label(
            self.cards_container,
            text="Aucun téléchargement en cours.",
            foreground="#777777",
            padding="20",
        )
        self.empty_label.pack(fill=tk.X)

        # Row 8 : Journaux (masqués par défaut)
        self.log_frame = ttk.LabelFrame(self.main_frame, text="Journal", padding="4")
        self.log_frame.columnconfigure(0, weight=1)
        self.log_frame.rowconfigure(0, weight=1)

        self.status_text = tk.Text(self.log_frame, height=7, wrap=tk.WORD, state=tk.DISABLED)
        log_scroll = ttk.Scrollbar(self.log_frame, orient="vertical", command=self.status_text.yview)
        self.status_text.configure(yscrollcommand=log_scroll.set)

        self.status_text.grid(row=0, column=0, sticky=tk.NSEW)
        log_scroll.grid(row=0, column=1, sticky=tk.NS)

    # --- Scroll & Journaux ---

    def _on_concurrency_changed(self):
        self._save_state()
        self._dispatch_jobs()

    def _on_canvas_configure(self, event):
        self.queue_canvas.itemconfigure(self.canvas_window_id, width=event.width)

    def _bind_mousewheel(self, _event=None):
        self.queue_canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self.queue_canvas.bind_all("<Button-4>", self._on_mousewheel_linux)
        self.queue_canvas.bind_all("<Button-5>", self._on_mousewheel_linux)

    def _unbind_mousewheel(self, _event=None):
        self.queue_canvas.unbind_all("<MouseWheel>")
        self.queue_canvas.unbind_all("<Button-4>")
        self.queue_canvas.unbind_all("<Button-5>")

    def _can_scroll(self):
        bbox = self.queue_canvas.bbox("all")
        return bool(bbox and bbox[3] > self.queue_canvas.winfo_height())

    def _on_mousewheel(self, event):
        if self._can_scroll():
            self.queue_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_mousewheel_linux(self, event):
        if self._can_scroll():
            self.queue_canvas.yview_scroll(-1 if event.num == 4 else 1, "units")

    def _toggle_logs(self):
        if self.show_logs_var.get():
            self.log_frame.grid(row=8, column=0, columnspan=3, sticky=tk.NSEW)
            self.main_frame.rowconfigure(8, weight=1)
        else:
            self.log_frame.grid_remove()
            self.main_frame.rowconfigure(8, weight=0)

    # --- Événements UI ---

    def _on_url_modified(self, *_args):
        current = self.url_var.get().strip()
        if self.analyzed_url and current != self.analyzed_url:
            self.analyzed_url = None
            self.analyzed_title = None
            self.analyzed_duration = 0
            self.analyzed_thumb_url = None
            self.quality_choices = [self.AUTO_CHOICE]
            self.last_video_quality_label = self.AUTO_CHOICE["label"]
            self.quality_combo.configure(values=[self.AUTO_CHOICE["label"]])
            if self.FORMAT_OPTIONS[self.format_var.get()] in ("mp3", "aac"):
                self.quality_var.set("Audio 192 kbps")
            else:
                self.quality_var.set(self.AUTO_CHOICE["label"])
            self.video_info_label.configure(
                text="URL modifiée : cliquez sur 'Analyser' (optionnel) ou '+ Ajouter à la file'."
            )

    def _on_format_changed(self, _event=None):
        output_format = self.FORMAT_OPTIONS[self.format_var.get()]
        if output_format in ("mp3", "aac"):
            current_q = self.quality_var.get()
            if any(c["label"] == current_q for c in self.quality_choices):
                self.last_video_quality_label = current_q
            self.quality_combo.configure(state=tk.DISABLED)
            if self.analyzed_duration > 0:
                est_audio = int((192 * 1000 / 8) * self.analyzed_duration)
                self.quality_var.set(f"Audio 192 kbps (~{format_size(est_audio)})")
            else:
                self.quality_var.set("Audio 192 kbps")
        else:
            self.quality_combo.configure(state="readonly")
            labels = [c["label"] for c in self.quality_choices]
            if self.last_video_quality_label in labels:
                self.quality_var.set(self.last_video_quality_label)
            elif labels:
                self.quality_var.set(labels[0])

    def browse_folder(self):
        current = normalize_user_path(self.download_path.get()) or APP_DIR
        folder = filedialog.askdirectory(initialdir=current if os.path.isdir(current) else APP_DIR)
        if folder:
            self.download_path.set(folder)
            self._ensure_current_subdirs()
            self._save_state()
            self.log(f"📁 Dossier défini : {folder} (sous-dossiers vidéos/ et music/ prêts)")

    def browse_cookies(self):
        current = normalize_user_path(self.cookies_path.get())
        init_dir = os.path.dirname(current) if (current and os.path.isdir(os.path.dirname(current))) else APP_DIR
        filepath = filedialog.askopenfilename(
            title="Sélectionner un fichier cookies.txt",
            initialdir=init_dir,
            filetypes=[("Fichiers cookies (.txt)", "*.txt"), ("Tous les fichiers", "*.*")],
        )
        if filepath:
            self.cookies_path.set(filepath)
            self._save_state()
            if self._get_valid_cookiefile():
                self.log(f"🍪 Fichier cookies activé : {filepath}")
            else:
                self.log(f"⚠️ Ce fichier cookies.txt semble vide (0 cookie) : {filepath}")

    def clear_cookies(self):
        self.cookies_path.set("")
        self._save_state()
        self.log("🍪 Fichier cookies retiré.")

    # --- Logs ---

    def log(self, message):
        self.root.after(0, self._append_log, strip_ansi(message))

    def _append_log(self, message):
        self.status_text.configure(state=tk.NORMAL)
        self.status_text.insert(tk.END, message + "\n")
        self.status_text.see(tk.END)
        self.status_text.configure(state=tk.DISABLED)

    # --- Préanalyse ---

    def extract_quality_choices(self, info):
        if not info:
            return [self.AUTO_CHOICE]
        if "entries" in info:
            return [{
                "label": "Meilleure disponible (Auto - Playlist)",
                "mode": "auto",
                "value": None,
                "has_audio": True,
                "size": 0,
            }]

        formats = info.get("formats") or []
        if not formats:
            return [self.AUTO_CHOICE]

        duration = info.get("duration") or 0

        audio_formats = [
            f for f in formats
            if f.get("acodec") not in (None, "none") and f.get("vcodec") == "none"
        ]
        best_audio = max(audio_formats, key=lambda f: f.get("abr") or f.get("tbr") or 0, default=None)
        best_audio_size, _ = estimate_format_bytes(best_audio, duration)

        video_formats = [f for f in formats if f.get("vcodec") != "none"]
        by_height = {}

        for f in video_formats:
            h = f.get("height")
            w = f.get("width")
            if not h:
                continue

            fps = f.get("fps") or 0
            raw_size, is_est = estimate_format_bytes(f, duration)
            has_audio = f.get("acodec") not in (None, "none")
            est_size = raw_size + best_audio_size if (raw_size and not has_audio and best_audio_size) else raw_size
            tbr = f.get("tbr") or 0

            if h not in by_height:
                by_height[h] = {
                    "height": h,
                    "width": w or 0,
                    "fps": fps,
                    "size": est_size,
                    "is_est": is_est,
                    "tbr": tbr,
                }
            else:
                cur = by_height[h]
                cur["fps"] = max(cur["fps"], fps)
                if est_size > cur["size"]:
                    cur["size"] = est_size
                    cur["is_est"] = is_est
                cur["tbr"] = max(cur["tbr"], tbr)
                if w and not cur["width"]:
                    cur["width"] = w

        choices = [dict(self.AUTO_CHOICE)]

        if by_height:
            for item in sorted(by_height.values(), key=lambda x: x["height"], reverse=True):
                h, w, fps, size = item["height"], item["width"], item["fps"], item["size"]
                if w and h > w:
                    base = f"{w}p (Vertical {w}x{h})"
                else:
                    tag = self.RESOLUTION_TAGS.get(h)
                    base = f"{h}p ({tag})" if tag else f"{h}p"
                if fps >= 48:
                    base += f" - {int(round(fps))}fps"
                size_txt = format_size(size)
                prefix = "~" if item["is_est"] else ""
                label = f"{base} ({prefix}{size_txt})" if size_txt else base
                choices.append({
                    "label": label,
                    "mode": "height",
                    "value": h,
                    "has_audio": True,
                    "size": size,
                })
        else:
            seen_labels = set()
            for f in sorted(video_formats, key=lambda x: x.get("tbr") or 0, reverse=True):
                fid = f.get("format_id")
                if not fid:
                    continue
                note = f.get("format_note") or f.get("resolution") or f.get("format") or fid
                ext = f.get("ext") or "?"
                raw_size, is_est = estimate_format_bytes(f, duration)
                has_audio = f.get("acodec") not in (None, "none")
                est_size = raw_size + best_audio_size if (raw_size and not has_audio and best_audio_size) else raw_size
                size_txt = format_size(est_size)
                prefix = "~" if is_est else ""
                label = f"{note} ({ext})" + (f" ({prefix}{size_txt})" if size_txt else "")
                if label in seen_labels:
                    label = f"{label} [{fid}]"
                seen_labels.add(label)
                choices.append({
                    "label": label,
                    "mode": "format_id",
                    "value": fid,
                    "has_audio": has_audio,
                    "size": est_size,
                })

        if len(choices) > 1 and choices[1]["size"] > 0:
            top_sz = choices[1]["size"]
            choices[0]["size"] = top_sz
            choices[0]["label"] = f"Meilleure disponible (Auto ~{format_size(top_sz)})"

        return choices

    def start_analysis(self):
        if self.is_analyzing:
            return

        url = self.url_var.get().strip()
        if not url:
            messagebox.showerror("Erreur", "Veuillez entrer une URL à analyser.")
            return

        use_impersonate = self.impersonate_var.get()
        if use_impersonate and not HAS_CURL_CFFI:
            messagebox.showwarning(
                "curl_cffi manquant",
                "L'option 'Simuler Chrome' nécessite curl_cffi.\n"
                "Installez-le avec : pip install -U \"yt-dlp[default,curl-cffi,deno]\""
            )

        cookiefile = self._get_valid_cookiefile()

        self.is_analyzing = True
        self.analyze_btn.configure(state=tk.DISABLED, text="Analyse...")
        self.video_info_label.configure(text="Analyse en cours...")
        self.log(f"🔎 Analyse : {url}")

        thread = threading.Thread(
            target=self._analysis_worker,
            args=(url, use_impersonate, self.playlist_var.get(), cookiefile),
            daemon=True,
        )
        thread.start()

    def _analysis_worker(self, url, use_impersonate, download_playlist, cookiefile):
        try:
            opts = {
                "quiet": True,
                "noplaylist": not download_playlist,
                "extract_flat": "in_playlist" if download_playlist else False,
                "socket_timeout": 15,
                "color": "never",
                "retries": 3,
                "logger": YTDLPLogger(self.log, "[Analyse]"),
            }
            if cookiefile:
                opts["cookiefile"] = cookiefile
            if use_impersonate and ImpersonateTarget is not None:
                opts["impersonate"] = ImpersonateTarget.from_str("chrome")

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)

            choices = self.extract_quality_choices(info)
            title = info.get("title", "Sans titre") if info else "Sans titre"
            extractor = (info.get("extractor_key") or info.get("extractor") or "Site") if info else "Site"
            raw_duration = (info.get("duration") or 0) if info else 0
            thumb_url = pick_thumbnail_url(info)

            self.root.after(
                0, self._on_analysis_finished, True, url, title, extractor, raw_duration, thumb_url, choices, None
            )

        except Exception as e:
            clean_err = strip_ansi(e)
            self.log(f"[Analyse] Échec : {clean_err}")
            self.root.after(
                0, self._on_analysis_finished, False, url, None, None, 0, None, None, clean_err
            )

    def _on_analysis_finished(self, success, url, title, extractor, raw_duration, thumb_url, choices, error_msg):
        self.is_analyzing = False
        self.analyze_btn.configure(state=tk.NORMAL, text="Analyser")
        duration_str = format_duration(raw_duration)

        if success:
            if self.url_var.get().strip() == url:
                self.analyzed_url = url
                self.analyzed_title = title
                self.analyzed_duration = raw_duration
                self.analyzed_thumb_url = thumb_url
                self.quality_choices = choices
                labels = [c["label"] for c in choices]
                self.quality_combo.configure(values=labels)
                self.last_video_quality_label = labels[0]
                self._on_format_changed()

                top_size = choices[0]["size"] if choices else 0
                size_info = f" • Max ~{format_size(top_size)}" if top_size > 0 else ""
                self.video_info_label.configure(text=f"[{extractor}] {title} ({duration_str}{size_info})")
            nb_res = max(0, len(choices) - 1)
            self.log(f"✅ Analyse OK : [{extractor}] {title} ({duration_str}) — {nb_res} qualité(s) trouvée(s).")
        else:
            if self.url_var.get().strip() == url:
                self.video_info_label.configure(text="Échec de l'analyse.")
            messagebox.showerror("Erreur d'analyse", f"Impossible d'analyser cette URL :\n{error_msg}")

    # --- Vignettes ---

    def _request_thumbnail(self, job_id, thumb_url):
        job = self.jobs.get(job_id)
        if not thumb_url or not job:
            return
        if not job["thumb_url"]:
            job["thumb_url"] = thumb_url
            self._save_state()
        if not HAS_PIL or job["thumb_requested"]:
            return
        job["thumb_requested"] = True
        threading.Thread(
            target=self._thumbnail_worker,
            args=(job_id, thumb_url),
            daemon=True,
        ).start()

    def _thumbnail_worker(self, job_id, thumb_url):
        try:
            req = urllib.request.Request(thumb_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
            pil_img = Image.open(io.BytesIO(data)).convert("RGB")
            resample = getattr(Image, "Resampling", Image).LANCZOS
            pil_img = ImageOps.fit(pil_img, (THUMB_W, THUMB_H), resample)
            self.root.after(0, self._apply_thumbnail, job_id, pil_img)
        except Exception:
            pass

    def _apply_thumbnail(self, job_id, pil_img):
        job = self.jobs.get(job_id)
        if not job:
            return
        card = job["widgets"].get("card")
        if not card or not card.winfo_exists():
            return
        photo = ImageTk.PhotoImage(pil_img)
        job["thumb_photo"] = photo
        job["widgets"]["thumb_label"].configure(image=photo, text="")

    # --- Cartes & File de jobs ---

    def _get_selected_quality(self):
        selected_label = self.quality_var.get()
        for choice in self.quality_choices:
            if choice["label"] == selected_label:
                return choice
        return self.quality_choices[0] if self.quality_choices else self.AUTO_CHOICE

    def _format_meta_line(self, job):
        est = job.get("estimated_size") or 0
        size_part = f" • ~{format_size(est)}" if (est > 0 and job["state"] != "done") else ""
        return f"{job['format_desc']}{size_part}  •  Statut : {job['status']}"

    def _create_job_card(self, job):
        self.empty_label.pack_forget()

        card = ttk.Frame(self.cards_container, relief="groove", borderwidth=1, padding=8)
        card.pack(fill=tk.X, padx=4, pady=4)
        card.columnconfigure(1, weight=1)

        thumb_text = "Aperçu..." if HAS_PIL else "Pas de\nvignette"
        thumb_label = ttk.Label(
            card,
            image=self.placeholder_img,
            text=thumb_text,
            compound=tk.CENTER,
            foreground="#444444",
        )
        thumb_label.grid(row=0, column=0, rowspan=3, padx=(0, 12), sticky=tk.W)

        title_label = ttk.Label(
            card,
            text=f"#{job['id']} • {truncate_text(job['title'])}",
            font=("TkDefaultFont", 10, "bold"),
            anchor=tk.W,
        )
        title_label.grid(row=0, column=1, sticky=tk.EW)

        meta_label = ttk.Label(
            card,
            text=self._format_meta_line(job),
            foreground="#444444",
            anchor=tk.W,
        )
        meta_label.grid(row=1, column=1, sticky=tk.EW, pady=(2, 4))

        prog_frame = ttk.Frame(card)
        prog_frame.grid(row=2, column=1, sticky=tk.EW)
        prog_frame.columnconfigure(0, weight=1)

        pbar = ttk.Progressbar(prog_frame, mode="determinate", maximum=100)
        pbar.grid(row=0, column=0, sticky=tk.EW)

        init_prog = "En attente" if job["state"] == "queued" else "Interrompu"
        if job.get("estimated_size", 0) > 0:
            init_prog += f" (~{format_size(job['estimated_size'])})"

        prog_label = ttk.Label(prog_frame, text=init_prog, width=32, anchor=tk.E)
        prog_label.grid(row=0, column=1, padx=(8, 0))

        btn_col = ttk.Frame(card)
        btn_col.grid(row=0, column=2, rowspan=3, padx=(12, 2), sticky=tk.E)

        primary_btn = ttk.Button(
            btn_col,
            text="Annuler",
            width=11,
            command=lambda jid=job["id"]: self._on_primary_card_btn(jid),
        )
        remove_btn = ttk.Button(
            btn_col,
            text="Retirer",
            width=11,
            command=lambda jid=job["id"]: self._remove_job_card(jid),
        )

        job["widgets"] = {
            "card": card,
            "thumb_label": thumb_label,
            "title_label": title_label,
            "meta_label": meta_label,
            "pbar": pbar,
            "prog_label": prog_label,
            "primary_btn": primary_btn,
            "remove_btn": remove_btn,
        }
        self._sync_card_buttons(job)

    def _sync_card_buttons(self, job):
        w = job["widgets"]
        if not w or not w["card"].winfo_exists():
            return
        p_btn = w["primary_btn"]
        r_btn = w["remove_btn"]
        state = job["state"]

        if state in ("queued", "running"):
            p_btn.configure(text="Annuler", state=tk.NORMAL)
            p_btn.grid(row=0, column=0, pady=1)
            r_btn.grid_remove()
        elif state == "cancelling":
            p_btn.configure(text="...", state=tk.DISABLED)
            p_btn.grid(row=0, column=0, pady=1)
            r_btn.grid_remove()
        elif state == "paused":
            p_btn.configure(text="Reprendre", state=tk.NORMAL)
            p_btn.grid(row=0, column=0, pady=(0, 3))
            r_btn.grid(row=1, column=0)
        elif state == "error":
            p_btn.configure(text="Réessayer", state=tk.NORMAL)
            p_btn.grid(row=0, column=0, pady=(0, 3))
            r_btn.grid(row=1, column=0)
        else:
            p_btn.grid_remove()
            r_btn.grid(row=0, column=0)

    def _enqueue_job(
        self,
        url,
        output_format,
        format_desc,
        quality_choice,
        out_dir,
        download_playlist,
        use_impersonate,
        initial_title,
        initial_thumb,
        estimated_size=0,
        resolved_out_dir=None,
        start_immediately=True,
        save_after=True,
    ):
        job_id = self.next_job_id
        self.next_job_id += 1

        initial_state = "queued" if start_immediately else "paused"
        initial_status = "En attente" if start_immediately else "⏸ Interrompu"

        job = {
            "id": job_id,
            "url": url,
            "title": initial_title,
            "output_format": output_format,
            "format_desc": format_desc,
            "quality_choice": quality_choice,
            "estimated_size": estimated_size or (quality_choice.get("size", 0) if quality_choice else 0),
            "out_dir": out_dir,
            "resolved_out_dir": resolved_out_dir,
            "download_playlist": download_playlist,
            "use_impersonate": use_impersonate,
            "cookiefile": self._get_valid_cookiefile(),
            "state": initial_state,
            "status": initial_status,
            "cancel_event": threading.Event(),
            "thumb_requested": False,
            "thumb_url": initial_thumb,
            "thumb_photo": None,
            "final_path": None,
            "widgets": {},
        }

        self.jobs[job_id] = job
        self._create_job_card(job)

        if start_immediately:
            self.pending_queue.append(job_id)

        if initial_thumb:
            self._request_thumbnail(job_id, initial_thumb)

        if save_after:
            self._save_state()

        if start_immediately:
            self.log(f"[#{job_id}] Ajouté ({format_desc}) : {url}")
            self._dispatch_jobs()

    def enqueue_download(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showerror("Erreur", "Veuillez entrer une URL.")
            return

        out_dir = normalize_user_path(self.download_path.get())
        if not out_dir:
            messagebox.showerror("Erreur", "Veuillez choisir un dossier de destination.")
            return

        try:
            ensure_download_subdirs(out_dir)
        except OSError as e:
            messagebox.showerror("Erreur", f"Impossible de créer les dossiers vidéos/ et music/ :\n{e}")
            return

        output_format = self.FORMAT_OPTIONS[self.format_var.get()]
        is_analyzed = self.analyzed_url == url
        playlist_flag = self.playlist_var.get()

        if output_format in ("mp3", "aac"):
            quality_choice = self.AUTO_CHOICE
            format_desc = self.format_var.get()
            est_size = int((192 * 1000 / 8) * self.analyzed_duration) if (is_analyzed and self.analyzed_duration > 0) else 0
        else:
            quality_choice = self._get_selected_quality()
            short_q = re.sub(r"\s*\([~0-9.,]+\s*[KMG]iB\)$", "", quality_choice["label"])
            format_desc = f"{output_format.upper()} • {short_q}"
            est_size = quality_choice.get("size", 0)

        if playlist_flag:
            format_desc += " (Playlist)"

        initial_title = self.analyzed_title if (is_analyzed and self.analyzed_title) else url
        initial_thumb = self.analyzed_thumb_url if is_analyzed else None

        self._enqueue_job(
            url=url,
            output_format=output_format,
            format_desc=format_desc,
            quality_choice=quality_choice,
            out_dir=out_dir,
            download_playlist=playlist_flag,
            use_impersonate=self.impersonate_var.get(),
            initial_title=initial_title,
            initial_thumb=initial_thumb,
            estimated_size=est_size,
        )

        self.url_var.set("")
        self.url_entry.focus_set()

    def _on_primary_card_btn(self, job_id):
        job = self.jobs.get(job_id)
        if not job:
            return
        if job["state"] in ("paused", "error"):
            self.resume_job(job_id)
        elif job["state"] in ("queued", "running"):
            self._cancel_job(job_id)

    def resume_job(self, job_id):
        job = self.jobs.get(job_id)
        if not job or job["state"] not in ("paused", "error"):
            return
        job["cancel_event"].clear()
        job["state"] = "queued"
        job["status"] = "En attente"
        job["cookiefile"] = self._get_valid_cookiefile()
        w = job["widgets"]
        if w.get("card") and w["card"].winfo_exists():
            w["meta_label"].configure(text=self._format_meta_line(job))
            prog_txt = "En attente"
            if job.get("estimated_size", 0) > 0:
                prog_txt += f" (~{format_size(job['estimated_size'])})"
            w["prog_label"].configure(text=prog_txt)
            w["pbar"].stop()
            w["pbar"].configure(mode="determinate")
            w["pbar"]["value"] = 0.0
            self._sync_card_buttons(job)
        self.pending_queue.append(job_id)
        self._save_state()
        self.log(f"[#{job_id}] Reprise programmée : {job['title']}")
        self._dispatch_jobs()

    def resume_all_jobs(self):
        resumed = False
        for job_id in list(self.jobs.keys()):
            if self.jobs[job_id]["state"] in ("paused", "error"):
                self.resume_job(job_id)
                resumed = True
        if not resumed:
            self.log("ℹ️ Aucun téléchargement interrompu ou en erreur à reprendre.")

    def _remove_job_card(self, job_id):
        job = self.jobs.get(job_id)
        if not job or job["state"] in ("running", "cancelling"):
            return
        self.jobs.pop(job_id, None)
        if job["widgets"].get("card"):
            job["widgets"]["card"].destroy()
        if not self.jobs:
            self.empty_label.pack(fill=tk.X)
        self._save_state()

    def _dispatch_jobs(self):
        try:
            max_workers = max(1, int(self.concurrency_var.get()))
        except ValueError:
            max_workers = 1

        current_cookiefile = self._get_valid_cookiefile()

        while len(self.active_job_ids) < max_workers and self.pending_queue:
            job_id = self.pending_queue.popleft()
            job = self.jobs.get(job_id)
            if not job or job["state"] != "queued" or job["cancel_event"].is_set():
                continue

            job["cookiefile"] = current_cookiefile
            job["state"] = "running"
            self.active_job_ids.add(job_id)
            self._update_job_ui(job_id, "Démarrage...", "Connexion...", indeterminate=True)
            self._sync_card_buttons(job)

            t = threading.Thread(target=self._download_worker, args=(job,), daemon=True)
            t.start()

    def cancel_all_jobs(self):
        for job_id in list(self.jobs.keys()):
            if self.jobs[job_id]["state"] in ("queued", "running"):
                self._cancel_job(job_id)

    def _cancel_job(self, job_id):
        job = self.jobs.get(job_id)
        if not job or job["state"] not in ("queued", "running"):
            return
        job["cancel_event"].set()
        w = job["widgets"]
        if job_id in self.active_job_ids:
            job["state"] = "cancelling"
            job["status"] = "Annulation..."
            w["meta_label"].configure(text=self._format_meta_line(job))
            self._sync_card_buttons(job)
            self.log(f"[#{job_id}] Annulation demandée...")
        else:
            job["state"] = "cancelled"
            job["status"] = "⛔ Annulé"
            w["meta_label"].configure(text=self._format_meta_line(job))
            w["prog_label"].configure(text="Annulé")
            self._sync_card_buttons(job)
            self._save_state()
            self.log(f"[#{job_id}] Retiré de la file.")

    def clear_finished_jobs(self):
        for job_id in list(self.jobs.keys()):
            if self.jobs[job_id]["state"] in ("done", "cancelled", "error"):
                self._remove_job_card(job_id)

    # --- Exécution yt-dlp ---

    def build_ydl_opts(self, job, target_outtmpl, prog_prefix="", force_single=False):
        job_id = job["id"]
        cancel_event = job["cancel_event"]
        last_ui_update = [0.0]

        def progress_hook(d):
            if cancel_event.is_set():
                raise yt_dlp.utils.DownloadCancelled("Annulé par l'utilisateur.")

            info_dict = d.get("info_dict") or {}
            title = None if prog_prefix else info_dict.get("title")
            thumb_url = pick_thumbnail_url(info_dict)
            if thumb_url and not job["thumb_requested"]:
                self.root.after(0, self._request_thumbnail, job_id, thumb_url)

            status = d.get("status")
            now = time.monotonic()

            if status == "downloading":
                if now - last_ui_update[0] < 0.25:
                    return
                last_ui_update[0] = now

                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                spd = format_speed(d.get("speed"))
                eta = format_eta(d.get("eta"))

                if total > 0:
                    pct = min(100.0, (downloaded / total) * 100.0)
                    prog_txt = f"{prog_prefix}{pct:.1f}% • {format_size(downloaded)}/{format_size(total)} • {spd} ({eta})"
                    self.root.after(0, self._update_job_ui, job_id, "En cours", prog_txt, title, pct, False, total)
                else:
                    prog_txt = f"{prog_prefix}{format_size(downloaded)} • {spd}"
                    self.root.after(0, self._update_job_ui, job_id, "En cours", prog_txt, title, 0, True, 0)

            elif status == "finished":
                if d.get("filename"):
                    job["final_path"] = d["filename"]
                total = d.get("total_bytes") or d.get("downloaded_bytes") or 0
                done_txt = f"{prog_prefix}100% • {format_size(total)}" if total > 0 else f"{prog_prefix}100%"
                self.root.after(0, self._update_job_ui, job_id, "Finalisation", done_txt, title, 100.0, False, total)

        def postprocessor_hook(d):
            if cancel_event.is_set():
                raise yt_dlp.utils.DownloadCancelled("Annulé par l'utilisateur.")
            info_dict = d.get("info_dict") or {}
            if d.get("status") == "started":
                pp = d.get("postprocessor", "FFmpeg")
                self.root.after(0, self._update_job_ui, job_id, "Traitement", f"{prog_prefix}{pp}...", None, 100.0, True, 0)
            elif d.get("status") == "finished":
                fp = info_dict.get("filepath")
                if fp:
                    job["final_path"] = fp

        noplaylist = True if force_single else (not job["download_playlist"])

        opts = {
            "outtmpl": target_outtmpl,
            "noplaylist": noplaylist,
            "windowsfilenames": True,
            "continuedl": True,
            "nopart": False,
            "socket_timeout": 15,
            "color": "never",
            "retries": 3,
            "fragment_retries": 3,
            "logger": YTDLPLogger(self.log, f"[#{job_id}]"),
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
        }

        if job.get("cookiefile"):
            opts["cookiefile"] = job["cookiefile"]
        if job["use_impersonate"] and ImpersonateTarget is not None:
            opts["impersonate"] = ImpersonateTarget.from_str("chrome")

        output_format = job["output_format"]
        q = job["quality_choice"]

        if output_format in ("mp3", "aac"):
            ffmpeg_codec = "m4a" if output_format == "aac" else "mp3"
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": ffmpeg_codec,
                    "preferredquality": "192",
                }
            ]
            if ffmpeg_codec == "mp3":
                opts["postprocessor_args"] = {"ffmpeg": ["-id3v2_version", "3"]}
        else:
            mode = q["mode"]
            val = q["value"]

            if output_format == "mp4":
                opts["merge_output_format"] = "mp4"
                if mode == "height":
                    opts["format"] = (
                        f"bestvideo[height={val}][ext=mp4]+bestaudio[ext=m4a]/"
                        f"bestvideo[height={val}]+bestaudio/"
                        f"best[height={val}]/"
                        f"bestvideo[height<={val}]+bestaudio/"
                        f"best[height<={val}]"
                    )
                elif mode == "format_id":
                    opts["format"] = val if q.get("has_audio") else f"{val}+bestaudio/{val}"
                else:
                    opts["format"] = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
            else:
                if mode == "height":
                    opts["format"] = (
                        f"bestvideo[height={val}]+bestaudio/"
                        f"best[height={val}]/"
                        f"bestvideo[height<={val}]+bestaudio/"
                        f"best[height<={val}]"
                    )
                elif mode == "format_id":
                    opts["format"] = val if q.get("has_audio") else f"{val}+bestaudio/{val}"
                else:
                    opts["format"] = "bestvideo+bestaudio/best"

        return opts

    def _update_job_ui(self, job_id, status, progress_text, title=None, percent=0.0, indeterminate=False, total_bytes=0):
        job = self.jobs.get(job_id)
        if not job or job["state"] not in ("queued", "running", "cancelling"):
            return
        w = job["widgets"]
        if not w.get("card") or not w["card"].winfo_exists():
            return

        if total_bytes and total_bytes > 0 and job.get("estimated_size", 0) != total_bytes:
            job["estimated_size"] = total_bytes

        if title and title != job["title"]:
            job["title"] = title
            w["title_label"].configure(text=f"#{job_id} • {truncate_text(title)}")
            self._save_state()

        if not job["cancel_event"].is_set():
            job["status"] = status
        w["meta_label"].configure(text=self._format_meta_line(job))
        w["prog_label"].configure(text=progress_text)

        pbar = w["pbar"]
        if indeterminate:
            if str(pbar["mode"]) != "indeterminate":
                pbar.configure(mode="indeterminate")
                pbar.start(10)
        else:
            if str(pbar["mode"]) != "determinate":
                pbar.stop()
                pbar.configure(mode="determinate")
            pbar["value"] = percent

    def _download_single_audio(self, job, target_url, music_dir, prog_prefix="", forced_dir=None):
        job_id = job["id"]
        self.root.after(0, self._update_job_ui, job_id, "Recherche métadonnées...", f"{prog_prefix}Métadonnées...", None, 0, True, 0)

        opts = self.build_ydl_opts(job, os.path.join(music_dir, "%(title)s.%(ext)s"), prog_prefix=prog_prefix, force_single=True)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target_url, download=False)
            if job["cancel_event"].is_set():
                raise yt_dlp.utils.DownloadCancelled("Annulé par l'utilisateur.")

            title_now = info.get("title") if info else None
            thumb_now = pick_thumbnail_url(info)
            if thumb_now and not job["thumb_requested"]:
                self.root.after(0, self._request_thumbnail, job_id, thumb_now)
            if title_now and not prog_prefix:
                self.root.after(0, self._update_job_ui, job_id, "Recherche métadonnées...", "Analyse...", title_now, 0, True, 0)

            meta = resolve_music_metadata(info, job["cancel_event"])
            if job["cancel_event"].is_set():
                raise yt_dlp.utils.DownloadCancelled("Annulé par l'utilisateur.")

            if forced_dir:
                target_dir = forced_dir
                os.makedirs(target_dir, exist_ok=True)
            else:
                safe_artist = sanitize_folder_name(meta["artist"]) if meta["artist"] else ""
                if safe_artist:
                    target_dir = os.path.join(music_dir, safe_artist)
                    os.makedirs(target_dir, exist_ok=True)
                    self.log(f"[#{job_id}] 🎵 Artiste ({meta['source']}) : {meta['artist']} → music/{safe_artist}/")
                else:
                    target_dir = music_dir
                    self.log(f"[#{job_id}] 🎵 Artiste non trouvé → téléchargement direct dans music/")

            target_outtmpl = os.path.join(target_dir, "%(title)s.%(ext)s")
            if isinstance(ydl.params.get("outtmpl"), dict):
                ydl.params["outtmpl"]["default"] = target_outtmpl
            else:
                ydl.params["outtmpl"] = target_outtmpl

            if not prog_prefix:
                job["resolved_out_dir"] = target_dir
                self.root.after(0, self._save_state)

            info = ydl.process_ie_result(info, download=True)

        final_path = job.get("final_path")
        if info and info.get("requested_downloads"):
            fp = info["requested_downloads"][0].get("filepath")
            if fp:
                final_path = fp

        if final_path and os.path.isfile(final_path):
            self.root.after(0, self._update_job_ui, job_id, "Écriture tags...", f"{prog_prefix}Tags...", None, 100.0, True, 0)
            if write_audio_metadata(final_path, meta):
                details = [x for x in (meta.get("artist"), meta.get("album"), meta.get("year"), meta.get("genre")) if x]
                if details:
                    self.log(f"[#{job_id}] 🏷️ Tags : {' • '.join(details)}")

        size = os.path.getsize(final_path) if (final_path and os.path.isfile(final_path)) else 0
        return title_now, size

    def _download_single_video(self, job, target_url, target_dir, prog_prefix=""):
        opts = self.build_ydl_opts(job, os.path.join(target_dir, "%(title)s.%(ext)s"), prog_prefix=prog_prefix, force_single=True)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target_url, download=True)
        title = info.get("title") if info else None
        thumb_url = pick_thumbnail_url(info)
        if thumb_url and not job["thumb_requested"]:
            self.root.after(0, self._request_thumbnail, job["id"], thumb_url)

        final_path = job.get("final_path")
        if info and info.get("requested_downloads"):
            fp = info["requested_downloads"][0].get("filepath")
            if fp:
                final_path = fp
        size = os.path.getsize(final_path) if (final_path and os.path.isfile(final_path)) else 0
        return title, size

    def _download_worker(self, job):
        job_id = job["id"]
        try:
            videos_dir, music_dir = ensure_download_subdirs(job["out_dir"])
            output_format = job["output_format"]
            is_audio = output_format in ("mp3", "aac")

            if job["download_playlist"]:
                self.root.after(0, self._update_job_ui, job_id, "Lecture playlist...", "Extraction liste...", None, 0, True, 0)
                flat_opts = {
                    "quiet": True,
                    "noplaylist": False,
                    "extract_flat": "in_playlist",
                    "socket_timeout": 15,
                    "color": "never",
                    "retries": 3,
                    "logger": YTDLPLogger(self.log, f"[#{job_id}]"),
                }
                if job.get("cookiefile"):
                    flat_opts["cookiefile"] = job["cookiefile"]
                if job["use_impersonate"] and ImpersonateTarget is not None:
                    flat_opts["impersonate"] = ImpersonateTarget.from_str("chrome")

                with yt_dlp.YoutubeDL(flat_opts) as ydl:
                    flat_info = ydl.extract_info(job["url"], download=False)

                if job["cancel_event"].is_set():
                    raise yt_dlp.utils.DownloadCancelled("Annulé par l'utilisateur.")

                if flat_info and "entries" in flat_info:
                    raw_entries = list(itertools.islice(flat_info["entries"], MAX_PLAYLIST_ITEMS))
                    entries = [e for e in raw_entries if e]
                    total_items = len(entries)
                    pl_title = flat_info.get("title") or "Playlist"

                    if total_items == 0:
                        raise ValueError("La playlist est vide ou inaccessible.")

                    thumb_pl = pick_thumbnail_url(flat_info)
                    if thumb_pl and not job["thumb_requested"]:
                        self.root.after(0, self._request_thumbnail, job_id, thumb_pl)

                    self.root.after(0, self._update_job_ui, job_id, "Playlist", f"0/{total_items} pistes", pl_title, 0, False, 0)
                    self.log(f"[#{job_id}] 📑 Playlist « {pl_title} » : {total_items} piste(s) détectée(s).")

                    video_pl_dir = videos_dir
                    if not is_audio:
                        safe_pl = sanitize_folder_name(pl_title)
                        if safe_pl:
                            video_pl_dir = os.path.join(videos_dir, safe_pl)
                            os.makedirs(video_pl_dir, exist_ok=True)

                    ok_count = 0
                    total_bytes = 0

                    for idx, entry in enumerate(entries, start=1):
                        if job["cancel_event"].is_set():
                            raise yt_dlp.utils.DownloadCancelled("Annulé par l'utilisateur.")

                        entry_url = resolve_flat_entry_url(entry)
                        entry_title = entry.get("title") or f"Piste {idx}"
                        prefix = f"Piste {idx}/{total_items} • "

                        if not entry_url:
                            self.log(f"[#{job_id}] ⚠️ {prefix}ignorée (URL indisponible : {entry_title})")
                            continue

                        self.log(f"[#{job_id}] ⬇️ {prefix}{entry_title}")
                        job["final_path"] = None

                        try:
                            if is_audio:
                                _, sz = self._download_single_audio(job, entry_url, music_dir, prog_prefix=prefix)
                            else:
                                _, sz = self._download_single_video(job, entry_url, video_pl_dir, prog_prefix=prefix)
                            ok_count += 1
                            total_bytes += sz
                        except yt_dlp.utils.DownloadCancelled:
                            raise
                        except Exception as item_err:
                            self.log(f"[#{job_id}] ⚠️ {prefix}échec ({strip_ansi(item_err)})")

                    if ok_count == 0:
                        raise RuntimeError("Aucune piste de la playlist n'a pu être téléchargée.")

                    done_text = f"{ok_count}/{total_items} pistes • {format_size(total_bytes)}" if total_bytes > 0 else f"{ok_count}/{total_items} pistes"
                    self.root.after(0, self._on_job_finished, job_id, "done", "✅ Terminé", done_text, pl_title, total_bytes, None)
                    return

            if is_audio:
                title, final_size = self._download_single_audio(
                    job,
                    job["url"],
                    music_dir,
                    forced_dir=job.get("resolved_out_dir"),
                )
            else:
                job["resolved_out_dir"] = videos_dir
                title, final_size = self._download_single_video(job, job["url"], videos_dir)

            done_text = f"100% • {format_size(final_size)}" if final_size > 0 else "100%"
            self.root.after(0, self._on_job_finished, job_id, "done", "✅ Terminé", done_text, title, final_size, None)

        except yt_dlp.utils.DownloadCancelled:
            self.root.after(0, self._on_job_finished, job_id, "cancelled", "⛔ Annulé", "Annulé", None, 0, None)

        except Exception as e:
            if job["cancel_event"].is_set():
                self.root.after(0, self._on_job_finished, job_id, "cancelled", "⛔ Annulé", "Annulé", None, 0, None)
            else:
                clean_err = strip_ansi(e)
                self.root.after(0, self._on_job_finished, job_id, "error", "❌ Erreur", "Échec", None, 0, clean_err)

    def _on_job_finished(self, job_id, final_state, final_status, final_progress, title, final_size, error_msg):
        self.active_job_ids.discard(job_id)
        job = self.jobs.get(job_id)
        if job and job["widgets"].get("card") and job["widgets"]["card"].winfo_exists():
            job["state"] = final_state
            job["status"] = final_status
            if title:
                job["title"] = title
            if final_size and final_size > 0:
                job["estimated_size"] = final_size

            w = job["widgets"]
            w["title_label"].configure(text=f"#{job_id} • {truncate_text(job['title'])}")
            size_suffix = f" ({format_size(final_size)})" if (final_state == "done" and final_size > 0) else ""
            w["meta_label"].configure(text=f"{job['format_desc']}  •  Statut : {final_status}{size_suffix}")
            w["prog_label"].configure(text=final_progress)

            pbar = w["pbar"]
            pbar.stop()
            pbar.configure(mode="determinate")
            pbar["value"] = 100.0 if final_state == "done" else 0.0

            self._sync_card_buttons(job)

            if final_state == "done":
                self.log(f"[#{job_id}] ✅ Terminé{size_suffix} : {job['title']}")
            elif final_state == "cancelled":
                self.log(f"[#{job_id}] ⛔ Annulé.")
            else:
                self.log(f"[#{job_id}] ❌ Erreur : {error_msg}")

        self._save_state()
        self._dispatch_jobs()


def main():
    root = tk.Tk()
    VideoDownloaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()