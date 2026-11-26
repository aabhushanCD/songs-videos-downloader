"""Reusable presentational helpers for Playlist Studio."""

from __future__ import annotations

import html

import streamlit as st

from core import PlaylistInfo, Track


def esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""))


def fmt_duration(seconds: float | int | None) -> str:
    if not seconds or seconds <= 0:
        return "—"
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def fmt_bytes(num: float | int | None, suffix: str = "") -> str:
    if not num or num <= 0:
        return "—"
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}{suffix}"
            return f"{value:.1f} {unit}{suffix}"
        value /= 1024
    return f"{value:.1f} TB{suffix}"


def fmt_speed(bytes_per_second: float | int | None) -> str:
    if not bytes_per_second:
        return ""
    return fmt_bytes(bytes_per_second, "/s")


def fmt_eta(seconds: float | int | None) -> str:
    if seconds is None:
        return ""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def hero(info: PlaylistInfo, selected_count: int) -> None:
    kind = "Playlist" if info.is_playlist else "Single video"
    pieces = [info.channel, f"{len(info.tracks)} track{'s' if len(info.tracks) != 1 else ''}"]
    if info.total_duration:
        pieces.append(fmt_duration(info.total_duration))
    meta = " · ".join(p for p in pieces if p)
    thumb = (
        f'<div style="width:132px;height:132px;border-radius:16px;flex:0 0 auto;'
        f"background-image:url('{esc(info.thumbnail)}'),linear-gradient(135deg,#2E2459 0%,#123B4A 100%);"
        'background-size:cover;background-position:center;'
        'box-shadow:0 12px 34px rgba(0,0,0,.45);"></div>'
        if info.thumbnail
        else '<div style="width:132px;height:132px;border-radius:16px;flex:0 0 auto;'
        'background:linear-gradient(135deg,#7C3AED,#22D3EE);"></div>'
    )
    st.html(
        f"""
        <div style="display:flex;gap:1.35rem;align-items:center;padding:1.4rem 1.5rem;
                    border:1px solid rgba(148,163,184,.16);border-radius:20px;
                    background:linear-gradient(135deg, rgba(139,92,246,.16), rgba(34,211,238,.06) 58%, rgba(255,255,255,.02));
                    box-shadow:0 18px 50px rgba(0,0,0,.22);">
          {thumb}
          <div style="min-width:0;flex:1;">
            <div style="font-size:.7rem;letter-spacing:.16em;text-transform:uppercase;
                        color:#A78BFA;font-weight:800;margin-bottom:.35rem;">{kind}</div>
            <div style="font-size:1.45rem;font-weight:800;color:#F5F9FF;line-height:1.2;
                        overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;">
              {esc(info.title)}
            </div>
            <div style="color:#9DB0C9;font-size:.88rem;margin-top:.45rem;">{esc(meta)}</div>
            <div style="display:flex;gap:.4rem;flex-wrap:wrap;margin-top:.8rem;">
              <span style="background:rgba(139,92,246,.16);border:1px solid rgba(139,92,246,.35);
                           color:#C4B5FD;border-radius:999px;padding:2px 10px;font-size:.72rem;font-weight:600;">
                {selected_count} selected
              </span>
              <span style="background:rgba(148,163,184,.10);border:1px solid rgba(148,163,184,.22);
                           color:#B9C7D9;border-radius:999px;padding:2px 10px;font-size:.72rem;font-weight:600;">
                Ready to download
              </span>
            </div>
          </div>
        </div>
        """
    )


def _thumb_html(track: Track, width: int = 78) -> str:
    """Thumbnail with a designed fallback for deleted/unavailable videos."""
    height = max(40, round(width * 0.5625))
    if not track.thumbnail:
        note = (
            '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#A5B4FC" '
            'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'
            "</svg>"
        )
        return (
            f'<div style="width:{width}px;height:{height}px;border-radius:9px;'
            'background:linear-gradient(135deg,#2E2459 0%,#123B4A 100%);'
            'border:1px solid rgba(148,163,184,.18);flex:0 0 auto;display:flex;'
            f'align-items:center;justify-content:center;">{note}</div>'
        )
    return (
        f'<div style="width:{width}px;height:{height}px;border-radius:9px;'
        f"background-image:url('{esc(track.thumbnail)}'),linear-gradient(135deg,#2E2459 0%,#123B4A 100%);"
        'background-size:cover;background-position:center;'
        'border:1px solid rgba(148,163,184,.18);flex:0 0 auto;"></div>'
    )


def track_row(track: Track, *, selected: bool, disabled: bool, archived: bool, epoch: int) -> bool:
    c0, c1, c2, c3 = st.columns([0.055, 0.15, 0.635, 0.16], vertical_alignment="center")
    with c0:
        checked = st.checkbox(
            f"Select {track.title}",
            value=selected,
            key=f"sel_{epoch}_{track.id}",
            disabled=disabled,
            label_visibility="collapsed",
        )
    with c1:
        st.markdown(_thumb_html(track), unsafe_allow_html=True)
    with c2:
        channel_bits = [esc(track.channel)] if track.channel else []
        channel_bits.append(fmt_duration(track.duration))
        meta = " · ".join(channel_bits)
        badge = (
            '<span style="background:rgba(52,211,153,.13);border:1px solid rgba(52,211,153,.3);'
            'color:#34D399;border-radius:999px;padding:1px 8px;font-size:.68rem;font-weight:700;">'
            "Downloaded</span>"
            if archived
            else ""
        )
        st.markdown(
            f'<div style="font-weight:600;color:#EDF3FC;line-height:1.35;overflow:hidden;'
            f'text-overflow:ellipsis;white-space:nowrap;" title="{esc(track.title)}">{esc(track.title)}</div>'
            f'<div style="color:#93A4BC;font-size:.78rem;margin-top:3px;display:flex;gap:7px;'
            f'align-items:center;flex-wrap:wrap;"><span>{meta}</span>{badge}</div>',
            unsafe_allow_html=True,
        )
    with c3:
        label = f"#{track.index}" if track.index else ""
        st.markdown(
            f'<div style="text-align:right;color:#7B8DA6;font-size:.74rem;">{label}</div>',
            unsafe_allow_html=True,
        )
    return checked


def intro_cards() -> None:
    columns = st.columns(3)
    cards = [
        (
            ":material/playlist_play: Pick a playlist",
            "Paste any YouTube playlist, album, single video, or Shorts link.",
        ),
        (
            ":material/tune: Dial in the quality",
            "MP3 up to 320 kbps or MP4 up to 4K, with parallel downloads.",
        ),
        (
            ":material/monitor_heart: Watch it happen",
            "Live speed, ETA, per-track progress, and a friendly log.",
        ),
    ]
    for column, (title, body) in zip(columns, cards):
        with column, st.container(border=True, height="stretch"):
            st.markdown(f"**{title}**")
            st.caption(body)


def empty_library() -> None:
    with st.container(border=True):
        st.markdown("### :material/folder_open: Nothing here yet")
        st.caption(
            "Finished downloads appear in this library automatically. "
            "Head to the Download tab to grab your first playlist."
        )
