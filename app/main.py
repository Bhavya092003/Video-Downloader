"""
Media downloader.
FastAPI + yt-dlp + FFmpeg. Runs locally at http://127.0.0.1:8000 by default.
Settings can be changed with environment variables (see .env.example).
"""
import base64
import ipaddress
import os
import re
import secrets
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict, deque
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from starlette.background import BackgroundTask

# ---------- settings (environment variables) ----------
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))
ACCESS_PASSWORD = os.getenv("ACCESS_PASSWORD", "")         # empty = no password
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "2"))
MAX_DURATION = int(os.getenv("MAX_DURATION_SECONDS", "10800"))   # 3 hours
MAX_FILESIZE_MB = int(os.getenv("MAX_FILESIZE_MB", "1000"))
MAX_TEMP_MB = int(os.getenv("MAX_TEMP_MB", "2500"))             # cap on temporary files
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "20"))
TRUST_PROXY = os.getenv("TRUST_PROXY", "") == "1"          # read real IP from tunnel headers

BASE_DIR = Path(__file__).parent          # .../app
ROOT_DIR = BASE_DIR.parent                # project root
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", ROOT_DIR / "downloads"))
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_AGE_SECONDS = int(os.getenv("FILE_MAX_AGE_SECONDS", "3600"))  # delete downloads after 1 hour

app = FastAPI(title="Media downloader", docs_url=None, redoc_url=None, openapi_url=None)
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
JOB_DIR_RE = re.compile(r"^[0-9a-f]{32}$")   # only folders we created are ever deleted


def safe_error(e: Exception) -> str:
    """Error text that is safe to show visitors (no colour codes, no server paths)."""
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    for path in (str(DOWNLOAD_DIR), str(ROOT_DIR), str(BASE_DIR)):
        msg = msg.replace(path, "...")
    return msg[:400]


def temp_usage_mb() -> float:
    return sum(f.stat().st_size for f in DOWNLOAD_DIR.rglob("*") if f.is_file()) / (1024 * 1024)


def discard_job(job_id: str) -> None:
    """Delete a job's files and forget it. Runs right after the file has been sent."""
    shutil.rmtree(DOWNLOAD_DIR / job_id, ignore_errors=True)
    JOBS.pop(job_id, None)


def clean_name(name: Optional[str]) -> str:
    """Make a user-typed file name safe for Windows. Returns '' if nothing usable is left."""
    if not name:
        return ""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    name = re.sub(r"\.(mp4|mkv|webm|mp3|m4a|opus)$", "", name.strip(), flags=re.IGNORECASE)
    return name.strip(" .")[:150]


def host_is_public(host: str) -> bool:
    """True only if the host resolves to public internet addresses (blocks localhost,
    home/office networks, cloud metadata addresses, and similar)."""
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def check_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise HTTPException(400, "Enter a full link starting with http:// or https://")
    if not host_is_public(urlparse(url).hostname or ""):
        raise HTTPException(400, "That address is not allowed.")
    return url


class SafeRedirects(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect so a public URL cannot bounce us to an internal one."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlparse(newurl)
        if parts.scheme not in ("http", "https") or not host_is_public(parts.hostname or ""):
            raise urllib.error.URLError("redirect blocked")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


SAFE_OPENER = urllib.request.build_opener(SafeRedirects)


def cleanup_old_files() -> None:
    now = time.time()
    for d in DOWNLOAD_DIR.iterdir():
        if d.is_dir() and JOB_DIR_RE.match(d.name) and now - d.stat().st_mtime > MAX_AGE_SECONDS:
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
        "max_filesize": MAX_FILESIZE_MB * 1024 * 1024,
        "match_filter": yt_dlp.utils.match_filter_func(f"duration <? {MAX_DURATION}"),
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
        msg = safe_error(e)
        job.update(stage="error", error=msg)


# ---------- API ----------
@app.post("/api/info")
def info(req: InfoRequest):
    url = check_url(req.url)
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
            data = ydl.extract_info(url, download=False)
    except Exception as e:  # noqa: BLE001
        msg = safe_error(e)
        raise HTTPException(400, msg)

    if (data.get("duration") or 0) > MAX_DURATION:
        raise HTTPException(400, f"This video is too long (the limit is {MAX_DURATION // 60} minutes).")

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
        with SAFE_OPENER.open(urllib.request.Request(src, headers=headers), timeout=10) as r:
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
    active = sum(1 for j in JOBS.values() if j.get("stage") in ("starting", "downloading", "processing"))
    if active >= MAX_CONCURRENT:
        raise HTTPException(429, "The server is busy with other downloads. Try again in a minute.")
    if temp_usage_mb() >= MAX_TEMP_MB:
        raise HTTPException(429, "The server's temporary storage is full. Try again in a few minutes.")
    job_id = uuid.uuid4().hex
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
        raise HTTPException(404, "This file is not available. It may already have been downloaded or expired.")
    # The file is removed from the server as soon as it has been sent.
    return FileResponse(job["file"], filename=job["filename"], background=BackgroundTask(discard_job, job_id))


# ---------- access control and rate limiting ----------
HITS: dict[str, deque] = defaultdict(deque)       # expensive requests per IP
FAILS: dict[str, deque] = defaultdict(deque)      # wrong-password attempts per IP


def client_ip(request: Request) -> str:
    if TRUST_PROXY:
        fwd = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def too_many(bucket: dict, ip: str, limit: int) -> bool:
    now = time.time()
    q = bucket[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def password_ok(header: str) -> bool:
    if not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
    except Exception:  # noqa: BLE001
        return False
    return secrets.compare_digest(decoded.partition(":")[2].encode(), ACCESS_PASSWORD.encode())


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    ip = client_ip(request)
    if ACCESS_PASSWORD and path != "/healthz":
        if not password_ok(request.headers.get("authorization", "")):
            if request.headers.get("authorization") and too_many(FAILS, ip, 10):
                return JSONResponse({"detail": "Too many wrong passwords. Wait a minute."}, status_code=429)
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Media downloader"'})
    expensive = (path in ("/api/info", "/api/download") and request.method == "POST") or path == "/api/thumb"
    if expensive and too_many(HITS, ip, RATE_LIMIT_PER_MIN * (5 if path == "/api/thumb" else 1)):
        return JSONResponse({"detail": "Too many requests. Wait a minute and try again."}, status_code=429)
    return await call_next(request)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ---------- web page ----------
@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


def cleanup_loop() -> None:
    while True:
        time.sleep(600)
        try:
            cleanup_old_files()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    import uvicorn

    if HOST not in ("127.0.0.1", "localhost") and not ACCESS_PASSWORD:
        print("WARNING: listening on a network address with no ACCESS_PASSWORD set.")
    for leftover in DOWNLOAD_DIR.iterdir():          # jobs from before a restart are orphans
        if leftover.is_dir() and JOB_DIR_RE.match(leftover.name):
            shutil.rmtree(leftover, ignore_errors=True)
    threading.Thread(target=cleanup_loop, daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT, server_header=False)
