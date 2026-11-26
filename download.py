"""Interactive command-line front-end for the shared download engine.

For the graphical version run:  streamlit run app.py
"""

import core

DOWNLOAD_DIR = core.DOWNLOAD_DIR
MAX_WORKERS = core.MAX_WORKERS


# ─────────────────────────────────────────────
#  CLI prompt helpers
# ─────────────────────────────────────────────
def prompt_mode() -> str:
    print("\nWhat do you want to download?")
    print("  [1] Audio (MP3)")
    print("  [2] Video (MP4)")
    while True:
        choice = input("Enter 1 or 2: ").strip()
        if choice == "1":
            return "audio"
        if choice == "2":
            return "video"
        print("  Please enter 1 or 2.")


def prompt_audio_quality() -> str:
    print("\nAudio quality (MP3 bitrate):")
    print("  [1] 320 kbps  - best quality")
    print("  [2] 192 kbps  - good quality  (default)")
    print("  [3] 128 kbps  - smaller files")
    mapping = {"1": "320", "2": "192", "3": "128", "": "192"}
    while True:
        choice = input("Enter 1 / 2 / 3 [default 2]: ").strip()
        if choice in mapping:
            return mapping[choice]
        print("  Please enter 1, 2, or 3.")


def prompt_video_quality() -> str:
    print("\nVideo quality (max resolution):")
    print("  [1] Best available  (default)")
    print("  [2] 1080p")
    print("  [3] 720p")
    print("  [4] 480p")
    print("  [5] 360p")
    print("  [6] 4K  (2160p)")
    mapping = {
        "1": "best", "": "best",
        "2": "1080",
        "3": "720",
        "4": "480",
        "5": "360",
        "6": "2160",
    }
    while True:
        choice = input("Enter 1-6 [default 1]: ").strip()
        if choice in mapping:
            return mapping[choice]
        print("  Please enter a number from 1 to 6.")


# ─────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 55)
    print("  YouTube Playlist / Video Downloader")
    print("=" * 55)

    url = input("\nEnter YouTube playlist or video URL: ").strip().strip('"').strip("'")

    mode = prompt_mode()

    if mode == "audio":
        quality = prompt_audio_quality()
    else:
        quality = prompt_video_quality()

    workers_input = input(f"\nParallel workers? (default {MAX_WORKERS}): ").strip()
    workers = int(workers_input) if workers_input.isdigit() and int(workers_input) > 0 else MAX_WORKERS

    print("\n" + "=" * 55)
    try:
        core.download_playlist(url, mode, quality, workers)
    except (RuntimeError, ValueError) as exc:
        print(f"\n[ERROR] {exc}")
        print("Tip: update yt-dlp (pip install -U yt-dlp) or set up cookies.txt for private videos.")
        raise SystemExit(1) from exc
