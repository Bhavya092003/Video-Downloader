"""
Personal video/audio downloader.
FastAPI + yt-dlp + FFmpeg. Runs locally at http://127.0.0.1:8000
"""
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin
import urllib.request

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

BASE_DIR = Path(__file__).parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)
MAX_AGE_SECONDS = 60 * 60  # delete finished downloads after 1 hour

app = FastAPI(title="Media downloader")
JOBS: dict[str, dict] = {}


# ---------- models ----------
class InfoRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    mode: str = "video"            # "video" or "audio"
    height: Optional[int] = None   # e.g. 1080; None = best available
    audio_format: str = "mp3"      # mp3, m4a, opus
    filename: Optional[str] = None  # custom name, without extension


# ---------- helpers ----------
def clean_name(name: Optional[str]) -> str:
    """Make a user-typed file name safe for Windows. Returns '' if nothing usable is left."""
    if not name:
        return ""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    name = re.sub(r"\.(mp4|mkv|webm|mp3|m4a|opus)$", "", name.strip(), flags=re.IGNORECASE)
    return name.strip(" .")[:150]


def check_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(400, "Enter a full link starting with http:// or https://")
    return url


def cleanup_old_files() -> None:
    now = time.time()
    for d in DOWNLOAD_DIR.iterdir():
        if d.is_dir() and now - d.stat().st_mtime > MAX_AGE_SECONDS:
            shutil.rmtree(d, ignore_errors=True)
            JOBS.pop(d.name, None)


def build_options(req: DownloadRequest, out_dir: Path, hook) -> dict:
    opts = {
        "outtmpl": str(out_dir / ((clean_name(req.filename).replace("%", "%%") + ".%(ext)s")
                                  if clean_name(req.filename) else "%(title).120B.%(ext)s")),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "windows_filenames": True,
        "retries": 5,
        "concurrent_fragment_downloads": 4,
        "progress_hooks": [hook],
    }
    if req.mode == "audio":
        codec = req.audio_format if req.audio_format in ("mp3", "m4a", "opus") else "mp3"
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": codec, "preferredquality": "192"}
        ]
    else:
        if req.height:
            h = int(req.height)
            opts["format"] = f"bestvideo*[height<={h}]+bestaudio/best[height<={h}]/best"
        else:
            opts["format"] = "bestvideo*+bestaudio/best"
        opts["merge_output_format"] = "mp4"
    return opts


def fmt_speed(bps) -> str:
    if not bps:
        return ""
    v = float(bps)
    for unit in ("B/s", "KiB/s", "MiB/s"):
        if v < 1024:
            return f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} GiB/s"


def fmt_eta(sec) -> str:
    if sec is None:
        return ""
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def pick_file(out_dir: Path) -> Path:
    files = [
        p for p in out_dir.iterdir()
        if p.is_file() and p.suffix not in (".part", ".ytdl", ".temp")
    ]
    if not files:
        raise RuntimeError("Download finished but no file was produced.")
    return max(files, key=lambda p: p.stat().st_size)


def is_playlist_file(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(7) == b"#EXTM3U"


def pick_variant(text: str, req: DownloadRequest) -> Optional[str]:
    """Choose a stream URL from an HLS master playlist."""
    variants = []  # (height, bandwidth, url)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines):
            res = re.search(r"RESOLUTION=\d+x(\d+)", line)
            bw = re.search(r"BANDWIDTH=(\d+)", line)
            url = urljoin(req.url, lines[i + 1])
            variants.append((int(res.group(1)) if res else 0, int(bw.group(1)) if bw else 0, url))
    if not variants:
        return None
    if req.height:
        allowed = [v for v in variants if v[0] <= req.height]
        if allowed:
            return max(allowed, key=lambda v: (v[0], v[1]))[2]
        return min(variants, key=lambda v: v[0])[2]
    return max(variants, key=lambda v: (v[0], v[1]))[2]


def run_job(job_id: str, req: DownloadRequest) -> None:
    job = JOBS[job_id]
    out_dir = DOWNLOAD_DIR / job_id
    out_dir.mkdir(exist_ok=True)

    def hook(d: dict) -> None:
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                job["progress"] = round(d["downloaded_bytes"] / total * 100, 1)
            job["speed"] = fmt_speed(d.get("speed"))
            job["eta"] = fmt_eta(d.get("eta"))
            job["stage"] = "downloading"
        elif d["status"] == "finished":
            job["progress"] = 100
            job["stage"] = "processing"

    try:
        with yt_dlp.YoutubeDL(build_options(req, out_dir, hook)) as ydl:
            ydl.download([req.url])

        final = pick_file(out_dir)

        # Some sites serve an HLS playlist (text) at a link ending in .mp4.
        # If that is what we got, follow it to the real video stream.
        if is_playlist_file(final):
            wanted_stem = final.stem
            variant = pick_variant(final.read_text("utf-8", "ignore"), req)
            final.unlink()
            if not variant:
                raise RuntimeError("The site returned a playlist with no playable streams.")
            job.update(stage="downloading", progress=0)
            opts = build_options(req, out_dir, hook)
            if req.mode == "video":
                opts["format"] = "best"  # HLS variants already contain audio
            opts["http_headers"] = {"Referer": req.url}
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([variant])
            final = pick_file(out_dir)
            renamed = final.with_name(wanted_stem + final.suffix)
            if not renamed.exists():
                final = final.rename(renamed)

        if not clean_name(req.filename):
            stem = re.sub(r"\s*\(\d+\)$", "", final.stem).strip()
            if stem and stem != final.stem and not final.with_name(stem + final.suffix).exists():
                final = final.rename(final.with_name(stem + final.suffix))

        job.update(stage="done", progress=100, file=str(final), filename=final.name)
    except Exception as e:  # noqa: BLE001
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))  # strip colour codes
        job.update(stage="error", error=msg)


# ---------- API ----------
@app.get("/api/health")
def health():
    return {"ffmpeg": shutil.which("ffmpeg") is not None, "yt_dlp": yt_dlp.version.__version__}


@app.post("/api/info")
def info(req: InfoRequest):
    url = check_url(req.url)
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
            data = ydl.extract_info(url, download=False)
    except Exception as e:  # noqa: BLE001
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
        raise HTTPException(400, msg)

    formats = data.get("formats") or []

    def is_video(f: dict) -> bool:
        # yt-dlp marks audio-only formats with "none"; unknown (None) still counts as video
        return f.get("vcodec") != "none" and f.get("video_ext") != "none"

    heights = sorted({f["height"] for f in formats if is_video(f) and f.get("height")}, reverse=True)
    has_video = (not formats) or any(is_video(f) for f in formats)
    thumb = data.get("thumbnail")
    if not thumb and data.get("thumbnails"):
        thumb = data["thumbnails"][-1].get("url")
    return {
        "title": data.get("title"),
        "thumbnail": thumb,
        "duration": data.get("duration"),
        "uploader": data.get("uploader") or data.get("channel"),
        "heights": heights,
        "has_video": has_video,
        "format_count": len(formats),
    }


@app.get("/api/thumb")
def thumb(src: str, ref: str = ""):
    """Fetch a thumbnail on the server so sites that block hotlinking still work."""
    src = check_url(src)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Referer": ref or src,
    }
    try:
        with urllib.request.urlopen(urllib.request.Request(src, headers=headers), timeout=10) as r:
            ctype = r.headers.get("Content-Type", "")
            if not ctype.startswith("image/"):
                raise ValueError("not an image")
            data = r.read(5_000_000)
    except Exception:  # noqa: BLE001
        raise HTTPException(404, "Thumbnail unavailable.")
    return Response(content=data, media_type=ctype, headers={"Cache-Control": "max-age=3600"})


@app.post("/api/download")
def start_download(req: DownloadRequest):
    req.url = check_url(req.url)
    if not shutil.which("ffmpeg"):
        raise HTTPException(500, "FFmpeg was not found. Install it and restart the app.")
    cleanup_old_files()
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"stage": "starting", "progress": 0, "speed": "", "eta": ""}
    threading.Thread(target=run_job, args=(job_id, req), daemon=True).start()
    return {"id": job_id}


@app.get("/api/status/{job_id}")
def status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown download.")
    return {k: v for k, v in job.items() if k != "file"}


@app.get("/api/file/{job_id}")
def get_file(job_id: str):
    job = JOBS.get(job_id)
    if not job or job.get("stage") != "done":
        raise HTTPException(404, "File is not ready.")
    return FileResponse(job["file"], filename=job["filename"])


# ---------- web page ----------
@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)