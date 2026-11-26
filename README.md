# Playlist Studio

A fast, parallel YouTube playlist and video downloader with a polished web UI and a matching command-line tool. Download entire playlists or single videos as **MP3 audio** (up to 320 kbps) or **MP4 video** (up to 4K). Powered by `yt-dlp` with bundled FFmpeg.

![Playlist Studio interface](assets/ui-preview.png)

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-1.67%2B-FF4B4B?logo=streamlit&logoColor=white)
![yt-dlp](https://img.shields.io/badge/yt--dlp-powered-8B5CF6)

---

## Two ways to use it

| Web UI | CLI |
| --- | --- |
| `streamlit run app.py` | `python download.py` |
| Playlist preview, track selection, live progress, library, persisted settings | Step-by-step prompts, same engine |

Both front-ends share the same download engine (`core.py`), so features and output files stay consistent.

---

## Features

**Downloading**
- Audio (MP3) at 320 / 192 / 128 kbps
- Video (MP4) at best / 4K / 1440p / 1080p / 720p / 480p / 360p
- Playlists, single videos, Shorts, and YouTube Music links
- Parallel workers (1–8), configurable per run
- Optional speed limit (1–10 MB/s)
- Automatic FFmpeg via `imageio-ffmpeg` — no manual install
- Clean playlist URLs (`watch?v=…&list=…` → playlist)
- “Only this video” override when a URL contains both a video and a playlist

**Web UI**
- Fetch a playlist before downloading and preview every track with thumbnails and durations
- Search/filter tracks, select all/clear, paginate large playlists
- Live per-track progress with speed, ETA, and conversion phase
- Cancel a batch safely; finished files are kept
- Retry only the failed tracks
- Built-in library: play, reveal in folder, or delete finished files
- Click-to-clear skip list, one-click yt-dlp update, environment diagnostics
- Cookies support: `cookies.txt` file or browser cookies
- Optional metadata and cover-art embedding
- Dark, responsive interface with persisted defaults (`.settings.json`)

**Reliability**
- Download archive (`.archive.txt`) skips tracks that were already fetched
- Manifest (`.manifest.json`) maps files back to videos for library cleanup
- Friendly error messages for private, age-restricted, members-only, 403, 429, and network failures
- Automatic JS runtime detection (Deno, Node, Bun, QuickJS) for current YouTube extraction

---

## Requirements

- Python 3.11+
- `yt-dlp`, `imageio-ffmpeg`, `streamlit` (see [`requirements.txt`](requirements.txt))
- Optional but recommended: [Deno](https://deno.com/) or Node.js for YouTube’s JS challenges

---

## Installation

```bash
git clone https://github.com/aabhushanCD/songs-videos-downloader
cd songs-videos-downloader

python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

---

## Run the web UI

```bash
streamlit run app.py
```

Streamlit opens `http://localhost:8501`.

### Download tab
1. Paste a playlist or video URL and press **Fetch tracks**.
2. Preview the playlist, then search and select the tracks you want.
3. Pick **Audio · MP3** or **Video · MP4** and a quality.
4. Open **Advanced** for workers, output folder, skip list, metadata, cookies, or a speed limit.
5. Press **Download N tracks** and watch live progress.

### Library tab
Finished files are listed automatically. Play a file in the browser, reveal it in Explorer/Finder, or delete it (which also removes it from the skip list).

### Settings tab
Set defaults, configure cookies, inspect the environment, update yt-dlp, or clear the skip list.

---

## Run the CLI

```bash
python download.py
```

```
=======================================================
  YouTube Playlist / Video Downloader
=======================================================
Enter YouTube playlist or video URL: https://www.youtube.com/playlist?list=...
What do you want to download?
  [1] Audio (MP3)
  [2] Video (MP4)
Audio quality (MP3 bitrate):
  [1] 320 kbps  - best quality
  [2] 192 kbps  - good quality  (default)
  [3] 128 kbps  - smaller files
Parallel workers? (default 4): 4
```

The CLI automatically uses `cookies.txt` from the working directory when it contains a valid Netscape-format cookie export.

---

## Quality options

### Audio (MP3)

| Value | Bitrate | Best for |
| --- | --- | --- |
| `320` | 320 kbps | Archiving, audiophiles |
| `192` | 192 kbps | General listening (default) |
| `128` | 128 kbps | Smaller files, phones |

### Video (MP4)

| Value | Resolution | Notes |
| --- | --- | --- |
| `best` | Best available | Auto-picks the highest quality (default) |
| `2160` | 4K | Ultra HD, largest files |
| `1440` | 1440p | QHD |
| `1080` | 1080p | Full HD |
| `720` | 720p | HD |
| `480` | 480p | SD |
| `360` | 360p | Low bandwidth |

Video downloads merge the best available video and audio streams into a single `.mp4`. If the requested height is unavailable, yt-dlp falls back to the next best option.

---

## Cookies

Cookies are needed for private, age-restricted, or members-only videos.

1. Export a Netscape-format `cookies.txt` from a signed-in browser.
2. Save it next to `app.py`.
3. In **Settings → Cookies**, choose **cookies.txt** (or **Custom file** / **Browser**).

`cookies.txt` is gitignored. The UI validates the file and warns when it is empty or malformed.

---

## Output structure

```
downloads/
├── .archive.txt        # tracks already downloaded (skip list)
├── .manifest.json      # video ID → file mapping used by the Library
├── 1 - Song Title.mp3
├── 2 - Another Song.mp3
└── …
```

Use **Settings → Default download folder** (or **Advanced → Save to**) to change the location. Track-number prefixes can be disabled.

---

## Keeping yt-dlp updated

YouTube changes its internals often. Update from **Settings → Environment → Update yt-dlp**, then restart the app, or run:

```bash
pip install -U yt-dlp
```

If you see a JavaScript-runtime warning, install Deno or Node.js. Playlist Studio detects it automatically and, when YouTube requires it, lets yt-dlp fetch the recommended challenge solver from GitHub. Missing runtimes do not break audio downloads, but can hide some high-resolution video formats.

---

## Project structure

```
app.py                 Streamlit UI (Download / Library / Settings)
core.py                Shared engine: playlist fetch, yt-dlp options, job runner
download.py            Interactive CLI
ui/
  components.py        Presentational helpers and track rows
  library.py           Library scanning, playback, delete
  theme.py             Small targeted style overrides
.streamlit/config.toml Dark theme: fonts, palette, radii
requirements.txt
```

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `403` / `429` errors | Lower workers to 1–2, wait, refresh cookies, update yt-dlp |
| Private / age-restricted video | Configure cookies |
| Formats missing / JS warning | Install Deno or Node.js; update yt-dlp |
| No audio in a merged MP4 | Update FFmpeg via `pip install -U imageio-ffmpeg` |
| Track skipped unexpectedly | The skip list already has it; clear it in Settings or delete the file from the Library |
| App port in use | `streamlit run app.py --server.port 8502` |

---

## License

MIT License — free to use, modify, and distribute.
