"""Playlist Studio - a polished Streamlit front-end for the yt-dlp downloader."""

from __future__ import annotations

import json
import platform
import queue
import subprocess
import sys
import time
from pathlib import Path

import streamlit as st

import core
from core import (
    AUDIO_QUALITIES,
    BROWSERS,
    SPEED_LIMITS,
    VIDEO_QUALITIES,
    DownloadOptions,
    DownloadRunner,
    PlaylistInfo,
)
from ui import library
from ui.components import esc, fmt_eta, fmt_speed, hero, intro_cards, track_row
from ui.theme import inject_theme

APP_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = APP_DIR / ".settings.json"


def _default_settings() -> dict:
    cookies_exists = core.is_valid_cookie_file(APP_DIR / "cookies.txt")
    return {
        "default_mode": "audio",
        "default_audio_quality": "192",
        "default_video_quality": "best",
        "workers": 4,
        "outdir": "downloads",
        "use_archive": True,
        "embed_metadata": False,
        "embed_thumbnail": False,
        "speed_limit": "Unlimited",
        "number_prefix": True,
        "cookies_mode": "cookies.txt" if cookies_exists else "None",
        "cookies_path": str(APP_DIR / "cookies.txt"),
        "cookie_browser": "chrome",
    }


def load_settings() -> dict:
    settings = _default_settings()
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            settings.update({key: raw[key] for key in settings if key in raw})
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def resolve_outdir(settings: dict) -> str:
    raw = str(settings.get("outdir") or "downloads").strip() or "downloads"
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = APP_DIR / path
    return str(path.resolve())


def resolve_cookies(settings: dict) -> tuple[str | None, str | None, str | None]:
    """Return (cookies_file, browser, warning)."""
    mode = settings.get("cookies_mode") or "None"
    if mode == "Browser":
        browser = settings.get("cookie_browser") or "chrome"
        return None, browser, None
    if mode in ("cookies.txt", "Custom file"):
        raw = settings.get("cookies_path") or str(APP_DIR / "cookies.txt")
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            path = APP_DIR / path
        if core.is_valid_cookie_file(path):
            return str(path), None, None
        if path.is_file():
            return None, None, f"Cookies file is empty or not Netscape format: {path}"
        return None, None, f"Cookie file not found: {path}"
    return None, None, None


def init_state() -> None:
    ss = st.session_state
    if "settings" not in ss:
        ss.settings = load_settings()
    if "playlist" not in ss:
        ss.playlist = None
    if "selected" not in ss:
        ss.selected = set()
    if "epoch" not in ss:
        ss.epoch = 0
    if "runner" not in ss:
        ss.runner = None
    if "jobs" not in ss:
        ss.jobs = {}
    if "summary" not in ss:
        ss.summary = None
    if "logs" not in ss:
        ss.logs = []
    if "track_page" not in ss:
        ss.track_page = 1
    if "track_search" not in ss:
        ss.track_search = ""
    if "fetch_error" not in ss:
        ss.fetch_error = None
    if "last_outdir" not in ss:
        ss.last_outdir = None


def _is_running() -> bool:
    runner = st.session_state.get("runner")
    return bool(runner and runner.running)


def _selected_snapshot(info: PlaylistInfo, epoch: int, fallback: set[str]) -> set[str]:
    """Read checkbox state for tracks rendered so far, falling back to the stored set."""
    selected: set[str] = set()
    state = st.session_state
    for track in info.tracks:
        key = f"sel_{epoch}_{track.id}"
        value = state.get(key)
        if value is None:
            if track.id in fallback:
                selected.add(track.id)
        elif value:
            selected.add(track.id)
    return selected


# ─────────────────────────────────────────────
#  Download job plumbing
# ─────────────────────────────────────────────
def _start_job(tracks: list, opt: DownloadOptions) -> None:
    ss = st.session_state
    ss.jobs = {
        track.id: {
            "title": track.title,
            "status": "queued",
            "pct": 0.0,
            "speed": 0,
            "eta": None,
            "phase": "",
            "error": None,
            "filepath": None,
        }
        for track in tracks
    }
    ss.summary = None
    ss.logs = [
        {
            "t": time.time(),
            "level": "info",
            "text": f"Starting {len(tracks)} track(s) · {opt.label} · {opt.workers} worker(s)",
        }
    ]
    ss.runner = DownloadRunner(tracks, opt)
    ss.last_outdir = resolve_outdir({"outdir": opt.outdir})
    ss["_finish_handled"] = False
    ss.runner.start()


def _apply_event(event: dict) -> None:
    ss = st.session_state
    kind = event.get("type")
    track_id = event.get("track_id")
    jobs = ss.jobs

    if kind in ("track_start", "progress", "phase", "track_done"):
        job = jobs.setdefault(
            track_id,
            {
                "title": event.get("title", "Unknown track"),
                "status": "queued",
                "pct": 0.0,
                "speed": 0,
                "eta": None,
                "phase": "",
                "error": None,
                "filepath": None,
            },
        )

    if kind == "track_start":
        job["status"] = "downloading"
        job["pct"] = 0.0
    elif kind == "progress":
        job["status"] = event.get("status") or "downloading"
        job["pct"] = min(1.0, float(event.get("pct") or 0.0))
        job["speed"] = event.get("speed") or 0
        job["eta"] = event.get("eta")
    elif kind == "phase":
        job["status"] = "processing"
        job["phase"] = event.get("phase") or "Processing"
    elif kind == "track_done":
        status = event.get("status") or "failed"
        job["status"] = status
        job["error"] = event.get("error")
        job["filepath"] = event.get("filepath")
        if status in ("done", "skipped"):
            job["pct"] = 1.0
        if status == "done":
            job["phase"] = ""
    elif kind == "log":
        message = (event.get("message") or "").strip()
        if message:
            ss.logs.append({"t": event.get("ts") or time.time(), "level": event.get("level", "info"), "text": message})
    elif kind == "job_done":
        ss.summary = event
        ss.logs.append(
            {
                "t": time.time(),
                "level": "info",
                "text": (
                    f"Finished · {event.get('done', 0)} done · {event.get('failed', 0)} failed · "
                    f"{event.get('skipped', 0)} skipped · {fmt_eta(event.get('elapsed'))}"
                ),
            }
        )

    if len(ss.logs) > 400:
        ss.logs = ss.logs[-400:]


def _drain_events() -> None:
    runner = st.session_state.get("runner")
    if not runner:
        return
    while True:
        try:
            event = runner.queue.get_nowait()
        except queue.Empty:
            break
        _apply_event(event)


def _status_text(job: dict) -> str:
    status = job.get("status")
    if status == "queued":
        return "Queued"
    if status == "downloading":
        bits = [f"{int(job.get('pct', 0) * 100)}%"]
        speed = fmt_speed(job.get("speed"))
        if speed:
            bits.append(speed)
        if job.get("eta") is not None:
            bits.append(f"ETA {fmt_eta(job.get('eta'))}")
        return " · ".join(bits)
    if status == "processing":
        return job.get("phase") or "Processing"
    if status == "done":
        return "Downloaded"
    if status == "skipped":
        return "Skipped · already downloaded"
    if status == "failed":
        error = str(job.get("error") or "Unknown error")
        return f"Failed · {error[:140]}"
    if status == "cancelled":
        return "Cancelled"
    return str(status or "").title()


_STATUS_ORDER = {
    "downloading": 0,
    "processing": 1,
    "queued": 2,
    "failed": 3,
    "cancelled": 4,
    "skipped": 5,
    "done": 6,
}


def _render_activity() -> None:
    ss = st.session_state
    _drain_events()

    runner: DownloadRunner | None = ss.get("runner")
    jobs: dict = ss.get("jobs") or {}
    summary: dict | None = ss.get("summary")
    if not jobs and not summary:
        return

    running = bool(runner and runner.running)
    total = len(jobs)
    done = sum(1 for job in jobs.values() if job["status"] == "done")
    failed = sum(1 for job in jobs.values() if job["status"] == "failed")
    skipped = sum(1 for job in jobs.values() if job["status"] == "skipped")
    cancelled = sum(1 for job in jobs.values() if job["status"] == "cancelled")

    score = 0.0
    for job in jobs.values():
        if job["status"] in ("done", "skipped", "failed"):
            score += 1.0
        elif job["status"] in ("downloading", "processing"):
            score += float(job.get("pct") or 0.0)
    overall = min(1.0, score / total) if total else 0.0

    st.subheader("Activity", icon=":material/download:")
    if running and runner:
        progress_col, action_col = st.columns([0.72, 0.28], vertical_alignment="center")
    else:
        progress_col, action_col = st.container(), None
    with progress_col:
        st.progress(overall, text=f"{int(overall * 100)}% · {done + skipped}/{total} finished")
        if running:
            speed = sum(
                job.get("speed") or 0
                for job in jobs.values()
                if job["status"] in ("downloading", "processing")
            )
            bits = [f"{done} done", f"{failed} failed", f"{skipped} skipped"]
            if speed:
                bits.insert(0, f"{fmt_speed(speed)} total")
            st.caption(" · ".join(bits))
        elif summary:
            st.caption(
                f"{done} downloaded · {skipped} skipped · {failed} failed · "
                f"{fmt_eta(summary.get('elapsed'))} elapsed"
            )
    if action_col is not None and runner:
        with action_col:
            if st.button("Cancel", key="cancel_dl", icon=":material/stop_circle:", width="stretch"):
                runner.cancel()
                st.toast("Cancelling after in-flight items…", icon=":material/stop_circle:")

    rows = sorted(
        jobs.items(),
        key=lambda item: (_STATUS_ORDER.get(item[1]["status"], 9), item[1].get("title", "").lower()),
    )
    visible = rows[:30]
    height = max(110, min(420, 58 * len(visible) + 30))
    with st.container(height=height, border=True, key="activity_list"):
        for track_id, job in visible:
            c1, c2 = st.columns([0.62, 0.38], vertical_alignment="center")
            with c1:
                st.markdown(
                    f'<div style="font-weight:600;color:#EDF3FC;font-size:.84rem;overflow:hidden;'
                    f'text-overflow:ellipsis;white-space:nowrap;" title="{esc(job.get("title"))}">'
                    f'{esc(job.get("title"))}</div>'
                    f'<div style="color:#93A4BC;font-size:.74rem;margin-top:2px;overflow:hidden;'
                    f'text-overflow:ellipsis;white-space:nowrap;">{esc(_status_text(job))}</div>',
                    unsafe_allow_html=True,
                )
            with c2:
                st.progress(min(1.0, float(job.get("pct") or 0.0)))
    if len(rows) > len(visible):
        st.caption(f"+{len(rows) - len(visible)} more in this batch")

    failures = [(job.get("title"), job.get("error")) for _, job in rows if job["status"] == "failed"]
    if failures:
        with st.expander(f"Failed downloads ({len(failures)})", icon=":material/error:"):
            for title, error in failures:
                st.markdown(f"**{esc(title)}**")
                st.caption(error or "Unknown error")

    if summary:
        outdir = ss.get("last_outdir") or resolve_outdir(ss.settings)
        if summary.get("cancelled_by_user"):
            st.warning(
                f"Cancelled — {done} finished, {cancelled} cancelled. Files already completed are safe.",
                icon=":material/stop_circle:",
            )
        elif failed:
            st.warning(
                f"Finished with {failed} issue(s). Check the list above, then retry the failed tracks.",
                icon=":material/warning:",
            )
        else:
            st.success(
                f"All set — {done} track(s) saved to `{outdir}`"
                + (f", {skipped} already existed." if skipped else "."),
                icon=":material/check_circle:",
            )

        b1, b2, b3 = st.columns(3)
        if b1.button("Open folder", key="open_folder_bottom", icon=":material/folder_open:", width="stretch"):
            error = library.open_path(outdir)
            if error:
                st.toast(error, icon=":material/error:")
        failed_tracks = [
            track for track in (runner.tracks if runner else []) if jobs.get(track.id, {}).get("status") == "failed"
        ]
        if b2.button(
            "Retry failed",
            key="retry_failed",
            icon=":material/refresh:",
            width="stretch",
            disabled=not failed_tracks or running,
        ):
            if runner and failed_tracks:
                _start_job(failed_tracks, runner.opt)
                st.rerun()
        if b3.button("Clear results", key="clear_results", icon=":material/cleaning_services:", width="stretch"):
            ss.jobs = {}
            ss.summary = None
            ss.logs = []
            ss.runner = None
            st.rerun()

    if ss.logs:
        with st.expander(f"Log · {len(ss.logs)} line(s)", icon=":material/terminal:"):
            with st.container(height=220, key="logs"):
                st.code(
                    "\n".join(
                        f"{time.strftime('%H:%M:%S', time.localtime(entry['t']))}  {entry['text']}"
                        for entry in ss.logs[-250:]
                    ),
                    language="text",
                )


@st.fragment(run_every="0.9s")
def _live_activity() -> None:
    _render_activity()
    runner = st.session_state.get("runner")
    if runner is not None and runner.finished and not st.session_state.get("_finish_handled"):
        st.session_state["_finish_handled"] = True
        st.rerun()


# ─────────────────────────────────────────────
#  Download tab
# ─────────────────────────────────────────────
def _reset_track_page() -> None:
    st.session_state["track_page"] = 1


def _on_fetch(url: str, single_only: bool) -> None:
    ss = st.session_state
    cookies_file, browser, cookie_warning = resolve_cookies(ss.settings)
    with st.spinner("Reading playlist…"):
        try:
            info = core.fetch_playlist(
                url,
                cookies_file=cookies_file,
                browser=browser,
                single_only=single_only,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced as a friendly message
            ss.fetch_error = core.friendly_error(exc)
            return

    if cookie_warning:
        st.toast(cookie_warning, icon=":material/warning:")

    ss.fetch_error = None
    ss.playlist = info
    ss.selected = {track.id for track in info.tracks}
    ss.epoch += 1
    ss.jobs = {}
    ss.summary = None
    ss.logs = []
    ss.runner = None
    ss.track_page = 1
    ss.track_search = ""


def render_download_tab() -> None:
    ss = st.session_state
    settings = ss.settings
    busy = _is_running()

    url_col, button_col = st.columns([5, 1.3], vertical_alignment="bottom")
    url = url_col.text_input(
        "YouTube playlist or video URL",
        key="url_input",
        placeholder="https://www.youtube.com/playlist?list=…",
        icon=":material/link:",
        disabled=busy,
    )
    fetch_clicked = button_col.button(
        "Fetch tracks",
        key="fetch_btn",
        icon=":material/search:",
        width="stretch",
        disabled=busy,
        help="Cancel the current download first" if busy else "Read the playlist without downloading",
    )

    has_playlist_in_url = "list=" in (url or "") and ("watch?v=" in (url or "") or "youtu.be/" in (url or ""))
    if has_playlist_in_url:
        single_only = st.checkbox(
            "Download only this video (ignore the playlist)",
            key="single_only",
            disabled=busy,
        )
    else:
        single_only = False

    cookies_file, cookies_browser, cookie_warning = resolve_cookies(settings)
    cookie_note = "no cookies"
    if cookies_file:
        cookie_note = f"cookies: {Path(cookies_file).name}"
    elif cookies_browser:
        cookie_note = f"cookies: {cookies_browser} browser"
    st.caption(f":material/cookie: {cookie_note} · configure in Settings")
    if cookie_warning:
        st.caption(f":orange[{cookie_warning}]")

    if fetch_clicked:
        if not (url or "").strip():
            ss.fetch_error = "Paste a YouTube playlist or video link first."
        elif busy:
            ss.fetch_error = "A download is running. Cancel it before fetching a new playlist."
        else:
            _on_fetch(url, single_only)

    if ss.get("fetch_error"):
        st.error(ss.fetch_error, icon=":material/error:")

    info: PlaylistInfo | None = ss.get("playlist")
    if not info:
        intro_cards()
        return

    selection = _selected_snapshot(info, ss.epoch, ss.selected)
    hero(info, len(selection))

    left, right = st.columns([1.62, 1], gap="large")

    with left:
        st.markdown("#### Tracks")
        query = ""
        if info.is_playlist:
            search_col, all_col, none_col = st.columns([0.56, 0.22, 0.22], vertical_alignment="center")
            search_col.text_input(
                "Search tracks",
                key="track_search",
                placeholder="Filter by title or channel",
                label_visibility="collapsed",
                icon=":material/search:",
                live=True,
                on_change=_reset_track_page,
            )
            if all_col.button("Select all", key="select_all", width="stretch", disabled=busy):
                ss.selected = {track.id for track in info.tracks}
                ss.epoch += 1
                st.rerun()
            if none_col.button("Clear", key="clear_selection", width="stretch", disabled=busy):
                ss.selected = set()
                ss.epoch += 1
                st.rerun()

            query = (ss.get("track_search") or "").strip().lower()
        filtered = [
            track
            for track in info.tracks
            if not query or query in track.title.lower() or query in track.channel.lower()
        ]

        if not filtered:
            st.caption("No tracks match that search.")
        else:
            page_size = 20
            pages = max(1, (len(filtered) + page_size - 1) // page_size)
            page = min(max(1, int(ss.get("track_page") or 1)), pages)
            start = (page - 1) * page_size
            page_tracks = filtered[start : start + page_size]
            archived_ids = core.read_archive_ids(
                resolve_outdir({"outdir": ss.get("opt_outdir") or settings.get("outdir")})
            )
            list_height = min(470, max(150, 76 * len(page_tracks) + 30))

            with st.container(height=list_height, border=True, key="track_list"):
                for track in page_tracks:
                    checked = track_row(
                        track,
                        selected=track.id in selection,
                        disabled=busy,
                        archived=track.id in archived_ids,
                        epoch=ss.epoch,
                    )
                    if checked:
                        selection.add(track.id)
                    else:
                        selection.discard(track.id)
            ss.selected = set(selection)

            st.caption(f"Showing {start + 1}–{start + len(page_tracks)} of {len(filtered)} track(s)")
            if pages > 1:
                st.pagination(pages, key="track_page")

    with right:
        with st.container(border=True, key="panel_config"):
            st.markdown("#### Download settings")

            mode = st.segmented_control(
                "Format",
                ["audio", "video"],
                default=settings.get("default_mode") or "audio",
                format_func=lambda value: "Audio · MP3" if value == "audio" else "Video · MP4",
                key="opt_mode",
                required=True,
                width="stretch",
            )
            mode = mode or settings.get("default_mode") or "audio"

            if mode == "audio":
                options = [item[0] for item in AUDIO_QUALITIES]
                labels = {item[0]: item[1] for item in AUDIO_QUALITIES}
                descriptions = {item[0]: item[2] for item in AUDIO_QUALITIES}
                fallback_quality = settings.get("default_audio_quality") or "192"
                quality = st.pills(
                    "Quality",
                    options,
                    default=fallback_quality if fallback_quality in options else "192",
                    format_func=lambda value: labels.get(value, value),
                    key="opt_quality_audio",
                    required=True,
                    width="stretch",
                )
                quality = quality or "192"
            else:
                options = [item[0] for item in VIDEO_QUALITIES]
                labels = {item[0]: item[1] for item in VIDEO_QUALITIES}
                descriptions = {item[0]: item[2] for item in VIDEO_QUALITIES}
                fallback_quality = settings.get("default_video_quality") or "best"
                quality = st.pills(
                    "Quality",
                    options,
                    default=fallback_quality if fallback_quality in options else "best",
                    format_func=lambda value: labels.get(value, value),
                    key="opt_quality_video",
                    required=True,
                    width="stretch",
                )
                quality = quality or "best"
            st.caption(descriptions.get(quality, ""))

            with st.expander("Advanced", icon=":material/tune:"):
                workers = st.slider(
                    "Parallel downloads",
                    1,
                    8,
                    int(settings.get("workers") or 4),
                    help="More workers finish playlists faster but can trigger YouTube rate limits.",
                )
                outdir_input = st.text_input(
                    "Save to",
                    value=str(settings.get("outdir") or "downloads"),
                    key="opt_outdir",
                    help="Relative paths are resolved next to app.py.",
                )
                use_archive = st.toggle(
                    "Skip tracks already downloaded",
                    value=bool(settings.get("use_archive", True)),
                    key="opt_archive",
                )
                number_prefix = st.toggle(
                    "Prefix filenames with track number",
                    value=bool(settings.get("number_prefix", True)),
                    key="opt_number",
                )
                embed_metadata = st.toggle(
                    "Embed title/artist metadata",
                    value=bool(settings.get("embed_metadata", False)),
                    key="opt_meta",
                )
                embed_thumbnail = st.toggle(
                    "Embed cover art in MP3",
                    value=bool(settings.get("embed_thumbnail", False)),
                    key="opt_thumb",
                    disabled=mode == "video",
                    help="Thumbnail embedding is available for audio downloads."
                    if mode == "video"
                    else "Downloads and embeds the video thumbnail as album art.",
                )
                speed_options = list(SPEED_LIMITS)
                speed_default = settings.get("speed_limit") or "Unlimited"
                speed_choice = st.selectbox(
                    "Speed limit",
                    speed_options,
                    index=speed_options.index(speed_default) if speed_default in speed_options else 0,
                    key="opt_speed",
                )
                if cookie_warning:
                    st.caption(f":orange[{cookie_warning}]")

            selected_tracks = [track for track in info.tracks if track.id in selection]
            selected_duration = sum(track.duration or 0 for track in selected_tracks)
            label = f"MP3 @ {quality} kbps" if mode == "audio" else (
                "MP4 @ best quality" if quality == "best" else f"MP4 @ {quality}p"
            )
            summary_bits = [
                f"**{len(selected_tracks)}** track{'s' if len(selected_tracks) != 1 else ''}",
                f"**{label}**",
            ]
            if selected_duration:
                summary_bits.append(fmt_eta(selected_duration))
            st.markdown(" · ".join(summary_bits))
            if not selected_tracks:
                st.caption("Select at least one track to continue.")

            download_clicked = st.button(
                f"Download {len(selected_tracks)} track{'s' if len(selected_tracks) != 1 else ''}",
                key="download_cta",
                type="primary",
                icon=":material/download:",
                width="stretch",
                disabled=busy or not selected_tracks,
                help="Cancel the running download first" if busy else None,
            )
            if download_clicked and selected_tracks:
                opt = DownloadOptions(
                    mode=mode,
                    quality=quality,
                    workers=workers,
                    outdir=resolve_outdir({"outdir": outdir_input}),
                    use_archive=use_archive,
                    cookies_file=cookies_file,
                    browser=cookies_browser,
                    embed_metadata=embed_metadata,
                    embed_thumbnail=embed_thumbnail and mode == "audio",
                    speed_limit=SPEED_LIMITS[speed_choice],
                    number_prefix=number_prefix,
                )
                _start_job(selected_tracks, opt)
                st.rerun()

    _live_activity()


# ─────────────────────────────────────────────
#  Settings tab
# ─────────────────────────────────────────────
@st.dialog("Clear skip list")
def _clear_archive_dialog(outdir: str) -> None:
    st.write("Forget which tracks were already downloaded?")
    st.caption("Your files stay on disk. Future runs may download tracks again.")
    confirm_col, cancel_col = st.columns(2)
    if confirm_col.button("Clear skip list", type="primary", width="stretch"):
        try:
            core.archive_path(outdir).unlink(missing_ok=True)
        except OSError as exc:
            st.error(f"Could not clear the skip list: {exc}")
        else:
            st.toast("Skip list cleared", icon=":material/check_circle:")
            st.rerun()
    if cancel_col.button("Cancel", width="stretch"):
        st.rerun()


def render_settings_tab() -> None:
    ss = st.session_state
    settings = ss.settings

    st.subheader("Preferences", icon=":material/tune:")
    st.caption("Defaults for new downloads. Saved to `.settings.json` on this machine.")

    with st.container(border=True, key="panel_settings"):
        mode = st.segmented_control(
            "Default format",
            ["audio", "video"],
            default=settings.get("default_mode") or "audio",
            format_func=lambda value: "Audio · MP3" if value == "audio" else "Video · MP4",
            key="set_mode",
            required=True,
        )
        mode = mode or "audio"

        audio_col, video_col = st.columns(2)
        audio_q = audio_col.pills(
            "Default audio quality",
            [item[0] for item in AUDIO_QUALITIES],
            default=settings.get("default_audio_quality") or "192",
            format_func=lambda value: f"{value} kbps",
            key="set_audio_q",
            required=True,
        )
        video_q = video_col.pills(
            "Default video quality",
            [item[0] for item in VIDEO_QUALITIES],
            default=settings.get("default_video_quality") or "best",
            format_func=lambda value: {item[0]: item[1] for item in VIDEO_QUALITIES}.get(value, value),
            key="set_video_q",
            required=True,
        )

        workers = st.slider(
            "Default parallel downloads",
            1,
            8,
            int(settings.get("workers") or 4),
            key="set_workers",
        )
        outdir = st.text_input(
            "Default download folder",
            value=str(settings.get("outdir") or "downloads"),
            key="set_outdir",
            help="Relative paths are resolved next to app.py.",
        )
        speed_options = list(SPEED_LIMITS)
        speed_default = str(settings.get("speed_limit") or "Unlimited")
        speed_choice = st.selectbox(
            "Default speed limit",
            speed_options,
            index=speed_options.index(speed_default) if speed_default in speed_options else 0,
            key="set_speed",
        )

        t1, t2 = st.columns(2)
        use_archive = t1.toggle(
            "Skip already downloaded tracks",
            value=bool(settings.get("use_archive", True)),
            key="set_archive",
        )
        number_prefix = t2.toggle(
            "Prefix filenames with track number",
            value=bool(settings.get("number_prefix", True)),
            key="set_prefix",
        )
        t3, t4 = st.columns(2)
        embed_metadata = t3.toggle(
            "Embed title/artist metadata",
            value=bool(settings.get("embed_metadata", False)),
            key="set_meta",
        )
        embed_thumbnail = t4.toggle(
            "Embed cover art in MP3",
            value=bool(settings.get("embed_thumbnail", False)),
            key="set_thumb",
            disabled=mode == "video",
        )

        st.markdown("##### Cookies")
        st.caption("Required for private, age-restricted, and members-only videos.")
        cookie_modes = ["None", "cookies.txt", "Custom file", "Browser"]
        current_mode = settings.get("cookies_mode") or "None"
        cookie_mode = st.selectbox(
            "Cookie source",
            cookie_modes,
            index=cookie_modes.index(current_mode) if current_mode in cookie_modes else 0,
            key="set_cookie_mode",
        )
        cookie_path = str(settings.get("cookies_path") or (APP_DIR / "cookies.txt"))
        browser = str(settings.get("cookie_browser") or "chrome")
        if cookie_mode in ("cookies.txt", "Custom file"):
            cookie_path = st.text_input(
                "Cookie file path",
                value=cookie_path,
                key="set_cookie_path",
                help="A Netscape-format cookies.txt exported from your browser.",
            )
            if not core.is_valid_cookie_file(cookie_path):
                st.caption(
                    f":orange[Not a valid Netscape cookies file yet: {cookie_path}]"
                )
        elif cookie_mode == "Browser":
            browser = st.selectbox(
                "Read cookies from browser",
                BROWSERS,
                index=BROWSERS.index(browser) if browser in BROWSERS else 0,
                key="set_browser",
            )

        st.space("small")
        if st.button("Save defaults", key="save_settings", type="primary", icon=":material/save:"):
            new_settings = {
                "default_mode": mode,
                "default_audio_quality": audio_q or "192",
                "default_video_quality": video_q or "best",
                "workers": workers,
                "outdir": outdir or "downloads",
                "use_archive": use_archive,
                "embed_metadata": embed_metadata,
                "embed_thumbnail": embed_thumbnail,
                "speed_limit": speed_choice,
                "number_prefix": number_prefix,
                "cookies_mode": cookie_mode,
                "cookies_path": cookie_path,
                "cookie_browser": browser,
            }
            ss.settings = new_settings
            save_settings(new_settings)
            st.toast("Defaults saved", icon=":material/check_circle:")

    st.space("medium")
    st.subheader("Environment", icon=":material/dns:")
    with st.container(border=True, key="panel_env"):
        outdir_value = resolve_outdir(settings)
        archive_count = len(core.read_archive_ids(outdir_value))
        st.code(
            "\n".join(
                [
                    f"yt-dlp      {core.yt_dlp_version()}",
                    f"FFmpeg      {core.ffmpeg_exe()}",
                    f"JS runtime  {', '.join(core.available_js_runtimes()) or 'none (install deno or node)'}",
                    f"Python      {platform.python_version()}",
                    f"Streamlit   {st.__version__}",
                    f"Downloads   {outdir_value}",
                    f"Skip list   {archive_count} entr{'y' if archive_count == 1 else 'ies'}",
                ]
            ),
            language="text",
        )
        b1, b2, b3 = st.columns(3)
        if b1.button("Open folder", key="env_open_folder", icon=":material/folder_open:", width="stretch"):
            Path(outdir_value).mkdir(parents=True, exist_ok=True)
            error = library.open_path(outdir_value)
            if error:
                st.toast(error, icon=":material/error:")
        if b2.button("Update yt-dlp", key="update_ytdlp", icon=":material/update:", width="stretch"):
            with st.spinner("Updating yt-dlp…"):
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"],
                        capture_output=True,
                        text=True,
                        timeout=300,
                    )
                    ss["update_output"] = (proc.stdout or "") + (proc.stderr or "")
                except (OSError, subprocess.SubprocessError) as exc:
                    ss["update_output"] = f"Update failed: {exc}"
        if b3.button("Clear skip list", key="clear_archive", icon=":material/delete_sweep:", width="stretch"):
            _clear_archive_dialog(ss.get("last_outdir") or outdir_value)
        if ss.get("update_output"):
            with st.expander("Update output", icon=":material/terminal:"):
                st.code(ss["update_output"][-4000:], language="text")
            st.caption("Restart Playlist Studio to load the new yt-dlp version.")

    st.space("medium")
    st.subheader("Help", icon=":material/help:")
    with st.expander("Private, age-restricted, or members-only videos", icon=":material/lock:"):
        st.markdown(
            "Export a `cookies.txt` from a signed-in browser (for example with a "
            "\"Get cookies.txt\" extension), place it next to `app.py`, then choose "
            "**cookies.txt** under Preferences. Cookies are gitignored and never embedded in output files."
        )
    with st.expander("Downloads fail with 403 or 429 errors", icon=":material/shield:"):
        st.markdown(
            "YouTube is rate-limiting or rejecting the request. Lower **Parallel downloads** to 1–2, "
            "refresh your cookies, or update yt-dlp from the Environment card, then try again."
        )
    with st.expander("Where do files go?", icon=":material/folder:"):
        st.markdown(
            f"The current output folder is `{outdir_value}`. Each download can override it under "
            "**Advanced → Save to** without changing the default. The Library tab reads the last used folder."
        )
    with st.expander("How does the skip list work?", icon=":material/checklist:"):
        st.markdown(
            "After a successful download the track ID is recorded in `.archive.txt`. Future runs skip it, "
            "even if the file was moved. Deleting a file from the Library also removes its skip-list entry."
        )

    st.caption("Playlist Studio · yt-dlp + FFmpeg + Streamlit · files stay on your machine")


# ─────────────────────────────────────────────
#  Page
# ─────────────────────────────────────────────
st.set_page_config(
    page_title="Playlist Studio",
    page_icon=":material/graphic_eq:",
    layout="wide",
)
inject_theme()
init_state()

st.title("Playlist Studio", icon=":material/graphic_eq:")
st.caption("Download YouTube playlists and videos as MP3 or MP4 — fast, parallel, and tidy.")
with st.container(horizontal=True, gap="small"):
    st.badge("Audio + video", icon=":material/auto_awesome:", color="violet")
    st.badge("Up to 4K", icon=":material/high_quality:", color="blue")
    st.badge("Parallel workers", icon=":material/bolt:", color="green")
    st.badge("Auto FFmpeg", icon=":material/settings_suggest:", color="gray")

download_tab, library_tab, settings_tab = st.tabs(
    [":material/download: Download", ":material/library_music: Library", ":material/settings: Settings"]
)
with download_tab:
    render_download_tab()
with library_tab:
    library_outdir = st.session_state.get("last_outdir") or resolve_outdir(st.session_state.settings)
    library.render_library(library_outdir)
with settings_tab:
    render_settings_tab()
