"""Gameshelf: Other devices: phone access and the shareable collection page."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import date as _date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (
    bug,
    CONFIG_LOCK,
    HERE,
    HOME,
    http_get,
    load_config,
    log,
    report,
    update_config,
    UPDATE_REPO,
    USER_ERRORS,
    VERSION,
    warn,
)
import gs_thumbs
from gs_online import (is_mature)
from gs_view import (grouped, IMAGE_TYPES, public, running_games)
from gs_db import (set_extra)
from gs_profiles import (active_profile, overlay_profile, profile_write)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher


# ---------- phone access ----------
PAIRING = {"code": None, "until": 0.0, "fails": []}


def lan_ip() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def phone_cfg() -> dict:
    return {"enabled": False, "port": 8767, "devices": {}, **(load_config().get("phone") or {})}


def phone_info() -> dict:
    p = phone_cfg()
    return {"enabled": p["enabled"], "url": f"http://{lan_ip()}:{p['port']}", "running": PHONE.running(),
            "devices": [{"id": k[:12], "name": v.get("name"), "added": v.get("added"), "last": v.get("last")} for k, v in p["devices"].items()],
            "code": PAIRING["code"] if time.time() < PAIRING["until"] else None, "until": PAIRING["until"]}


def make_phone_handler(db: "DB", launcher: "Launcher"):
    page = HERE / "phone.html"

    class P(BaseHTTPRequestHandler):
        timeout = 60           # a connection that goes quiet is closed

        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", headers=None):
            b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def device(self):
            ck = dict(x.strip().split("=", 1) for x in (self.headers.get("Cookie") or "").split(";") if "=" in x)
            tok = ck.get("gsdev")
            if not tok:
                return None
            h = hashlib.sha256(tok.encode()).hexdigest()
            with CONFIG_LOCK:            # (or a phone you remove at this moment would come back)
                p = phone_cfg()
                dev = p["devices"].get(h)
                if dev and time.time() - (dev.get("last") or 0) > 3600:
                    dev["last"] = int(time.time())
                    update_config(phone={**p, "devices": {**p["devices"], h: dev}})
            return dev

        def forget(self):
            """This phone signs out: its key stops working too, not just the copy in its browser."""
            ck = dict(x.strip().split("=", 1) for x in (self.headers.get("Cookie") or "").split(";") if "=" in x)
            h = hashlib.sha256(ck.get("gsdev", "").encode()).hexdigest()
            with CONFIG_LOCK:
                p = phone_cfg()
                update_config(phone={**p, "devices": {k: v for k, v in p["devices"].items() if k != h}})

        def game(self, gid):
            """A game this phone may see (a kids profile hides mature ones here too)."""
            g = db.get(str(gid or ""))
            return None if not g or g.get("hidden") or (active_profile().get("kids") and is_mature(g)) else g

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path in ("/", "/index.html"):
                if not page.exists():
                    return self.send(503, "<h2>Gameshelf is still setting up phone access. Refresh in a minute.</h2>", "text/html")
                return self.send(200, page.read_text().replace("__VERSION__", VERSION), "text/html; charset=utf-8",
                                 {"Cache-Control": "no-store"})
            if not self.device():
                return self.send(401, {"error": "not paired"})
            if u.path == "/p/games":
                out = []
                firsts = [public(lst[0]) for lst in grouped([g for g in db.all() if not g.get("hidden")]).values()]
                for pg in overlay_profile(db, firsts):       # the active profile's view (a kids profile hides mature games)
                    out.append({k2: pg.get(k2) for k2 in ("id", "title", "cover", "store", "platform", "installed", "playtime",
                                                           "last_played", "favorite", "status")})
                return self.send(200, out)
            if u.path == "/p/status":
                return self.send(200, {"running": [{"id": i, "title": (db.get(i) or {}).get("title", "")} for i in running_games(launcher)],
                                       "version": VERSION, "can_quit": [i for i in running_games(launcher) if i in launcher.running
                                                                        or i in getattr(getattr(launcher, "watcher", None), "active", {})]})
            if u.path == "/p/game":
                g = self.game(q.get("id", ""))
                if not g:
                    return self.send(404, {"error": "That game isn't there any more"})
                pg = overlay_profile(db, [public(g)])[0]
                return self.send(200, {k: pg.get(k) for k in ("id", "favorite", "status", "notes", "playtime", "last_played", "hltb_main", "rating")})
            if u.path == "/p/wishlist":
                return self.send(200, db.wish_all())
            if u.path == "/img":
                g = db.get(q.get("id", ""))
                p = Path(g.get(q.get("k", "cover")) or "") if g and q.get("k", "cover") in ("cover", "hero", "logo") else None
                if not p or not p.is_file():
                    return self.send(404, b"", "text/plain")
                w = gs_thumbs.size_for(q.get("w")) if q.get("k", "cover") == "cover" else None
                if w:                    # the small copy the page asked for, or the full cover until it's made
                    t, exact = gs_thumbs.best(p, w)
                    if not exact:
                        gs_thumbs.maker().want(p, w)
                    if t:
                        return self.send(200, t.read_bytes(), "image/jpeg", {"Cache-Control": "max-age=86400" if exact else "no-cache"})
                    return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                                     {"Cache-Control": "no-cache"})
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"), {"Cache-Control": "max-age=86400"})
            self.send(404, {"error": "unknown"})

        def do_POST(self):
            size = self.headers.get("Content-Length") or "0"
            n = min(int(size), 100_000) if size.isdigit() else 0
            try:
                b = json.loads(self.rfile.read(n) or b"{}")
                b = b if isinstance(b, dict) else {}
            except ValueError:
                b = {}
            if self.headers.get("X-Gameshelf") != "1":       # stops other websites from posting here
                return self.send(403, {"error": "forbidden"})
            if self.path == "/p/pair":
                now = time.time()
                PAIRING["fails"] = [t for t in PAIRING["fails"] if now - t < 600]
                if len(PAIRING["fails"]) >= 5:
                    return self.send(429, {"error": "Too many tries. Wait 10 minutes."})
                if not PAIRING["code"] or now > PAIRING["until"] or not secrets.compare_digest(str(b.get("code", "")).strip().encode(), PAIRING["code"].encode()):
                    PAIRING["fails"].append(now)
                    return self.send(403, {"error": "That code isn't right, or it expired. Get a new one in Gameshelf → Settings → Phone."})
                tok = secrets.token_urlsafe(32)
                p = phone_cfg()
                p["devices"][hashlib.sha256(tok.encode()).hexdigest()] = {"name": str(b.get("name") or "Phone")[:40], "added": int(now), "last": int(now)}
                update_config(phone=p)
                PAIRING.update(code=None, until=0)
                launcher.note(f"Paired {str(b.get('name') or 'a phone')[:40]} with Gameshelf.")
                return self.send(200, {"ok": True}, headers={"Set-Cookie": f"gsdev={tok}; Max-Age=31536000; HttpOnly; SameSite=Strict; Path=/"})
            if not self.device():
                return self.send(401, {"error": "not paired"})
            try:
                if self.path == "/p/launch":
                    g = db.get(b.get("id", ""))
                    if not g or not g.get("installed"):
                        raise RuntimeError("That game isn't installed")
                    if active_profile().get("kids") and is_mature(g):
                        raise RuntimeError("That game isn't available in this profile")
                    return self.send(200, {"result": launcher.launch(g["id"]), "title": g["title"]})
                if self.path == "/p/quit":
                    if not self.game(b.get("id")):
                        raise RuntimeError("That game isn't there any more")
                    return self.send(200, {"result": launcher.stop(b["id"])})
                if self.path == "/p/set":              # favorite, status and notes, for the active profile
                    g = self.game(b.get("id"))
                    if not g:
                        raise RuntimeError("That game isn't there any more")
                    ch = {}
                    if "favorite" in b:
                        ch["favorite"] = int(bool(b["favorite"]))
                    if b.get("status") in ("", "playing", "backlog", "beaten", "dropped"):
                        ch["status"] = b["status"]
                    if active_profile()["id"] != "main":
                        profile_write(db, g["id"], **ch, **({"notes": str(b["notes"])[:20000]} if "notes" in b else {}))
                    else:
                        db.update(g["id"], **ch)
                        if "notes" in b:
                            set_extra(db, g["id"], notes=str(b["notes"])[:20000])
                    return self.send(200, {"ok": True})
                if self.path == "/p/forget":
                    self.forget()
                    return self.send(200, {"ok": True}, headers={"Set-Cookie": "gsdev=; Max-Age=0; Path=/"})
            except Exception as e:  # noqa: BLE001
                if not isinstance(e, USER_ERRORS):
                    bug(f"phone {self.path}", e)
                return self.send(400, {"error": str(e) if isinstance(e, USER_ERRORS) else "Something went wrong (details are in the Gameshelf log)"})
            self.send(404, {"error": "unknown"})
    return P


def ensure_app_files():
    """Updaters before 1.8 only copied a fixed list of files: fetch any page this version needs that didn't come along."""
    for name in ("phone.html",):
        if not (HERE / name).exists():
            try:
                data = http_get(f"https://raw.githubusercontent.com/{UPDATE_REPO}/v{VERSION}/{name}", timeout=30, raw=True)
                if data.lstrip().startswith(b"<!DOCTYPE html>"):
                    (HERE / name).write_bytes(data)
                    log("fetched missing", name)
            except Exception as e:  # noqa: BLE001
                report(f"couldn't fetch {name}:", e)


class PhoneServer:
    def __init__(self):
        self.httpd, self.db, self.launcher = None, None, None

    def setup(self, db, launcher):
        self.db, self.launcher = db, launcher

    def running(self) -> bool:
        return self.httpd is not None

    def start(self):
        if self.httpd or not self.db:
            return
        p = phone_cfg()
        try:
            self.httpd = ThreadingHTTPServer(("0.0.0.0", int(p["port"])), make_phone_handler(self.db, self.launcher))
        except OSError as e:
            log("phone access couldn't start:", e)
            self.httpd = None
            raise RuntimeError(f"Couldn't open port {p['port']}: {e}") from e
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        log("phone access on", phone_info()["url"])

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


PHONE = PhoneServer()


# ---------- shareable collection page ----------
def _thumb_data_uri(path: str, width=220) -> str | None:
    """A small JPEG of a local cover, so the page stays a single, light file."""
    import base64
    import tempfile
    p = Path(path)
    if not p.is_file():
        return None
    try:
        from PIL import Image          # noqa: F401
        import io
        im = Image.open(p).convert("RGB")
        im.thumbnail((width, width * 2))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except ImportError:
        pass     # Pillow isn't installed: the share page uses the full-size image instead
    except Exception as e:  # noqa: BLE001
        warn("share-thumb", f"couldn't shrink {p} for the share page:", repr(e))
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "t.jpg"
        for cmd in ([shutil.which("magick"), str(p), "-resize", f"{width}x", "-quality", "78", str(out)],
                    [shutil.which("convert"), str(p), "-resize", f"{width}x", "-quality", "78", str(out)],
                    [shutil.which("ffmpeg"), "-loglevel", "error", "-y", "-i", str(p), "-vf", f"scale={width}:-2", "-q:v", "5", str(out)]):
            if cmd[0] and subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20) == 0 and out.exists():
                return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()
    if p.stat().st_size < 150_000:
        return f"data:{IMAGE_TYPES.get(p.suffix.lower(), 'image/jpeg')};base64," + base64.b64encode(p.read_bytes()).decode()
    return None


def build_share_page(db: "DB", opts: dict) -> dict:
    scope = opts.get("scope") or "installed"
    show_hours, show_ratings = opts.get("hours", True), opts.get("ratings", True)
    name = (opts.get("name") or active_profile().get("name") or "My").strip()[:40]
    pool = [g for g in db.all("hidden=0") if scope == "all" or g.get("installed")]
    rows = []
    for k, lst in grouped(pool).items():
        g = lst[0]
        ex = json.loads(g.get("extra") or "{}")
        if ex.get("share_hide"):
            continue
        ov = overlay_profile(db, [public(g)])
        if not ov:
            continue
        pg = ov[0]
        cover = None
        if g.get("cover") and not str(g["cover"]).startswith("http"):
            cover = _thumb_data_uri(g["cover"])
        if not cover and g.get("steam_appid"):
            cover = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{g['steam_appid']}/library_600x900.jpg"
        if not cover and str(g.get("cover") or "").startswith("http"):
            cover = g["cover"]
        rows.append({"t": pg["title"], "p": pg.get("platform") or "PC", "s": pg.get("store") or "", "c": cover,
                     "h": round((pg.get("playtime") or 0) / 60, 1) if show_hours else None,
                     "r": (pg.get("rating") or 0) if show_ratings else 0, "y": pg.get("year"),
                     "f": bool(pg.get("favorite")), "st": pg.get("status") or ""})
    rows.sort(key=lambda r: r["t"].lower())
    stats = {"games": len(rows), "platforms": len({r["p"] for r in rows}), "hours": round(sum(r["h"] or 0 for r in rows)) if show_hours else None}
    data = json.dumps({"name": name, "games": rows, "stats": stats, "made": _date.today().isoformat()}).replace("</", "<\\/")
    html = SHARE_TEMPLATE.replace("__DATA__", data).replace("__TITLE__", html_escape(f"{name}'s games" if name != "My" else "My games"))
    out = Path(os.path.expanduser(opts.get("path") or str(HOME / "Games" / "My Gameshelf.html")))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return {"path": str(out), "games": len(rows), "bytes": out.stat().st_size}


def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


SHARE_TEMPLATE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>
:root{--bg:#0a0c10;--panel:#11141b;--panel2:#171b24;--line:#232937;--text:#e9ecf3;--mute:#8a93a6;--accent:#ff7a45;--accent2:#ffb38f}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
header{padding:42px 28px 22px;background:radial-gradient(1200px 300px at 20% -10%,#ff7a4533,transparent),radial-gradient(900px 300px at 90% 0,#7a5cff22,transparent)}
.brand{display:flex;align-items:center;gap:10px;color:var(--mute);font-weight:700;font-size:13px;letter-spacing:.5px;text-transform:uppercase}
.brand i{width:20px;height:20px;border-radius:6px;background:conic-gradient(from 200deg,var(--accent),#ffcf6b,#ff4f7b,var(--accent))}
h1{font-size:clamp(30px,5vw,48px);margin:12px 0 18px;letter-spacing:-.5px}
.stats{display:flex;gap:28px;flex-wrap:wrap}.stats b{display:block;font-size:26px}.stats span{color:var(--mute);font-size:13px}
.bar{position:sticky;top:0;z-index:5;background:#0a0c10ee;backdrop-filter:blur(10px);padding:12px 28px;border-bottom:1px solid var(--line);display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.bar input{flex:1;min-width:200px;background:var(--panel2);border:1px solid var(--line);border-radius:11px;padding:10px 13px;color:var(--text);font:inherit;outline:none}
.chip{padding:7px 12px;border-radius:20px;background:var(--panel2);color:#c9cfdb;font-size:13px;cursor:pointer;user-select:none;white-space:nowrap}
.chip.on{background:#ff7a4530;color:var(--accent2)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:18px 14px;padding:22px 28px 60px}
.card{min-width:0}.poster{aspect-ratio:2/3;border-radius:11px;overflow:hidden;background:var(--panel2);position:relative;box-shadow:0 8px 24px #0006}
.poster img{width:100%;height:100%;object-fit:cover;display:block}
.ph{position:absolute;inset:0;display:flex;align-items:flex-end;padding:10px;font-weight:800;font-size:14px;line-height:1.15;background:linear-gradient(160deg,#2a3550,#120f1c)}
.fav{position:absolute;top:7px;right:7px;background:#000a;color:#ffcf6b;border-radius:20px;padding:1px 7px;font-size:12px}
.name{font-weight:650;font-size:13.5px;margin-top:7px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sub{color:var(--mute);font-size:12px;display:flex;justify-content:space-between;gap:6px}.stars{color:#ffcf6b;letter-spacing:1px}
footer{color:var(--mute);font-size:12px;text-align:center;padding:0 0 40px}.empty{color:var(--mute);padding:40px 28px}
</style></head><body>
<header><div class="brand"><i></i>Gameshelf</div><h1 id="h"></h1><div class="stats" id="st"></div></header>
<div class="bar"><input id="q" placeholder="Search games…"><span id="chips" style="display:flex;gap:6px;flex-wrap:wrap"></span></div>
<div class="grid" id="g"></div><footer id="ft"></footer>
<script>
const D=__DATA__;const $=s=>document.querySelector(s),esc=s=>(s??"").toString().replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let plat=null;$("#h").textContent=D.name==="My"?"My games":D.name+"'s games";
$("#st").innerHTML=`<div><b>${D.stats.games}</b><span>games</span></div><div><b>${D.stats.platforms}</b><span>platforms</span></div>`+(D.stats.hours!=null?`<div><b>${D.stats.hours.toLocaleString()}</b><span>hours played</span></div>`:"");
const counts={};D.games.forEach(g=>counts[g.p]=(counts[g.p]||0)+1);
function chips(){$("#chips").innerHTML=[["","All"],...Object.entries(counts).sort((a,b)=>b[1]-a[1]).map(([p,n])=>[p,`${p} · ${n}`])].map(([p,l])=>`<span class="chip ${(plat||"")===p?"on":""}" data-p="${esc(p)}">${esc(l)}</span>`).join("");
  document.querySelectorAll(".chip").forEach(c=>c.onclick=()=>{plat=c.dataset.p||null;chips();draw()})}
function draw(){const q=$("#q").value.trim().toLowerCase();const list=D.games.filter(g=>(!plat||g.p===plat)&&(!q||g.t.toLowerCase().includes(q)));
  $("#g").innerHTML=list.map(g=>`<div class="card"><div class="poster">${g.c?`<img loading="lazy" src="${esc(g.c)}" alt="" onerror="const d=document.createElement('div');d.className='ph';d.textContent=this.dataset.t;this.replaceWith(d)" data-t="${esc(g.t)}">`:`<div class="ph">${esc(g.t)}</div>`}${g.f?'<span class="fav">★</span>':""}</div>
   <div class="name" title="${esc(g.t)}">${esc(g.t)}</div><div class="sub"><span>${esc(g.p)}${g.y?" · "+g.y:""}</span><span>${g.r?`<span class="stars">${"★".repeat(g.r)}</span>`:g.h?g.h+" h":""}</span></div></div>`).join("")||'<div class="empty">No games match.</div>'}
$("#q").oninput=draw;chips();draw();$("#ft").textContent=`Made with Gameshelf · ${new Date(D.made+"T12:00").toLocaleDateString(undefined,{year:"numeric",month:"long",day:"numeric"})}`;
</script></body></html>"""
