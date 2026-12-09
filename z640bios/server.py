"""The web server. Standard library only.

It runs as root, because writing BIOS settings needs root, so it is small
and strict about who may talk to it:

* every request needs the access token (or a session started with it);
* it listens on 127.0.0.1 unless told otherwise;
* requests whose Host header is not this machine are refused, which stops
  DNS-rebinding attacks from a browser on the same network;
* state-changing requests must be JSON with a custom header and a matching
  Origin, which stops cross-site form posts.
"""

import hmac
import ipaddress
import json
import mimetypes
import os
import secrets
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__, catalog, core, hpsetup, presets
from .firmware import FirmwareError, ValidationError

STATIC = os.path.join(os.path.dirname(__file__), "static")
MAX_BODY = 2 * 1024 * 1024
SESSION_TTL = 12 * 3600
COOKIE = "z640bios_session"


def load_or_create_token(path):
    try:
        with open(path) as fh:
            token = fh.read().strip()
        if len(token) >= 20:
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token + "\n")
    return token


class App:
    def __init__(self, fw, state, token, allow_hosts=(), allow_reboot=False, cache_seconds=3):
        self.fw = fw
        self.state = state
        self.token = token
        self.allow_reboot = allow_reboot
        self.sessions = {}
        self.lock = threading.Lock()
        self.failed_logins = []
        self.presets = presets.Presets(state.dir)
        self.hosts = {"localhost", socket.gethostname().lower(), socket.getfqdn().lower()}
        self.hosts.update(h.lower() for h in allow_hosts)
        self.cache_seconds = cache_seconds
        self._cache = (0, None)

    # ---- access control --------------------------------------------------

    def host_allowed(self, host_header):
        host = (host_header or "").strip().lower()
        if host.startswith("["):
            host = host[1:].split("]")[0]
        elif host.count(":") == 1:
            host = host.rsplit(":", 1)[0]
        if not host:
            return False
        try:
            ipaddress.ip_address(host)
            return True  # an address, not a name an attacker can re-point
        except ValueError:
            return host in self.hosts

    def login(self, token):
        now = time.time()
        with self.lock:
            self.failed_logins = [t for t in self.failed_logins if now - t < 300]
            if len(self.failed_logins) >= 10:
                return None, "Too many failed attempts. Wait five minutes."
        if not hmac.compare_digest(token.encode(), self.token.encode()):
            with self.lock:
                self.failed_logins.append(now)
            time.sleep(1)
            return None, "Wrong token."
        sid = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v > now}
            self.sessions[sid] = now + SESSION_TTL
        return sid, None

    def authenticated(self, handler):
        header = handler.headers.get("Authorization", "")
        if header.startswith("Bearer ") and hmac.compare_digest(
                header[7:].strip().encode(), self.token.encode()):
            return True
        for part in handler.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                with self.lock:
                    return self.sessions.get(v, 0) > time.time()
        return False

    def logout(self, handler):
        for part in handler.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                with self.lock:
                    self.sessions.pop(v, None)

    # ---- data -------------------------------------------------------------

    def settings(self, fresh=False):
        with self.lock:
            stamp, data = self._cache
            if data is not None and not fresh and time.time() - stamp < self.cache_seconds:
                return data
        data = self.fw.settings()
        with self.lock:
            self._cache = (time.time(), data)
        return data

    def invalidate(self):
        with self.lock:
            self._cache = (0, None)

    def _changed_since_boot(self):
        """Names written through this tool since the machine started. The driver's
        own pending_reboot flag only covers a few settings, so this is the
        better reminder that a reboot is still owed."""
        try:
            with open("/proc/uptime") as fh:
                booted = time.time() - float(fh.read().split()[0])
        except (OSError, ValueError):
            return []
        names = []
        for e in self.state.history(limit=500):
            if e.get("time", 0) < booted or e.get("name") == "(reboot)":
                break
            if e.get("ok") and e["name"] not in names:
                names.append(e["name"])
        return names

    def preset_view(self):
        """Every preset with what applying it would change right now."""
        settings = self.settings()
        return {"presets": [dict(p, plan=core.values_plan(self.fw, p["values"], settings))
                            for p in self.presets.all()]}

    def view(self, fresh=False):
        settings = self.settings(fresh)
        cats = [c for c in catalog.CATEGORY_ORDER if any(s["category"] == c for s in settings)]
        adapters = self.fw.display_adapters()
        return {
            "version": __version__,
            "hostname": socket.gethostname(),
            "machine": self.fw.machine(),
            "pending_reboot": self.fw.pending_reboot(),
            "changed_since_boot": self._changed_since_boot(),
            "auth": self.fw.auth(),
            "can_write": self.fw.can_write(),
            "allow_reboot": self.allow_reboot,
            "display_adapters": adapters,
            "has_vga": any(a["vga"] for a in adapters),
            "categories": cats,
            "settings": settings,
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "z640bios/" + __version__
    protocol_version = "HTTP/1.1"
    app = None  # set by make_server
    timeout = 30

    def log_message(self, fmt, *args):
        if getattr(self.server, "quiet", False):
            return
        super().log_message(fmt, *args)

    # ---- plumbing ---------------------------------------------------------

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, code, message, **more):
        self._send(code, dict(error=message, **more))

    def _json_body(self):
        if self.headers.get("X-Z640-Bios") != "1":
            raise ValidationError("Missing X-Z640-Bios header")
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ValidationError("Body must be application/json")
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc.lower() != self.headers.get("Host", "").lower():
            raise ValidationError("Cross-origin request refused")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValidationError("Bad Content-Length")
        if length < 0 or length > MAX_BODY:
            raise ValidationError("Request body too large")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise ValidationError("Body is not valid JSON")
        if not isinstance(data, dict):
            raise ValidationError("Body must be a JSON object")
        return data

    def _static(self, name):
        path = os.path.join(STATIC, name)
        if os.path.dirname(os.path.abspath(path)) != os.path.abspath(STATIC) or not os.path.isfile(path):
            return self._error(404, "Not found")
        with open(path, "rb") as fh:
            body = fh.read()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, body, ctype)

    # ---- routes -----------------------------------------------------------

    def do_GET(self):
        app = self.app
        if not app.host_allowed(self.headers.get("Host")):
            return self._error(403, "This host name is not allowed. Start the server with "
                                    "--allow-host NAME to permit it.")
        url = urlparse(self.path)
        path = url.path
        if path == "/":
            return self._static("index.html")
        if path in ("/app.js", "/app.css", "/favicon.svg"):
            return self._static(path[1:])
        if not path.startswith("/api/"):
            return self._error(404, "Not found")
        if path == "/api/session":
            return self._send(200, {"authenticated": app.authenticated(self)})
        if not app.authenticated(self):
            return self._error(401, "Sign in with the access token")
        q = parse_qs(url.query)
        try:
            if path == "/api/state":
                return self._send(200, app.view(fresh=q.get("fresh") == ["1"]))
            if path == "/api/export":
                fmt = "utf16" if q.get("format", ["utf16"])[0] == "utf16" else "ascii"
                text = hpsetup.dump(app.settings(fresh=True),
                                    redact=q.get("redact") == ["1"],
                                    include_readonly=q.get("readonly") == ["1"])
                return self._send(200, hpsetup.encode(text, fmt), "application/octet-stream",
                                  {"Content-Disposition": 'attachment; filename="HPSETUP.TXT"'})
            if path == "/api/history":
                return self._send(200, {"history": app.state.history(),
                                        "snapshots": app.state.snapshots()})
            if path == "/api/presets":
                return self._send(200, app.preset_view())
            if path == "/api/preset-export":
                preset = app.presets.get(q.get("id", [""])[0])
                fmt = "utf16" if q.get("format", ["utf16"])[0] == "utf16" else "ascii"
                text = hpsetup.dump(presets.as_settings(app.fw, preset))
                return self._send(200, hpsetup.encode(text, fmt), "application/octet-stream", {
                    "Content-Disposition": f'attachment; filename="{preset["id"]}.HPSETUP.TXT"'})
            if path == "/api/snapshot":
                return self._send(200, core.snapshot_diff(app.fw, app.state, q.get("id", [""])[0]))
        except (FirmwareError, OSError) as e:
            return self._error(400, str(e))
        self._error(404, "Not found")

    do_HEAD = do_GET

    def do_POST(self):
        app = self.app
        if not app.host_allowed(self.headers.get("Host")):
            return self._error(403, "This host name is not allowed")
        path = urlparse(self.path).path
        try:
            body = self._json_body()
            if path == "/api/login":
                sid, err = app.login(str(body.get("token", "")))
                if err:
                    return self._error(401, err)
                secure = "; Secure" if isinstance(self.connection, ssl.SSLSocket) else ""
                return self._send(200, {"ok": True}, extra={
                    "Set-Cookie": f"{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; "
                                  f"Max-Age={SESSION_TTL}{secure}"})
            if not app.authenticated(self):
                return self._error(401, "Sign in with the access token")
            if path == "/api/logout":
                app.logout(self)
                return self._send(200, {"ok": True}, extra={
                    "Set-Cookie": f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
            if path == "/api/check":
                changes = _changes(body)
                plan, problems, risks = core.check(app.fw, changes)
                return self._send(200, {"plan": [{"name": n, "new": v, "current": app.fw.current(n)}
                                                 for n, v in plan],
                                        "problems": problems, "risks": risks})
            if path == "/api/apply":
                password = body.get("setup_password") or None
                if password is not None and not isinstance(password, str):
                    raise ValidationError("setup_password must be text")
                try:
                    out = core.apply(app.fw, app.state, _changes(body), setup_password=password,
                                     confirm_risky=body.get("confirm_risky") is True,
                                     source=f"web {self.client_address[0]}")
                except core.Refused as e:
                    return self._error(409, str(e), problems=e.problems, risks=e.risks)
                finally:
                    app.invalidate()
                return self._send(200, out)
            if path == "/api/import":
                text = body.get("text")
                if not isinstance(text, str):
                    raise ValidationError("'text' must hold the file's contents")
                return self._send(200, core.import_plan(app.fw, text))
            if path == "/api/presets":
                pid = app.presets.save(app.fw, body.get("name", ""), body.get("values"),
                                       description=body.get("description", ""),
                                       replace=body.get("replace") is True)
                return self._send(200, {"ok": True, "id": pid})
            if path == "/api/presets/delete":
                app.presets.delete(str(body.get("id", "")))
                return self._send(200, {"ok": True})
            if path == "/api/reboot":
                if not app.allow_reboot:
                    return self._error(403, "Reboot from the web page is off. Start the server "
                                            "with --allow-reboot, or run 'sudo systemctl reboot'.")
                if body.get("confirm") != "reboot":
                    raise ValidationError('Send {"confirm": "reboot"}')
                app.state.record({"source": f"web {self.client_address[0]}", "name": "(reboot)",
                                  "ok": True})
                self._send(200, {"ok": True})
                threading.Timer(1.0, lambda: subprocess.run(["systemctl", "reboot"])).start()
                return
        except ValidationError as e:
            return self._error(400, str(e))
        except (FirmwareError, OSError) as e:
            return self._error(500, str(e))
        self._error(404, "Not found")


def _changes(body):
    changes = body.get("changes")
    if not isinstance(changes, dict) or not changes:
        raise ValidationError("'changes' must be an object of setting name to value")
    if len(changes) > 500:
        raise ValidationError("Too many changes")
    for k, v in changes.items():
        if not isinstance(v, (str, int, list)) or isinstance(v, bool):
            raise ValidationError(f"Bad value for {k}")
    return changes


def make_server(app, host, port, certfile=None, keyfile=None, quiet=False):
    handler = type("BoundHandler", (Handler,), {"app": app})
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    cls = type("Server", (ThreadingHTTPServer,), {"address_family": family, "daemon_threads": True})
    httpd = cls((host, port), handler)
    httpd.quiet = quiet
    if certfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True,
                                       do_handshake_on_connect=False)
    return httpd
