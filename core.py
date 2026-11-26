"""Shared download engine for Playlist Studio.

Both the Streamlit UI (``app.py``) and the command-line tool (``download.py``)
use this module, so behaviour can never drift between the two front-ends.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import imageio_ffmpeg
import yt_dlp

DOWNLOAD_DIR = "downloads"
MAX_WORKERS = 4
ARCHIVE_NAME = ".archive.txt"
MANIFEST_NAME = ".manifest.json"

AUDIO_QUALITIES: list[tuple[str, str, str]] = [
    ("320", "320 kbps", "Best quality - for archiving and audiophiles"),
    ("192", "192 kbps", "Balanced quality and file size (default)"),
    ("128", "128 kbps", "Smaller files - good for phones"),
]

VIDEO_QUALITIES: list[tuple[str, str, str]] = [
    ("best", "Best", "Automatically pick the highest available resolution"),
    ("2160", "4K", "2160p Ultra HD - largest files"),
    ("1440", "1440p", "QHD"),
    ("1080", "1080p", "Full HD"),
    ("720", "720p", "HD"),
    ("480", "480p", "SD"),
    ("360", "360p", "Low bandwidth"),
]

SPEED_LIMITS: dict[str, str | None] = {
    "Unlimited": None,
    "1 MB/s": "1M",
    "2 MB/s": "2M",
    "5 MB/s": "5M",
    "10 MB/s": "10M",
}

BROWSERS = ["chrome", "edge", "firefox", "brave", "opera", "vivaldi", "chromium"]


class DownloadCancelled(Exception):
    """Raised inside yt-dlp hooks to abort a running download."""


@dataclass
class Track:
    id: str
    title: str
    url: str
    duration: float | None = None
    channel: str = ""
    thumbnail: str = ""
    index: int = 0


@dataclass
class PlaylistInfo:
    url: str
    title: str
    channel: str
    thumbnail: str
    tracks: list[Track]
    is_playlist: bool = False

    @property
    def total_duration(self) -> float:
        return sum(t.duration or 0 for t in self.tracks)


@dataclass
class DownloadOptions:
    mode: str = "audio"  # "audio" | "video"
    quality: str = "192"  # audio: 320/192/128 - video: best/2160/.../360
    workers: int = MAX_WORKERS
    outdir: str = DOWNLOAD_DIR
    use_archive: bool = True
    cookies_file: str | None = None
    browser: str | None = None
    embed_metadata: bool = False
    embed_thumbnail: bool = False
    speed_limit: str | None = None
    number_prefix: bool = True

    @property
    def label(self) -> str:
        if self.mode == "audio":
            return f"MP3 @ {self.quality} kbps"
        if self.quality == "best":
            return "MP4 @ best quality"
        return f"MP4 @ {self.quality}p"


@dataclass
class TrackResult:
    track: Track
    status: str  # done | failed | skipped | cancelled
    error: str | None = None
    filepath: str | None = None


# ─────────────────────────────────────────────
#  Small helpers
# ─────────────────────────────────────────────
@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    """Return the bundled FFmpeg executable supplied by imageio-ffmpeg."""
    return imageio_ffmpeg.get_ffmpeg_exe()


@lru_cache(maxsize=1)
def available_js_runtimes() -> dict[str, dict[str, str]]:
    """Detect JavaScript runtimes yt-dlp can use for newer YouTube signatures."""
    runtimes: dict[str, dict[str, str]] = {}
    for name in ("deno", "node", "bun", "quickjs"):
        path = shutil.which(name)
        if path:
            runtimes[name] = {"path": path}
    return runtimes


def yt_dlp_version() -> str:
    try:
        return yt_dlp.version.__version__
    except Exception:
        return "unknown"


def default_cookies_file() -> str | None:
    """Use cookies.txt from the working directory when it is usable."""
    path = Path("cookies.txt")
    return str(path.resolve()) if is_valid_cookie_file(path) else None


def parse_speed(value: str | None) -> int | None:
    if not value:
        return None
    value = str(value).strip()
    multipliers = {"K": 1024, "M": 1024**2, "G": 1024**3}
    try:
        if value[-1].upper() in multipliers:
            return int(float(value[:-1]) * multipliers[value[-1].upper()])
        return int(float(value))
    except (ValueError, IndexError):
        return None


def is_probably_url(text: str) -> bool:
    text = (text or "").strip()
    if not text:
        return False
    parsed = urllib.parse.urlparse(text)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def extract_playlist_url(url: str) -> str:
    """Strip everything except the list= param and return a clean playlist URL."""
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query)
    if "list" in params and "youtu" in (parsed.netloc or ""):
        return f"https://www.youtube.com/playlist?list={params['list'][0]}"
    return url


def archive_path(outdir: str | Path) -> Path:
    return Path(outdir).expanduser() / ARCHIVE_NAME


def read_archive_ids(outdir: str | Path) -> set[str]:
    path = archive_path(outdir)
    ids: set[str] = set()
    if not path.is_file():
        return ids
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ids
    for line in text.splitlines():
        parts = line.split()
        if parts:
            ids.add(parts[-1])
    return ids


def remove_from_archive(outdir: str | Path, video_id: str) -> None:
    path = archive_path(outdir)
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        kept = [ln for ln in lines if ln.split() and ln.split()[-1] != video_id]
        extra = [ln for ln in lines if not ln.split()]
        path.write_text("\n".join(kept + extra) + ("\n" if kept or extra else ""), encoding="utf-8")
    except OSError:
        pass


def read_manifest(outdir: str | Path) -> dict[str, dict[str, Any]]:
    path = Path(outdir).expanduser() / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_manifest(outdir: str | Path, data: dict[str, dict[str, Any]]) -> None:
    path = Path(outdir).expanduser() / MANIFEST_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def remove_manifest_entry(outdir: str | Path, filename: str) -> list[str]:
    """Drop manifest rows for a file and return the removed video IDs."""
    data = read_manifest(outdir)
    removed: list[str] = []
    for key, meta in list(data.items()):
        if Path(str(meta.get("file") or "")).name == Path(filename).name:
            data.pop(key)
            removed.append(key)
    if removed:
        _write_manifest(outdir, data)
    return removed


def _record_manifest(outdir: str | Path, track: Track, result: TrackResult, opt: DownloadOptions) -> None:
    if result.status != "done":
        return
    data = read_manifest(outdir)
    data[track.id] = {
        "title": track.title,
        "channel": track.channel,
        "duration": track.duration,
        "file": result.filepath or "",
        "mode": opt.mode,
        "quality": opt.quality,
        "downloaded_at": time.time(),
    }
    _write_manifest(outdir, data)


def is_valid_cookie_file(path: str | Path) -> bool:
    """A cookies.txt must be non-empty and roughly Netscape-formatted."""
    candidate = Path(path).expanduser()
    try:
        if not candidate.is_file() or candidate.stat().st_size < 10:
            return False
        head = candidate.read_text(encoding="utf-8", errors="ignore")[:8192]
    except OSError:
        return False
    return "\t" in head or head.lstrip().startswith("# Netscape")


def cookie_options(cookies_file: str | None = None, browser: str | None = None) -> dict[str, Any]:
    if cookies_file:
        path = Path(cookies_file).expanduser()
        if is_valid_cookie_file(path):
            return {"cookiefile": str(path)}
    if browser:
        return {"cookiesfrombrowser": (browser, None, None, None)}
    return {}


def friendly_error(exc: Exception | str) -> str:
    """Turn yt-dlp's raw errors into something a human can act on."""
    text = str(exc) if not isinstance(exc, str) else exc
    text = re.sub(r"\x1b\[[0-9;]*m", "", text).strip()
    low = text.lower()

    if "private video" in low:
        return "This video is private. Add cookies from an account that can view it (Settings → Cookies)."
    if "sign in" in low or "bot" in low or "confirm you're not a bot" in low:
        return "YouTube asked for a sign-in check. Set up cookies in Settings, then try again."
    if "age" in low and ("restrict" in low or "confirm" in low):
        return "This video is age-restricted. Cookies from a signed-in account are required."
    if "members-only" in low or "join this channel" in low:
        return "This video is members-only. Use cookies from an account with access."
    if "http error 403" in low:
        return "YouTube returned 403 (forbidden). Wait a moment or refresh cookies, then retry."
    if "http error 429" in low or "too many requests" in low:
        return "YouTube is rate-limiting requests. Lower the worker count and retry later."
    if "netscape" in low and "cookie" in low:
        return "That cookies file is empty or not in Netscape format. Re-export it, then try again."
    if "video unavailable" in low or "not available" in low or "removed" in low:
        return "This video is unavailable - it may be deleted, region-locked, or still processing."
    if "playlist does not exist" in low or ("playlist" in low and "does not exist" in low):
        return "That playlist does not exist or is private. Double-check the link."
    if "unable to extract" in low or "unsupported url" in low:
        return "Could not read this link. Update yt-dlp, or check that the URL is a public YouTube link."
    if any(word in low for word in ("getaddrinfo", "timed out", "timeout", "connection", "network", "ssl")):
        return "Network problem while contacting YouTube. Check your connection and try again."
    if "no space" in low or "disk full" in low:
        return "The disk is full. Free up space or choose another output folder."
    if "permission" in low or "access is denied" in low:
        return "Permission denied while writing files. Choose a different output folder."
    return text[:400] or "Something went wrong."


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


# ─────────────────────────────────────────────
#  Playlist fetching
# ─────────────────────────────────────────────
def _wide_thumbnail(url: str) -> str:
    """Prefer a 16:9 thumbnail; YouTube's hq/sd defaults are 4:3 with black bars."""
    return re.sub(r"/(?:hq|sd)default\.(jpg|webp|png)", r"/mqdefault.\1", str(url))


def _track_from_entry(entry: dict[str, Any], index: int, fallback_channel: str) -> Track | None:
    vid = entry.get("id")
    if not vid or not isinstance(vid, str):
        return None
    title = entry.get("title") or entry.get("fulltitle") or vid
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        # Always resolve YouTube links through the watch URL. A full (non-flat)
        # info dict exposes entry["url"] as a temporary googlevideo media URL.
        url = f"https://www.youtube.com/watch?v={vid}"
    else:
        url = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
        if isinstance(url, str) and not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
    duration = entry.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    channel = entry.get("channel") or entry.get("uploader") or fallback_channel or ""
    unavailable_titles = {
        "deleted video",
        "[deleted video]",
        "private video",
        "[private video]",
        "unavailable video",
        "[unavailable video]",
    }
    is_missing = str(title).strip().lower() in unavailable_titles or str(title).strip() == vid
    if is_missing:
        # YouTube serves a grey placeholder image for these; show our own tile instead.
        thumbnail = ""
    elif re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        # 16:9 thumbnail: crisp in the UI and free of built-in black bars.
        thumbnail = f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
    else:
        thumbnail = entry.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
    return Track(
        id=vid,
        title=str(title),
        url=str(url),
        duration=duration,
        channel=str(channel),
        thumbnail=str(thumbnail),
        index=index,
    )


def fetch_playlist(
    url: str,
    *,
    cookies_file: str | None = None,
    browser: str | None = None,
    single_only: bool = False,
) -> PlaylistInfo:
    """Read a playlist (or a single video) without downloading anything."""
    cleaned = (url or "").strip().strip('"').strip("'")
    if not is_probably_url(cleaned):
        raise ValueError("Paste a valid YouTube playlist or video URL (it should start with http).")

    target = cleaned if single_only else extract_playlist_url(cleaned)

    opts: dict[str, Any] = {
        "extract_flat": "in_playlist",
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": True,
        "socket_timeout": 30,
        "noplaylist": bool(single_only),
        "color": "no_color",
    }
    opts.update(cookie_options(cookies_file, browser))
    runtimes = available_js_runtimes()
    if runtimes:
        opts["js_runtimes"] = runtimes

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
    except Exception as exc:  # noqa: BLE001 - surfaced as friendly text
        raise RuntimeError(friendly_error(exc)) from exc

    if not info:
        raise RuntimeError(
            "Could not read that link. It may be private, age-restricted, or unavailable. "
            "Try setting up cookies in Settings, or update yt-dlp."
        )

    is_playlist = info.get("_type") != "video" and bool(info.get("entries"))
    fallback_channel = info.get("channel") or info.get("uploader") or ""

    if is_playlist:
        entries = [e for e in (info.get("entries") or []) if e]
        tracks: list[Track] = []
        for position, entry in enumerate(entries, start=1):
            track = _track_from_entry(entry, entry.get("playlist_index") or position, fallback_channel)
            if track:
                tracks.append(track)
        if not tracks:
            raise RuntimeError("That playlist has no downloadable tracks (they may all be private or deleted).")
    else:
        track = _track_from_entry(info, 0, fallback_channel)
        if not track:
            raise RuntimeError("Could not read this video. The link may be broken.")
        tracks = [track]

    return PlaylistInfo(
        url=cleaned,
        title=str(info.get("title") or ("Playlist" if is_playlist else tracks[0].title)),
        channel=str(fallback_channel),
        thumbnail=_wide_thumbnail(info.get("thumbnail") or (tracks[0].thumbnail if tracks else "")),
        tracks=tracks,
        is_playlist=is_playlist,
    )


# ─────────────────────────────────────────────
#  yt-dlp options
# ─────────────────────────────────────────────
def build_ydl_opts(
    opt: DownloadOptions,
    *,
    index: int | None = None,
    logger: Any = None,
    progress_hooks: list[Any] | None = None,
    postprocessor_hooks: list[Any] | None = None,
) -> dict[str, Any]:
    outdir = Path(opt.outdir).expanduser().resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    outtmpl = "%(title)s.%(ext)s"
    if opt.number_prefix and index:
        outtmpl = f"{index} - {outtmpl}"

    opts: dict[str, Any] = {
        "paths": {"home": str(outdir)},
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "ignoreerrors": False,
        "ffmpeg_location": ffmpeg_exe(),
        "concurrent_fragment_downloads": max(1, min(4, int(opt.workers))),
        "http_chunk_size": 10 * 1024 * 1024,
        "buffersize": 1024 * 16,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "overwrites": False,
        "color": "no_color",
        "windowsfilenames": os.name == "nt",
    }

    if opt.use_archive:
        opts["download_archive"] = str(outdir / ARCHIVE_NAME)
    if opt.speed_limit:
        rate = parse_speed(opt.speed_limit)
        if rate:
            opts["ratelimit"] = rate

    opts.update(cookie_options(opt.cookies_file, opt.browser))
    runtimes = available_js_runtimes()
    if runtimes:
        opts["js_runtimes"] = runtimes
        # Lets yt-dlp fetch the recommended challenge solver when YouTube requires it.
        opts["remote_components"] = ["ejs:github"]

    if opt.mode == "audio":
        opts["format"] = "bestaudio/best"
        opts["writethumbnail"] = bool(opt.embed_thumbnail)
        postprocessors: list[dict[str, Any]] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": opt.quality,
            }
        ]
        if opt.embed_metadata:
            postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True})
        if opt.embed_thumbnail:
            postprocessors.append({"key": "EmbedThumbnail"})
        opts["postprocessors"] = postprocessors
    else:
        if opt.quality == "best":
            fmt = "bestvideo+bestaudio/best"
        else:
            fmt = (
                f"bestvideo[height<={opt.quality}][ext=mp4]+bestaudio[ext=m4a]"
                f"/bestvideo[height<={opt.quality}]+bestaudio"
                f"/best[height<={opt.quality}]"
                f"/bestvideo+bestaudio/best"
            )
        opts["format"] = fmt
        opts["merge_output_format"] = "mp4"
        postprocessors = [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}]
        if opt.embed_metadata:
            postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True})
        opts["postprocessors"] = postprocessors

    if logger is not None:
        opts["logger"] = logger
    if progress_hooks:
        opts["progress_hooks"] = progress_hooks
    if postprocessor_hooks:
        opts["postprocessor_hooks"] = postprocessor_hooks

    return opts


# ─────────────────────────────────────────────
#  Per-track reporting
# ─────────────────────────────────────────────
class _TrackReporter:
    def __init__(self, track: Track, emit: Any, cancel: threading.Event):
        self.track = track
        self.emit = emit
        self.cancel = cancel
        self.pct = 0.0
        self.filepath: str | None = None

    def progress(self, data: dict[str, Any]) -> None:
        if self.cancel.is_set():
            raise DownloadCancelled()
        status = data.get("status")
        info = data.get("info_dict") or {}
        total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
        downloaded = data.get("downloaded_bytes") or 0

        pct = 0.0
        if total:
            pct = min(1.0, downloaded / total)
        elif data.get("fragment_count"):
            pct = min(1.0, (data.get("fragment_index") or 0) / data["fragment_count"])
        if status == "finished":
            pct = 1.0
        self.pct = max(self.pct, pct)

        filename = data.get("filename")
        if filename:
            self.filepath = filename

        self.emit(
            {
                "type": "progress",
                "track_id": self.track.id,
                "title": info.get("title") or self.track.title,
                "pct": self.pct,
                "speed": data.get("speed") or 0,
                "eta": data.get("eta"),
                "downloaded": downloaded,
                "total": total,
                "status": "downloading" if status == "downloading" else "processing",
            }
        )

    def postprocessor(self, data: dict[str, Any]) -> None:
        if self.cancel.is_set():
            raise DownloadCancelled()
        if data.get("status") != "started":
            return
        name = str(data.get("postprocessor") or "")
        phase = "Processing"
        if "ExtractAudio" in name:
            phase = "Converting to MP3"
        elif "VideoConvertor" in name:
            phase = "Converting to MP4"
        elif "Merger" in name:
            phase = "Merging audio + video"
        elif "Metadata" in name:
            phase = "Embedding metadata"
        elif "Thumbnail" in name:
            phase = "Embedding artwork"
        self.emit({"type": "phase", "track_id": self.track.id, "phase": phase})


class _YdlLogger:
    def __init__(self, emit: Any, title: str):
        self.emit = emit
        self.title = title

    def debug(self, msg: str) -> None:  # noqa: D102 - yt-dlp protocol
        pass

    def warning(self, msg: str) -> None:  # noqa: D102
        msg = _strip_ansi(msg)
        if msg:
            self.emit({"type": "log", "level": "warning", "message": msg, "title": self.title})

    def error(self, msg: str) -> None:  # noqa: D102
        msg = _strip_ansi(msg)
        if msg:
            self.emit({"type": "log", "level": "error", "message": msg, "title": self.title})


# ─────────────────────────────────────────────
#  Downloading
# ─────────────────────────────────────────────
def download_track(track: Track, opt: DownloadOptions, emit: Any, cancel: threading.Event) -> TrackResult:
    reporter = _TrackReporter(track, emit, cancel)
    logger = _YdlLogger(emit, track.title)
    opts = build_ydl_opts(
        opt,
        index=track.index,
        logger=logger,
        progress_hooks=[reporter.progress],
        postprocessor_hooks=[reporter.postprocessor],
    )

    try:
        if cancel.is_set():
            raise DownloadCancelled()
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(track.url, download=True)
        filepath = None
        if isinstance(info, dict):
            filepath = info.get("filepath")
            if not filepath:
                requested = info.get("requested_downloads") or [{}]
                filepath = requested[0].get("filepath") if requested else None
        result = TrackResult(track=track, status="done", filepath=str(filepath) if filepath else None)
    except DownloadCancelled:
        result = TrackResult(track=track, status="cancelled")
    except Exception as exc:  # noqa: BLE001 - every failure is reported per track
        message = friendly_error(exc)
        result = TrackResult(track=track, status="failed", error=message)

    emit(
        {
            "type": "track_done",
            "track_id": track.id,
            "title": track.title,
            "status": result.status,
            "error": result.error,
            "filepath": result.filepath,
            "cancelled": result.status == "cancelled",
        }
    )
    return result


class DownloadRunner:
    """Runs a batch of downloads on a background thread.

    All state changes are reported through ``self.queue`` so the Streamlit UI
    (and the CLI) can consume plain dictionaries without touching yt-dlp.
    """

    def __init__(self, tracks: list[Track], opt: DownloadOptions):
        self.tracks = list(tracks)
        self.opt = opt
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._cancel = threading.Event()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self._manifest_lock = threading.Lock()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.archive_ids = read_archive_ids(opt.outdir) if opt.use_archive else set()

    # -- lifecycle ---------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    def start(self) -> None:
        if self.running:
            raise RuntimeError("A download is already running.")
        self._thread = threading.Thread(target=self._run, name="playlist-studio-downloads", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def _emit(self, event: dict[str, Any]) -> None:
        event.setdefault("ts", time.time())
        self.queue.put(event)

    # -- worker ------------------------------------------------------------
    def _work(self, track: Track) -> TrackResult:
        if self._cancel.is_set():
            result = TrackResult(track=track, status="cancelled")
            self._emit({"type": "track_done", "track_id": track.id, "title": track.title,
                        "status": "cancelled", "error": None, "filepath": None, "cancelled": True})
            return result

        if track.id in self.archive_ids:
            self._emit({"type": "track_done", "track_id": track.id, "title": track.title,
                        "status": "skipped", "error": None, "filepath": None, "cancelled": False})
            return TrackResult(track=track, status="skipped")

        self._emit({"type": "track_start", "track_id": track.id, "title": track.title})
        result = download_track(track, self.opt, self._emit, self._cancel)
        if result.status == "done":
            with self._manifest_lock:
                _record_manifest(self.opt.outdir, track, result, self.opt)
        return result

    def _run(self) -> None:
        self.started_at = time.time()
        total = len(self.tracks)
        counts = {"done": 0, "failed": 0, "skipped": 0, "cancelled": 0}
        self._emit({"type": "job_start", "total": total, "label": self.opt.label, "mode": self.opt.mode,
                    "quality": self.opt.quality, "outdir": str(self.opt.outdir)})
        try:
            with ThreadPoolExecutor(max_workers=max(1, min(8, int(self.opt.workers)))) as pool:
                futures = {pool.submit(self._work, track): track for track in self.tracks}
                for future in as_completed(futures):
                    track = futures[future]
                    try:
                        result = future.result()
                    except Exception as exc:  # defensive: never strand the job
                        result = TrackResult(track=track, status="failed", error=friendly_error(exc))
                        self._emit(
                            {
                                "type": "track_done",
                                "track_id": track.id,
                                "title": track.title,
                                "status": "failed",
                                "error": result.error,
                                "filepath": None,
                                "cancelled": False,
                            }
                        )
                    counts[result.status] = counts.get(result.status, 0) + 1
        finally:
            self.finished_at = time.time()
            self._emit(
                {
                    "type": "job_done",
                    "total": total,
                    "done": counts["done"],
                    "failed": counts["failed"],
                    "skipped": counts["skipped"],
                    "cancelled": counts["cancelled"],
                    "cancelled_by_user": self._cancel.is_set(),
                    "elapsed": (self.finished_at - self.started_at) if self.started_at else 0.0,
                    "outdir": str(self.opt.outdir),
                }
            )
            self._done.set()


# ─────────────────────────────────────────────
#  CLI orchestration
# ─────────────────────────────────────────────
def download_playlist(url: str, mode: str, quality: str, workers: int) -> None:
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    cookies = default_cookies_file()

    print("\nFetching playlist info...")
    info = fetch_playlist(url, cookies_file=cookies)
    print(f"[OK] Found {len(info.tracks)} item(s) in '{info.title}'")

    opt = DownloadOptions(
        mode=mode,
        quality=quality,
        workers=workers,
        outdir=DOWNLOAD_DIR,
        cookies_file=cookies,
    )
    print(f"\nDownloading {len(info.tracks)} item(s) | {opt.label} | {workers} workers\n")

    runner = DownloadRunner(info.tracks, opt)
    runner.start()

    total = len(info.tracks)
    handled = 0
    try:
        while True:
            event = runner.queue.get()
            kind = event.get("type")
            if kind == "track_done":
                handled += 1
                title = event.get("title", "unknown")
                if event.get("status") == "done":
                    print(f"  [OK]   [{handled}/{total}] {title}")
                elif event.get("status") == "skipped":
                    print(f"  [SKIP] [{handled}/{total}] {title} (already downloaded)")
                elif event.get("status") == "cancelled":
                    print(f"  [----] [{handled}/{total}] {title} (cancelled)")
                else:
                    print(f"  [FAIL] [{handled}/{total}] {title} - {event.get('error')}")
            elif kind == "log" and event.get("level") == "error":
                print(f"     ! {event.get('message')}")
            elif kind == "job_done":
                print("\n" + "=" * 55)
                print(
                    f"Done! {event.get('done', 0)} succeeded, "
                    f"{event.get('failed', 0)} failed, "
                    f"{event.get('skipped', 0)} skipped."
                )
                if event.get("cancelled"):
                    print(f"{event.get('cancelled')} item(s) cancelled.")
                print(f"Saved to ./{DOWNLOAD_DIR}/")
                break
    except KeyboardInterrupt:
        print("\nCancelling - finishing in-flight items...")
        runner.cancel()
        runner.wait(20)
        print("Cancelled.")
