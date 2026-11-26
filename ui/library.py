"""Filesystem-backed library browser for finished downloads."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

from core import read_archive_ids, read_manifest, remove_from_archive, remove_manifest_entry
from ui.components import empty_library, esc, fmt_bytes

AUDIO_EXT = {".mp3", ".m4a", ".opus", ".wav", ".flac"}
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov"}

PAGE_SIZE = 12

_ICON_AUDIO = (
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#A78BFA" '
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'
    "</svg>"
)
_ICON_VIDEO = (
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#38BDF8" '
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
    '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="m10 9 5 3-5 3z"/>'
    "</svg>"
)


def open_path(path: str | Path) -> str | None:
    """Open a file or folder with the OS default application."""
    target = str(path)
    try:
        if os.name == "nt":
            os.startfile(target)  # noqa: S606 - intentional local file open
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
        return None
    except OSError as exc:
        return f"Could not open: {exc}"


def reveal_path(path: str | Path) -> str | None:
    target = Path(path)
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(target)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target.parent)])
        return None
    except OSError as exc:
        return f"Could not reveal: {exc}"


def scan_library(outdir: str) -> list[dict]:
    folder = Path(outdir).expanduser()
    if not folder.is_dir():
        return []
    manifest = read_manifest(folder)
    by_name = {
        Path(str(meta.get("file") or "")).name: (video_id, meta)
        for video_id, meta in manifest.items()
        if meta.get("file")
    }

    items: list[dict] = []
    for path in folder.iterdir():
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in AUDIO_EXT | VIDEO_EXT:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        video_id, meta = by_name.get(path.name, (None, {}))
        is_audio = suffix in AUDIO_EXT
        items.append(
            {
                "path": path,
                "name": path.name,
                "title": meta.get("title") or path.stem,
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "when": datetime.fromtimestamp(stat.st_mtime).strftime("%b %d, %Y"),
                "ext": suffix.lstrip(".").upper(),
                "kind": "audio" if is_audio else "video",
                "quality": meta.get("quality"),
                "video_id": video_id,
            }
        )
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items


def delete_download(outdir: str, path: str | Path) -> str | None:
    target = Path(path)
    try:
        target.unlink(missing_ok=True)
    except OSError as exc:
        return f"Could not delete: {exc}"

    video_ids = remove_manifest_entry(outdir, target.name)
    for video_id in video_ids:
        remove_from_archive(outdir, video_id)
    return None


@st.dialog("Delete download")
def _delete_dialog(outdir: str, path: str) -> None:
    st.write(f"Delete **{esc(Path(path).name)}**?")
    st.caption(
        "The file is removed from disk and from the skip list, so it can be downloaded again."
    )
    confirm_col, cancel_col = st.columns(2)
    if confirm_col.button("Delete file", type="primary", width="stretch"):
        error = delete_download(outdir, path)
        if error:
            st.error(error)
        else:
            st.session_state.pop("lib_preview", None)
            st.toast("File deleted", icon=":material/delete:")
            st.rerun()
    if cancel_col.button("Cancel", width="stretch"):
        st.rerun()


def _file_card(item: dict, outdir: str, index: int) -> None:
    icon = _ICON_AUDIO if item["kind"] == "audio" else _ICON_VIDEO
    badge = ""
    if item["quality"]:
        badge = (
            f'<span style="background:rgba(139,92,246,.16);border:1px solid rgba(139,92,246,.32);'
            f'color:#C4B5FD;border-radius:999px;padding:1px 8px;font-size:.68rem;font-weight:700;">'
            f'{esc(item["quality"])}</span>'
        )
    key = f"lib_{index}"
    with st.container(border=True, height="stretch"):
        st.markdown(
            f'<div style="display:flex;gap:.7rem;align-items:flex-start;">'
            f'<div style="font-size:1.35rem;line-height:1.1;color:#A78BFA;">{icon}</div>'
            f'<div style="min-width:0;flex:1;">'
            f'<div style="font-weight:600;color:#EDF3FC;font-size:.86rem;overflow:hidden;'
            f'text-overflow:ellipsis;white-space:nowrap;" title="{esc(item["name"])}">'
            f'{esc(item["name"])}</div>'
            f'<div style="color:#93A4BC;font-size:.72rem;margin-top:3px;'
            f'white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">'
            f'{item["ext"]} · {fmt_bytes(item["size"])} · {item["when"]}</div>'
            f'<div style="margin-top:5px;">{badge}</div>'
            f"</div></div>",
            unsafe_allow_html=True,
        )
        st.space("stretch")
        b1, b2, b3 = st.columns(3, gap="xsmall")
        if b1.button("Play", key=f"{key}_play", icon=":material/play_arrow:", width="stretch"):
            st.session_state["lib_preview"] = str(item["path"])
            st.rerun()
        if b2.button("Folder", key=f"{key}_folder", icon=":material/folder_open:", width="stretch"):
            error = reveal_path(item["path"])
            if error:
                st.toast(error, icon=":material/error:")
        if b3.button("Delete", key=f"{key}_delete", icon=":material/delete:", width="stretch"):
            _delete_dialog(outdir, str(item["path"]))


def _render_preview() -> None:
    path = st.session_state.get("lib_preview")
    if not path:
        return
    target = Path(path)
    if not target.is_file():
        st.session_state.pop("lib_preview", None)
        return
    with st.container(border=True):
        head, close = st.columns([0.82, 0.18], vertical_alignment="center")
        head.markdown(f"**Now playing** · {esc(target.name)}", unsafe_allow_html=True)
        if close.button("Close player", key="lib_close_preview", width="stretch"):
            st.session_state.pop("lib_preview", None)
            st.rerun()
        if target.suffix.lower() in AUDIO_EXT:
            st.audio(str(target), alt=f"Preview of {target.name}")
        else:
            st.video(str(target), alt=f"Preview of {target.name}")


def render_library(outdir: str) -> None:
    items = scan_library(outdir)
    archive_count = len(read_archive_ids(outdir))

    header_col, action_col = st.columns([0.7, 0.3], vertical_alignment="center")
    with header_col:
        st.subheader("Your library", icon=":material/library_music:")
        st.caption(f"Files in `{outdir}`. Play, reveal, or clean them up.")
    with action_col:
        if st.button(
            "Open downloads folder",
            key="lib_open_folder",
            icon=":material/folder_open:",
            width="stretch",
            disabled=not Path(outdir).is_dir(),
        ):
            error = open_path(outdir)
            if error:
                st.toast(error, icon=":material/error:")

    if not items:
        empty_library()
        return

    total_size = sum(item["size"] for item in items)
    m1, m2, m3 = st.columns(3)
    m1.metric("Files", len(items), border=True)
    m2.metric("On disk", fmt_bytes(total_size), border=True)
    m3.metric("Skipped by archive", archive_count, border=True)

    control_col, filter_col = st.columns([0.62, 0.38], vertical_alignment="center")
    query = control_col.text_input(
        "Search library",
        key="lib_search",
        placeholder="Search by file or track name",
        label_visibility="collapsed",
        live=True,
        icon=":material/search:",
    )
    kind = filter_col.segmented_control(
        "Type",
        ["All", "Audio", "Video"],
        default="All",
        key="lib_kind",
        label_visibility="collapsed",
        width="stretch",
    )
    kind = kind or "All"

    filtered = items
    if query:
        needle = query.lower()
        filtered = [
            item
            for item in filtered
            if needle in item["name"].lower() or needle in str(item["title"]).lower()
        ]
    if kind == "Audio":
        filtered = [item for item in filtered if item["kind"] == "audio"]
    elif kind == "Video":
        filtered = [item for item in filtered if item["kind"] == "video"]

    if not filtered:
        st.caption("No files match that search.")
        return

    pages = max(1, (len(filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = st.session_state.get("lib_page", 1)
    page = min(max(1, page), pages)
    start = (page - 1) * PAGE_SIZE
    visible = filtered[start : start + PAGE_SIZE]

    _render_preview()

    st.caption(f"Showing {start + 1}–{start + len(visible)} of {len(filtered)} file(s)")
    for row_start in range(0, len(visible), 3):
        columns = st.columns(3, gap="medium")
        chunk = visible[row_start : row_start + 3]
        for offset, (column, item) in enumerate(zip(columns, chunk)):
            with column:
                _file_card(item, outdir, start + row_start + offset)

    if pages > 1:
        st.pagination(pages, key="lib_page")
