# Media Downloader

A small, self-hosted web app for saving video or audio from a link. Paste a URL, pick a quality, and the file downloads to your computer. It runs locally in your browser at `http://127.0.0.1:8000`.

Built with [FastAPI](https://fastapi.tiangolo.com/), [yt-dlp](https://github.com/yt-dlp/yt-dlp), and [FFmpeg](https://ffmpeg.org/).

<!-- Add a screenshot: save it as docs/screenshot.png, then uncomment the next line -->
<!-- ![Screenshot](docs/screenshot.png) -->

## Features

- Works with the 1,800+ sites that yt-dlp supports
- Video in the best available quality, or a specific height (720p, 1080p, 4K, ...) when the source offers it
- Audio-only download as MP3, M4A, or Opus
- Thumbnail, title, uploader, and duration preview
- Rename the file before downloading
- Live progress with speed and time remaining
- Handles streams served as HLS (`.m3u8`) playlists
- Light and dark theme that follows your system setting
- Runs on your own machine (binds to `127.0.0.1` by default)
- Optional password, rate limits, and size/length caps for sharing with friends
- Docker setup for self-hosting

## Requirements

- Python 3.10 or newer
- FFmpeg available on your `PATH`

## Quick start (Windows)

1. Install Python from [python.org](https://www.python.org/downloads/) and tick **Add Python to PATH**.
2. Install FFmpeg, then open a new terminal:
   ```
   winget install Gyan.FFmpeg
   ```
3. Clone the repo and run the launcher:
   ```
   git clone https://github.com/<your-username>/video-downloader.git
   cd video-downloader
   run.bat
   ```
4. Open <http://127.0.0.1:8000>.

`run.bat` creates a virtual environment, installs the dependencies, updates yt-dlp, and starts the server.

## Quick start (macOS / Linux)

```bash
# FFmpeg: brew install ffmpeg   or   sudo apt install ffmpeg
git clone https://github.com/<your-username>/video-downloader.git
cd video-downloader
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
python -m app.main
```

Then open <http://127.0.0.1:8000>.

## Usage

1. Paste a link and click **Get formats**.
2. Choose **Video** or **Audio only**, then a quality or format.
3. Edit the file name if you want, and click **Download**.

## Project structure

```
video-downloader/
├── app/
│   ├── __init__.py
│   ├── main.py          # FastAPI backend and yt-dlp download jobs
│   └── static/
│       └── index.html   # Single-page frontend (HTML, CSS, JS)
├── docker/
│   └── entrypoint.sh    # Updates yt-dlp, then starts the app
├── docs/
│   └── deployment.md    # Home hosting and sharing guide
├── Dockerfile
├── docker-compose.yml
├── .env.example         # Settings template
├── requirements.txt
├── run.bat              # Windows launcher
├── LICENSE
└── README.md
```

Files are written to a temporary `downloads/` folder (created at runtime, ignored by git) and are deleted from the server as soon as the file has been sent to the browser. Anything abandoned is removed after an hour.

## API

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/healthz` | Simple status check (no password needed, reveals nothing else) |
| `POST` | `/api/info` | Takes `{url}` and returns title, thumbnail, duration, and available heights |
| `GET` | `/api/thumb` | Proxies a thumbnail so sites that block hotlinking still work |
| `POST` | `/api/download` | Starts a download job and returns its `id` |
| `GET` | `/api/status/{id}` | Returns progress, speed, and time remaining |
| `GET` | `/api/file/{id}` | Sends the finished file |

## Sharing it with friends (self-hosting)

The repo includes a `Dockerfile` and `docker-compose.yml` for running the app at home, for example on a Raspberry Pi, and sharing it through a tunnel with a password. See [docs/deployment.md](docs/deployment.md) for the full guide.

Settings are read from environment variables (copy `.env.example` to `.env`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `ACCESS_PASSWORD` | empty | If set, visitors must enter it (any username) |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Where the server listens |
| `TRUST_PROXY` | off | Set to `1` behind a tunnel so rate limits use the real visitor IP |
| `MAX_CONCURRENT_DOWNLOADS` | `2` | Downloads running at once |
| `MAX_DURATION_SECONDS` | `10800` | Longest video allowed |
| `MAX_FILESIZE_MB` | `1000` | Largest file allowed |
| `MAX_TEMP_MB` | `2500` | New downloads are refused while temporary files exceed this |
| `DOWNLOAD_DIR` | `./downloads` | Where temporary files are written (use RAM on a Pi) |
| `RATE_LIMIT_PER_MIN` | `20` | Fetch/download requests per visitor per minute |
| `FILE_MAX_AGE_SECONDS` | `3600` | How long finished files are kept |

## Troubleshooting

**`No module named 'yt_dlp'`**: the dependencies were not installed in the Python you are running. Use `run.bat`, or run `python -m pip install -r requirements.txt` with the same Python.

**`pip.exe was blocked by your organization's Device Guard policy`**: call pip through Python instead: `python -m pip install -r requirements.txt`. `run.bat` already does this.

**`FFmpeg was not found`**: install FFmpeg and open a new terminal so the updated `PATH` is picked up.

**A site stops working**: update yt-dlp with `python -m pip install -U yt-dlp`. Sites change often, and a newer yt-dlp is usually the fix.

**The downloaded file is tiny or will not play**: open it in a text editor. If it starts with `#EXTM3U` it is a stream playlist. The app handles this automatically, but expired or protected links can still fail, so fetch a fresh link and try again.

## Limitations

- DRM-protected streams (Netflix, Prime Video, Spotify, and similar) cannot be downloaded.
- Videos that require a login, or sites with strong bot protection, may fail.
- Only the single video from a link is downloaded, not whole playlists.

## Legal

This tool is for personal use. Only download content you own, that is in the public domain, or that you otherwise have the right to save. You are responsible for following the terms of service of the sites you use and the copyright laws that apply to you. The authors do not endorse downloading copyrighted material without permission.

## Roadmap

- Playlist and batch downloads
- Subtitle download
- Cookie support for login-protected videos
- Docker image

## Acknowledgements

- [yt-dlp](https://github.com/yt-dlp/yt-dlp) does the heavy lifting of finding and downloading media.
- [FFmpeg](https://ffmpeg.org/) merges and converts the streams.

## License

[MIT](LICENSE)
