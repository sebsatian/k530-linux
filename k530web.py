#!/usr/bin/env python3
"""Local web interface for the Redragon K530, built on k530ctl.

Start it with `./k530 web`. It opens the keyboard's hidraw node as root, then drops
to the user who ran sudo, and serves a page on 127.0.0.1 only.

Why it is safe to leave running:
  * it listens on 127.0.0.1 and checks the Host and Origin headers, so a web page on
    the internet cannot reach it, not even through DNS rebinding;
  * every request needs a random token that is printed once at startup;
  * POST bodies must be application/json, which a cross-site form cannot send;
  * all writes go through the same pipeline as the command line (backup, read-back,
    rollback), one at a time.
"""
import argparse
import contextlib
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import k530ctl as k
import protocol as p

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_PATH = os.path.join(HERE, "web", "index.html")
BACKUP_NAME = re.compile(r"^k530-[A-Za-z0-9_.-]+\.json$")
MAX_BODY = 4096
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'")


class Api:
    """Everything the page can ask for. One lock: the keyboard handles one request at a time."""

    def __init__(self, link):
        self.link = link
        self.lock = threading.Lock()

    # -- reads
    def state(self):
        with self.lock:
            dev = k.Device(self.link)
            st = dev.struct()
            profiles = []
            for prof in k.PROFILES:
                blk = dev.read_config(prof)
                cfg = p.decode_config(blk)
                speed = cfg["speed_stored"]
                profiles.append({
                    "profile": prof,
                    "effect": cfg["effect"],
                    "effect_name": k.effect_name(cfg["effect"]),
                    "brightness": cfg["brightness"],
                    "speed": k.LEVEL_MAX - speed if speed <= k.LEVEL_MAX else None,
                    "color": "#%02x%02x%02x" % cfg["color"],
                    "color_flag": blk[p.CFG_CUSTOM_COLOR],
                    "raw": blk.hex(" "),
                })
        return {
            "usb_id": f"{st[4] | st[5] << 8:04x}:{st[6] | st[7] << 8:04x}",
            "active_profile": st[10],
            "profiles": profiles,
            "effects": [{"n": n, "slug": s, "name": nm, "tested": n in p.EFFECTS_WRITE_ONLY_0,
                         "supported": n != 20} for n, (s, nm) in k.EFFECTS.items()],
            "level_max": k.LEVEL_MAX,
            "options": {"keys": sorted(k.HID_BY_NAME), "media": sorted(k.CONSUMER),
                        "modifiers": sorted(v.lower() for v in p.MODIFIER_BITS.values())},
            "backups": self.backups(),
        }

    def keymap(self, profile):
        with self.lock:
            page = k.Device(self.link).read_keymap(profile)
        slots = []
        for i in range(p.KEY_SLOTS):
            e = page[i * 3:i * 3 + 3]
            if e == b"\0\0\0":
                continue
            slots.append({"idx": i, "row": i // 21, "col": i % 21, "hex": e.hex(" "),
                          "text": k.entry_text(e), "kind": p.decode_entry(e)[0]})
        return {"profile": profile, "slots": slots}

    @staticmethod
    def backups():
        try:
            names = [n for n in os.listdir(k.BACKUP_DIR) if BACKUP_NAME.match(n)]
        except FileNotFoundError:
            return []
        return sorted(names, reverse=True)[:40]

    # -- writes (through the command-line commands)
    def run(self, fn, **fields):
        ns = types.SimpleNamespace(**fields)
        out, ok = io.StringIO(), True
        with self.lock, contextlib.redirect_stdout(out):
            try:
                fn(ns, k.Device(self.link, apply=getattr(ns, "apply", False)))
            except SystemExit as e:
                if e.code not in (None, 0):
                    ok = False
                    if isinstance(e.code, str):
                        print(e.code)
            except Exception as e:  # device errors, unexpected replies
                ok = False
                print(f"error: {e}")
        return {"ok": ok, "log": out.getvalue()}

    def write(self, name, body):
        """Validate the request body and run the matching command."""
        common = {"apply": True, "experimental": body.get("experimental") is True,
                  "profile": opt_profile(body.get("profile")),
                  "try_seconds": opt_seconds(body.get("try_seconds"))}
        if name == "effect":
            n = body.get("effect")
            if n not in k.EFFECTS:
                raise BadRequest("unknown effect")
            return self.run(k.cmd_effect, number=n, **common)
        if name in ("brightness", "speed"):
            level = body.get("level")
            if not isinstance(level, int) or isinstance(level, bool) \
                    or not 0 <= level <= k.LEVEL_MAX:
                raise BadRequest(f"level must be an integer 0..{k.LEVEL_MAX}")
            fn = k.cmd_brightness if name == "brightness" else k.cmd_speed
            return self.run(fn, level=level, **common)
        if name == "color":
            m = re.fullmatch(r"#([0-9a-fA-F]{6})", str(body.get("color", "")))
            if not m:
                raise BadRequest("color must look like #rrggbb")
            r, g, b = (int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4))
            return self.run(k.cmd_color, r=r, g=g, b=b, **common)
        if name == "profile":
            n = body.get("number")
            if n not in k.PROFILES:
                raise BadRequest("profile must be 0, 1 or 2")
            return self.run(k.cmd_profile, number=n, **common)
        if name == "map":
            target, action = str(body.get("target", "")), str(body.get("action", ""))
            if not target or not action:
                raise BadRequest("target and action are required")
            return self.run(k.cmd_map, target=target, action=action, force=False, **common)
        if name == "backup":
            return self.run(k.cmd_backup, file=None, apply=True)
        if name == "restore":
            fname = str(body.get("file", ""))
            if not BACKUP_NAME.match(fname) or not os.path.exists(os.path.join(k.BACKUP_DIR, fname)):
                raise BadRequest("unknown backup file")
            return self.run(k.cmd_restore, file=os.path.join(k.BACKUP_DIR, fname), **common)
        raise BadRequest("unknown operation")


class BadRequest(Exception):
    pass


def opt_profile(v):
    if v is None:
        return None
    if v not in k.PROFILES or isinstance(v, bool):
        raise BadRequest("profile must be 0, 1 or 2")
    return v


def opt_seconds(v):
    if v in (None, 0):
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 60:
        raise BadRequest("try_seconds must be between 0 and 60")
    return float(v)


def make_handler(api, token, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "k530web"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(data)

        def _guard(self, query):
            """Host, Origin and token checks. Returns True when the request may go on."""
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(403, {"error": "bad host"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin not in allowed_origins:
                self._send(403, {"error": "bad origin"})
                return False
            given = self.headers.get("X-K530-Token") or query.get("t", [""])[0]
            if not secrets.compare_digest(given, token):
                self._send(403, {"error": "missing or wrong token"})
                return False
            return True

        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._guard(query):
                return
            try:
                if url.path == "/":
                    with open(PAGE_PATH, "rb") as f:
                        return self._send(200, f.read(), "text/html")
                if url.path == "/api/state":
                    return self._send(200, api.state())
                if url.path == "/api/keymap":
                    prof = int(query.get("profile", ["0"])[0])
                    if prof not in k.PROFILES:
                        raise BadRequest("profile must be 0, 1 or 2")
                    return self._send(200, api.keymap(prof))
                if url.path == "/api/backups":
                    return self._send(200, {"backups": api.backups()})
                self._send(404, {"error": "not found"})
            except BadRequest as e:
                self._send(400, {"error": str(e)})
            except ValueError:
                self._send(400, {"error": "bad parameter"})
            except Exception as e:
                self._send(500, {"error": f"device error: {e}"})

        def do_POST(self):
            url = urlparse(self.path)
            if not self._guard({}):
                return
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "content type must be application/json"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= MAX_BODY:
                    return self._send(413, {"error": "body too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise BadRequest("body must be a JSON object")
                if not url.path.startswith("/api/"):
                    return self._send(404, {"error": "not found"})
                self._send(200, api.write(url.path[len("/api/"):], body))
            except (BadRequest, json.JSONDecodeError, ValueError) as e:
                self._send(400, {"error": str(e) or "bad request"})
            except Exception as e:
                self._send(500, {"error": f"device error: {e}"})

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True


def make_server(link, token, port=8530, tries=10):
    """Bind 127.0.0.1 (port 0 = let the OS choose) and attach the handler."""
    api = Api(link)
    last = None
    for candidate in ([0] if port == 0 else range(port, port + tries)):
        try:
            httpd = Server(("127.0.0.1", candidate), BaseHTTPRequestHandler)
        except OSError as e:
            last = e
            continue
        real = httpd.server_address[1]
        httpd.RequestHandlerClass = make_handler(api, token, real)  # needs the real port
        return httpd, api, real
    raise SystemExit(f"could not bind a port near {port}: {last}")


def drop_privileges():
    if os.geteuid() != 0:
        return
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if not (uid and gid):
        print("warning: running as root without sudo; the server keeps root rights")
        return
    os.setgroups([])
    os.setgid(int(gid))
    os.setuid(int(uid))


def serve(port=8530, device=None, open_browser=True):
    from read_config import find_config_node
    path = device or find_config_node()
    if not path:
        raise SystemExit("K530 config interface (0c45:5004) not found; use a data USB cable")
    try:
        link = k.HidLink(path)  # opened as root, kept after dropping privileges
    except PermissionError:
        raise SystemExit("permission denied: start it with ./k530 web")
    drop_privileges()
    token = secrets.token_urlsafe(24)
    httpd, _, real = make_server(link, token, port)
    url = f"http://127.0.0.1:{real}/?t={token}"
    print("k530 web interface running (Ctrl-C to stop)")
    print(f"open this address in your browser:\n\n  {url}\n")
    if open_browser:
        try:
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8530)
    ap.add_argument("--device")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    serve(a.port, a.device, not a.no_browser)


if __name__ == "__main__":
    main()
