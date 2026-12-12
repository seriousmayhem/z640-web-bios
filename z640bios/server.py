"""The web server: HTTP plumbing and who may call. Standard library only.

It runs as root, because writing BIOS settings needs root, so it is small
and strict about who may talk to it. It has two ways to decide that.

Standalone (the default):

* every request needs the access token (or a session started with it);
* it listens on 127.0.0.1 unless told otherwise;
* requests whose Host header is not this machine are refused, which stops
  DNS-rebinding attacks from a browser on the same network.

Behind a proxy (--behind-proxy), for a parent site that signs people in:

* it listens only on a unix socket, and only the parent's account may
  connect (checked per connection with SO_PEERCRED);
* the parent names the person in X-Forwarded-User; there is no token.

Either way, state-changing requests must be JSON with a custom header and
a matching Origin, which stops cross-site form posts, and a request whose
body was not read closes the connection, so a body can never be taken for
the next request on a pooled connection.
"""

import hmac
import ipaddress
import json
import mimetypes
import os
import secrets
import socket
import socketserver
import ssl
import stat
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__
from .api import Api
from .firmware import ValidationError

STATIC = os.path.join(os.path.dirname(__file__), "static")
MAX_BODY = 2 * 1024 * 1024
SESSION_TTL = 12 * 3600
COOKIE = "z640bios_session"
MAX_FAILED_LOGINS = 10


def load_or_create_token(path):
    try:
        with open(path) as fh:
            token = fh.read().strip()
        if len(token) >= 20:
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o600)
                print(f"{path} was readable by other users; it is now mode 0600", file=sys.stderr)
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
    """The API plus how callers are let in. With proxy_uid set, the server
    trusts X-Forwarded-User from that account's connections and has no token."""

    def __init__(self, fw, state, token=None, allow_hosts=(), allow_reboot=False,
                 cache_seconds=3, proxy_uid=None, secure_cookie=False, frame_ancestors=None):
        self.proxy_uid = proxy_uid
        self.embedded = proxy_uid is not None
        if not self.embedded and not token:
            raise ValueError("a token is needed unless the server is behind a proxy")
        self.api = Api(fw, state, allow_reboot=allow_reboot, cache_seconds=cache_seconds,
                       embedded=self.embedded)
        self.token = token
        self.secure_cookie = secure_cookie
        self.frame_ancestors = frame_ancestors or ("self" if self.embedded else "none")
        self.sessions = {}
        self.lock = threading.Lock()
        self.failed_logins = []
        self.hosts = {"localhost", socket.gethostname().lower(), socket.getfqdn().lower()}
        self.hosts.update(h.lower() for h in allow_hosts)

    # ---- standalone: host check and token --------------------------------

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
        # Check and record under one lock, so parallel wrong tries cannot slip
        # past the limit between the two.
        with self.lock:
            self.failed_logins = [t for t in self.failed_logins if now - t < 300]
            if len(self.failed_logins) >= MAX_FAILED_LOGINS:
                return None, "Too many failed attempts. Wait five minutes."
            ok = hmac.compare_digest(token.encode(), self.token.encode())
            if not ok:
                self.failed_logins.append(now)
        if not ok:
            time.sleep(1)
            return None, "Wrong token."
        sid = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v > now}
            self.sessions[sid] = now + SESSION_TTL
        return sid, None

    def authenticated(self, headers):
        header = headers.get("Authorization", "")
        if header.startswith("Bearer ") and hmac.compare_digest(
                header[7:].strip().encode(), self.token.encode()):
            return True
        sid = _cookie(headers)
        if sid:
            with self.lock:
                return self.sessions.get(sid, 0) > time.time()
        return False

    def logout(self, headers):
        sid = _cookie(headers)
        if sid:
            with self.lock:
                self.sessions.pop(sid, None)


def _cookie(headers):
    for part in headers.get("Cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return None


def forwarded_user(headers):
    """The person the parent site signed in, or None when the header is
    missing, repeated or not plain text."""
    values = headers.get_all("X-Forwarded-User") or []
    if len(values) != 1:
        return None
    try:
        # http.server hands header bytes over as Latin-1; a name is UTF-8.
        user = values[0].encode("latin-1").decode("utf-8")
    except UnicodeError:
        return None
    if not 1 <= len(user) <= 128 or not user.isprintable():
        return None
    return user


class Handler(BaseHTTPRequestHandler):
    server_version = "z640bios/" + __version__
    protocol_version = "HTTP/1.1"
    app = None  # set by make_server
    timeout = 30

    def setup(self):
        super().setup()
        self.peer_uid = None
        if self.request.family == socket.AF_UNIX:
            creds = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                            struct.calcsize("3i"))
            self.peer_uid = struct.unpack("3i", creds)[1]

    def address_string(self):
        if self.peer_uid is not None:
            return f"unix uid {self.peer_uid}"
        return self.client_address[0]

    def log_message(self, fmt, *args):
        if getattr(self.server, "quiet", False):
            return
        super().log_message(fmt, *args)

    # ---- plumbing ---------------------------------------------------------

    def _send(self, code, body, ctype="application/json", extra=None, close=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        # A body left unread would be parsed as the next request.
        close = close or self._body_left != 0
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        frame = self.app.frame_ancestors
        self.send_header("X-Frame-Options", "SAMEORIGIN" if frame == "self" else "DENY")
        # Not no-referrer: under it browsers send "Origin: null" on the page's
        # own POSTs, and the Origin check would refuse them.
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         f"default-src 'self'; frame-ancestors '{frame}'; base-uri 'none'; "
                         "form-action 'self'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if close:
            self.send_header("Connection", "close")  # also sets close_connection
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, code, message, close=False, **more):
        self._send(code, dict(error=message, **more), close=close)

    def _framing(self):
        """Work out the body length, or the error that ends the connection."""
        if self.headers.get_all("Transfer-Encoding"):
            return 400, "Transfer-Encoding is not accepted; send Content-Length"
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            return 400, "More than one Content-Length"
        if not lengths:
            return (411, "Content-Length is required") if self.command == "POST" else None
        text = lengths[0].strip()
        if not text.isdigit():
            return 400, "Bad Content-Length"
        if int(text) > MAX_BODY:
            return 413, "Request body too large"
        self._body_left = int(text)
        return None

    def _json_body(self):
        if self.headers.get("X-Z640-Bios") != "1":
            raise ValidationError("Missing X-Z640-Bios header")
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ValidationError("Body must be application/json")
        origin = self.headers.get("Origin")
        if origin:
            expect = self.headers.get("Host", "")
            if self.app.embedded:
                expect = self.headers.get("X-Forwarded-Host") or expect
            if urlparse(origin).netloc.lower() != expect.strip().lower():
                raise ValidationError("Cross-origin request refused")
        length = self._body_left
        raw = self.rfile.read(length) if length else b""
        self._body_left = length - len(raw)
        if self._body_left:
            self.close_connection = True
            raise ValidationError("The body ended early")
        try:
            data = json.loads(raw or b"{}")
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

    # ---- requests ---------------------------------------------------------

    def do_GET(self):
        self._dispatch()

    do_HEAD = do_GET

    def do_POST(self):
        self._dispatch()

    def _dispatch(self):
        app = self.app
        self._body_left = 0
        bad = self._framing()
        if bad:
            return self._error(*bad, close=True)

        actor = None
        if app.embedded:
            if self.peer_uid != app.proxy_uid:
                return self._error(403, "Only the parent site's account may connect", close=True)
            actor = forwarded_user(self.headers)
            if actor is None:
                return self._error(401, "X-Forwarded-User is missing or not valid")
        elif not app.host_allowed(self.headers.get("Host")):
            return self._error(403, "This host name is not allowed. Start the server with "
                                    "--allow-host NAME to permit it.")

        url = urlparse(self.path)
        path = url.path
        post = self.command == "POST"
        if not post:
            if path == "/":
                return self._static("index.html")
            if path in ("/app.js", "/app.css", "/favicon.svg"):
                return self._static(path[1:])
            if not path.startswith("/api/"):
                return self._error(404, "Not found")
            if path == "/api/session":
                return self._send(200, {
                    "authenticated": app.embedded or app.authenticated(self.headers),
                    "embedded": app.embedded, "actor": actor})

        try:
            if post and path in ("/api/login", "/api/logout"):
                if app.embedded:
                    return self._error(404, "Not found")
                if path == "/api/login":
                    return self._login(self._json_body())
            if not app.embedded and not app.authenticated(self.headers):
                return self._error(401, "Sign in with the access token")
            body = self._json_body() if post else None
            if post and path == "/api/logout":
                app.logout(self.headers)
                return self._send(200, {"ok": True}, extra={
                    "Set-Cookie": f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
        except ValidationError as e:
            return self._error(400, str(e))

        client = "unix" if self.peer_uid is not None else self.client_address[0]
        code, out, ctype, extra = app.api.handle("POST" if post else "GET", path,
                                                 parse_qs(url.query), body, actor, client)
        self._send(code, out, ctype, extra)

    def _login(self, body):
        sid, err = self.app.login(str(body.get("token", "")))
        if err:
            return self._error(401, err)
        secure = ("; Secure" if self.app.secure_cookie
                  or isinstance(self.connection, ssl.SSLSocket) else "")
        self._send(200, {"ok": True}, extra={
            "Set-Cookie": f"{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; "
                          f"Max-Age={SESSION_TTL}{secure}"})


class _UnixServer(ThreadingHTTPServer):
    address_family = socket.AF_UNIX
    daemon_threads = True

    def server_bind(self):
        # HTTPServer.server_bind wants (host, port); a unix socket has a path.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", 0


def _bind_unix(cls, path, handler, owner):
    """Listen on a unix socket only its owner can open. A stale socket from
    an earlier run is removed; any other file in the way is left alone."""
    try:
        if stat.S_ISSOCK(os.lstat(path).st_mode):
            os.unlink(path)
    except FileNotFoundError:
        pass
    old = os.umask(0o177)  # created 0600, with no window where it is wider
    try:
        httpd = cls(path, handler)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    if owner is not None and owner != os.geteuid():
        os.chown(path, owner, -1)
    return httpd


def make_server(app, listen, port=None, certfile=None, keyfile=None, quiet=False,
                socket_owner=None):
    """listen is an address, or unix:PATH for a unix socket (chowned to
    socket_owner, a uid, when given)."""
    handler = type("BoundHandler", (Handler,), {"app": app})
    if listen.startswith("unix:"):
        httpd = _bind_unix(_UnixServer, listen[5:], handler, socket_owner)
    else:
        family = socket.AF_INET6 if ":" in listen else socket.AF_INET
        cls = type("Server", (ThreadingHTTPServer,), {"address_family": family,
                                                      "daemon_threads": True})
        httpd = cls((listen, port), handler)
    httpd.quiet = quiet
    if certfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True,
                                       do_handshake_on_connect=False)
    return httpd
