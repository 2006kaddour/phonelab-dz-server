import json, os, re, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from yt_dlp import YoutubeDL

ALLOWED = ("instagram.com", "tiktok.com", "facebook.com", "fb.watch", "youtube.com", "youtu.be")
MAX_BYTES = 200 * 1024 * 1024
_hits = {}
_lock = threading.Lock()

def allowed(url):
    try:
        p = urllib.parse.urlparse(url)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    return p.scheme in ("http", "https") and any(host == d or host.endswith("." + d) for d in ALLOWED)

def rate_ok(ip):
    now = time.time()
    with _lock:
        hits = [t for t in _hits.get(ip, []) if now - t < 3600]
        if len(hits) >= 30:
            _hits[ip] = hits
            return False
        hits.append(now)
        _hits[ip] = hits
        return True

def height_of(quality):
    m = re.search(r"(\d{3,4})", str(quality or ""))
    return int(m.group(1)) if m else None

def extract(url, quality):
    h = height_of(quality)
    fmt = f"best[height<={h}][ext=mp4]/best[height<={h}]/best" if h else "best[ext=mp4]/best"
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "format": fmt, "socket_timeout": 30}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("entries"):
        info = next((e for e in info["entries"] if e), info)
    return info

def pick(info, quality):
    h = height_of(quality)
    cands = []
    for f in info.get("formats") or []:
        u = f.get("url") or ""
        if not u.startswith("http") or f.get("protocol") not in (None, "http", "https"):
            continue
        if f.get("vcodec") == "none":
            continue
        fh = f.get("height") or 0
        if h and fh and fh > h:
            continue
        size = f.get("filesize") or f.get("filesize_approx") or 0
        cands.append(((fh, size), f))
    if cands:
        return max(cands, key=lambda x: x[0])[1]
    return info

class Handler(BaseHTTPRequestHandler):
    server_version = "PhoneLab/1.0"
    def log_message(self, *args):
        pass
    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()
    def client_ip(self):
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        if p.path == "/health":
            return self.send_json(200, {"ok": True})
        if p.path == "/":
            return self.send_json(200, {"ok": True, "service": "phonelab-dz-downloader"})
        if p.path == "/api/download":
            return self.handle_download(urllib.parse.parse_qs(p.query))
        return self.send_json(404, {"ok": False, "error": "not found"})
    def do_POST(self):
        p = urllib.parse.urlparse(self.path)
        if p.path != "/api/resolve":
            return self.send_json(404, {"ok": False, "error": "not found"})
        if not rate_ok(self.client_ip()):
            return self.send_json(429, {"ok": False, "error": "rate limit exceeded"})
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 65536)
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return self.send_json(400, {"ok": False, "error": "invalid JSON"})
        url = str(data.get("url") or "").strip()
        quality = data.get("quality")
        if not allowed(url):
            return self.send_json(400, {"ok": False, "error": "only public Instagram, TikTok, Facebook or YouTube URLs are allowed"})
        try:
            info = extract(url, quality)
            chosen = pick(info, quality)
            direct = chosen.get("url") or info.get("url")
            if not direct:
                raise ValueError("no downloadable format found")
            q = urllib.parse.urlencode({"url": url, "quality": quality or ""})
            return self.send_json(200, {
                "ok": True,
                "title": info.get("title"),
                "ext": chosen.get("ext") or info.get("ext") or "mp4",
                "duration": info.get("duration"),
                "thumbnail": info.get("thumbnail"),
                "download_url": direct,
                "proxy_download_url": "/api/download?" + q,
            })
        except Exception as e:
            return self.send_json(502, {"ok": False, "error": str(e)[:500]})
    def handle_download(self, qs):
        if not rate_ok(self.client_ip()):
            return self.send_json(429, {"ok": False, "error": "rate limit exceeded"})
        url = (qs.get("url") or [""])[0]
        quality = (qs.get("quality") or [""])[0]
        if not allowed(url):
            return self.send_json(400, {"ok": False, "error": "URL not allowed"})
        try:
            info = extract(url, quality)
            chosen = pick(info, quality)
            direct = chosen.get("url") or info.get("url")
            if not direct or not direct.startswith("http"):
                raise ValueError("no downloadable format found")
            size = chosen.get("filesize") or chosen.get("filesize_approx") or 0
            if size and size > MAX_BYTES:
                return self.send_json(413, {"ok": False, "error": "file exceeds 200MB"})
            req = urllib.request.Request(direct, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                if total > MAX_BYTES:
                    return self.send_json(413, {"ok": False, "error": "file exceeds 200MB"})
                ext = chosen.get("ext") or info.get("ext") or "mp4"
                name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(info.get("title") or "video"))[:80] or "video"
                self.send_response(200)
                self.cors()
                self.send_header("Content-Type", resp.headers.get("Content-Type") or "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{name}.{ext}"')
                if total:
                    self.send_header("Content-Length", str(total))
                self.end_headers()
                sent = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    sent += len(chunk)
                    if sent > MAX_BYTES:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self.send_json(502, {"ok": False, "error": str(e)[:500]})
            except Exception:
                pass

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
