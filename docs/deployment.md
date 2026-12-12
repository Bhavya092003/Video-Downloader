# Running it at home and sharing it with friends

This guide runs the app in Docker on a Raspberry Pi (or any always-on Linux machine at home) and shares it through a tunnel, so you never open a port on your router. Home internet connections often don't allow incoming connections anyway, and a tunnel works around that.

Keep it to people you trust. Downloads use your home internet, and the sites see your home IP address.

## 1. Prepare the machine

Use a 64-bit Raspberry Pi OS if you can (`uname -m` should print `aarch64`). Then install Docker:

```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
```

Log out and back in so the group change applies, then check with `docker compose version`.

## 2. Get the code and set a password

```bash
git clone https://github.com/<your-username>/video-downloader.git
cd video-downloader
cp .env.example .env
nano .env
```

In `.env`, replace `ACCESS_PASSWORD` with a long random one (`openssl rand -base64 18` makes one). Everyone who opens the site will be asked for it. The username can be anything.

## 3. Start it

```bash
docker compose up -d --build
```

The first build takes a few minutes on a Pi. When it finishes, test it on the Pi itself:

```bash
curl http://127.0.0.1:8000/healthz
```

You should see `{"ok":true}`. The app only listens on the Pi itself, so nobody else can reach it yet.

## 4. Choose how to share it

### Option A: Cloudflare quick tunnel (fastest, no account or domain)

```bash
docker compose --profile tunnel up -d
docker compose logs cloudflared | grep trycloudflare
```

Send the `https://....trycloudflare.com` link and the password to your friends. The link changes whenever the tunnel restarts, and Cloudflare gives no uptime promise for quick tunnels, so use this for testing.

### Option B: Cloudflare named tunnel (stable link, needs a domain)

1. Add a domain to a free Cloudflare account.
2. In the Cloudflare dashboard, go to Zero Trust > Networks > Tunnels, create a tunnel, and copy its token.
3. Point a hostname such as `dl.yourdomain.com` at `http://app:8000`.
4. In `docker-compose.yml`, change the `cloudflared` command to `tunnel --no-autoupdate run --token <your-token>` and remove the `--url` part.

You can also add Cloudflare Access there to require an email login in front of the password.

### Option C: Tailscale Funnel (public link, nothing else exposed)

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --accept-dns=false
sudo tailscale funnel --bg 8000
```

Funnel exposes only this web app, behind your password. Do **not** use Tailscale's "share this machine" feature for a Pi that does other jobs: it gives the other person network access to everything on that machine unless you write access rules (ACLs) to prevent it.

## 5. Keep it healthy

| Task | Command |
| --- | --- |
| See logs | `docker compose logs -f app` |
| Restart (also updates yt-dlp) | `docker compose restart app` |
| Update the app after a `git pull` | `docker compose up -d --build` |
| Stop everything | `docker compose down` |

yt-dlp is updated every time the container starts, and sites break often, so restart weekly. To automate it, run `crontab -e` and add:

```
0 4 * * 1 cd /home/pi/video-downloader && docker compose restart app
```

(Change the path to wherever you cloned the repo.)

## Built-in protections

- Password for every page and download, with a limit on wrong guesses
- Addresses that point at your own network (localhost, 192.168.x.x, and so on) are refused
- Requests per minute are limited per visitor
- At most 2 downloads at once, 3 hours and 1 GB per file by default
- Files are deleted as soon as they have been sent, and anything abandoned after an hour
- The container runs as a normal user, and the app is only exposed through the tunnel

Change the limits in `.env`, then run `docker compose up -d`.

## Troubleshooting

- **Build fails on `curl-cffi`** (common on 32-bit Pi OS): in `requirements.txt` change `yt-dlp[default]` to `yt-dlp`, and in `docker/entrypoint.sh` do the same, then rebuild.
- **Everyone shares one rate limit**: set `TRUST_PROXY=1` in `.env` when using a Cloudflare tunnel, so the app sees each visitor's real IP.
- **Downloads fail on a site that works on your laptop**: update yt-dlp (`docker compose restart app`) and check the logs.
- **SD card wear**: downloads are written to disk before they are sent. For heavy use, put the Docker data on a USB SSD.

## Running without Docker (Raspberry Pi that also runs other services)

If the Pi already runs something important, such as AdGuard Home for your home DNS, a native install with a systemd service is lighter than Docker and can cap how much CPU and memory the app uses. The service file is `deploy/video-downloader.service`.

```bash
sudo apt update && sudo apt install -y python3-venv git ffmpeg
sudo useradd --system --no-create-home --shell /usr/sbin/nologin videodl
sudo git clone https://github.com/<your-username>/video-downloader.git /opt/video-downloader
cd /opt/video-downloader
sudo python3 -m venv venv
sudo venv/bin/python -m pip install -r requirements.txt
sudo cp .env.example .env
sudo nano .env
```

In `.env`, set `ACCESS_PASSWORD`, and add:

```
DOWNLOAD_DIR=/dev/shm/video-downloader
MAX_CONCURRENT_DOWNLOADS=1
MAX_FILESIZE_MB=1000
MAX_TEMP_MB=2500
FILE_MAX_AGE_SECONDS=900
```

Writing downloads to RAM (`/dev/shm`) avoids wearing out an SD card. Then start the service:

```bash
sudo chown -R videodl:videodl /opt/video-downloader
sudo chmod 600 /opt/video-downloader/.env
sudo cp deploy/video-downloader.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now video-downloader
curl http://127.0.0.1:8000/healthz
```

| Task | Command |
| --- | --- |
| Logs | `sudo journalctl -u video-downloader -f` |
| Restart (also updates yt-dlp) | `sudo systemctl restart video-downloader` |
| Update the app | `sudo -u videodl git -C /opt/video-downloader pull`, then restart |

When installing Tailscale on a machine that is also your DNS server, use `sudo tailscale up --accept-dns=false` so it does not change the machine's DNS settings. For sharing, prefer a Cloudflare tunnel or `tailscale funnel` (see above) over sharing the machine itself.

## Keeping your Pi private

What friends can reach: only the web page and its five actions (fetch info, thumbnail, start download, check progress, get file). They cannot see your Pi's CPU, memory, files, other services, or network.

What protects that:

- **Only the app is exposed.** It listens on `127.0.0.1`, and the tunnel forwards only that one port. Nothing else on the Pi (SSH, AdGuard's admin page) is reachable through it.
- **No information pages.** The API documentation pages and the old status endpoint are turned off, the server does not announce its software version, and error messages have server paths removed.
- **Address blocking.** The app refuses links that point at localhost or your home network.
- **Locked-down service.** It runs as its own user with no ability to change the system, and it is limited in CPU and memory so AdGuard stays responsive.
- **No files kept.** Each file is deleted from the server as soon as it has been sent to the person who asked for it, and downloads are written to RAM, never to the SD card.

### Recommended extra step: block the app from your home network

This makes the operating system itself refuse connections from the app to your home network, as a second layer behind the address blocking. First find your DNS server:

```bash
grep nameserver /etc/resolv.conf
```

Then install the drop-in:

```bash
sudo mkdir -p /etc/systemd/system/video-downloader.service.d
sudo cp /opt/video-downloader/deploy/lan-lockdown.conf /etc/systemd/system/video-downloader.service.d/lockdown.conf
sudo nano /etc/systemd/system/video-downloader.service.d/lockdown.conf
```

If the nameserver is `127.0.0.1` or `127.0.0.53`, change nothing. If it is an address like `192.168.x.x`, remove the `#` from the last line and put that address there. Then:

```bash
sudo systemctl daemon-reload
sudo systemctl restart video-downloader
```

Try a download. If it fails with a "name or service not known" error, the DNS address is missing from the allow line.
