"""What the HTTP API does, apart from who may call it. The server in
server.py authenticates a request and hands it here as plain values, so
the two ways of signing in (token, proxy) share one set of routes."""

import socket
import subprocess
import sys
import threading
import time

from . import __version__, catalog, core, hpsetup, presets
from .firmware import FirmwareError, ValidationError


class Api:
    def __init__(self, fw, state, allow_reboot=False, cache_seconds=3, embedded=False):
        self.fw = fw
        self.state = state
        self.allow_reboot = allow_reboot
        self.embedded = embedded
        self.presets = presets.Presets(state.dir)
        self.cache_seconds = cache_seconds
        self.lock = threading.Lock()
        self._cache = (0, None)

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

    def _since_boot(self):
        """Successful writes through this tool since the machine started, newest
        first. The driver's own pending_reboot flag only covers a few settings,
        so this is the better reminder that a reboot is still owed."""
        try:
            with open("/proc/uptime") as fh:
                booted = time.time() - float(fh.read().split()[0])
        except (OSError, ValueError):
            return []
        out = []
        for e in self.state.history(limit=500):
            if e.get("time", 0) < booted or e.get("name") == "(reboot)":
                break
            if e.get("ok"):
                out.append(e)
        return out

    def preset_view(self):
        """Every preset with what applying it would change right now."""
        settings = self.settings()
        return {"presets": [dict(p, plan=core.values_plan(self.fw, p["values"], settings))
                            for p in self.presets.all()]}

    def view(self, actor=None, fresh=False):
        settings = []
        for s in self.settings(fresh):
            level = catalog.worst_level(s)
            settings.append(dict(s, risky=level is not None, risk_level=level))
        cats = [c for c in catalog.CATEGORY_ORDER if any(s["category"] == c for s in settings)]
        adapters = self.fw.display_adapters()
        written = self._since_boot()
        changed = []
        for e in written:
            if e["name"] not in changed:
                changed.append(e["name"])
        return {
            "version": __version__,
            "hostname": socket.gethostname(),
            "machine": self.fw.machine(),
            "embedded": self.embedded,
            "actor": actor,
            "pending_reboot": self.fw.pending_reboot(),
            "changed_since_boot": changed,
            "pending": [{k: e.get(k) for k in ("name", "old", "new", "time", "source")}
                        for e in written],
            "auth": self.fw.auth(),
            "can_write": self.fw.can_write(),
            "allow_reboot": self.allow_reboot,
            "display_adapters": adapters,
            "has_vga": any(a["vga"] for a in adapters),
            "categories": cats,
            "settings": settings,
        }

    # ---- routes -----------------------------------------------------------

    def handle(self, method, path, query, body, actor=None, client=""):
        """One request, already authenticated. query is parse_qs output, body the
        parsed JSON object of a POST. Returns (status, body, content type, headers).
        actor is who the parent site says is calling (proxy mode); client names
        the connection otherwise."""
        source = f"web {actor or client}".strip()
        try:
            if method == "GET":
                return self._get(path, query, actor)
            return self._post(path, body, actor, source)
        except ValidationError as e:
            return _error(400, str(e))
        except FirmwareError as e:
            return _error(400 if method == "GET" else 500, str(e))
        except OSError as e:
            # The detail can name files on this machine; keep it in the log.
            print(f"z640bios: {method} {path}: {e}", file=sys.stderr)
            return _error(500, "The server could not read or write one of its files. "
                               "Its log has the detail.")

    def _get(self, path, q, actor):
        if path == "/api/state":
            return _ok(self.view(actor, fresh=q.get("fresh") == ["1"]))
        if path == "/api/export":
            fmt = "utf16" if q.get("format", ["utf16"])[0] == "utf16" else "ascii"
            text = hpsetup.dump(self.settings(fresh=True),
                                redact=q.get("redact") == ["1"],
                                include_readonly=q.get("readonly") == ["1"])
            return (200, hpsetup.encode(text, fmt), "application/octet-stream",
                    {"Content-Disposition": 'attachment; filename="HPSETUP.TXT"'})
        if path == "/api/history":
            return _ok({"history": self.state.history(), "snapshots": self.state.snapshots()})
        if path == "/api/presets":
            return _ok(self.preset_view())
        if path == "/api/preset-export":
            preset = self.presets.get(q.get("id", [""])[0])
            fmt = "utf16" if q.get("format", ["utf16"])[0] == "utf16" else "ascii"
            text = hpsetup.dump(presets.as_settings(self.fw, preset))
            return (200, hpsetup.encode(text, fmt), "application/octet-stream", {
                "Content-Disposition": f'attachment; filename="{preset["id"]}.HPSETUP.TXT"'})
        if path == "/api/snapshot":
            return _ok(core.snapshot_diff(self.fw, self.state, q.get("id", [""])[0]))
        return _error(404, "Not found")

    def _post(self, path, body, actor, source):
        if path == "/api/check":
            plan, problems, risks = core.check(self.fw, _changes(body))
            return _ok({"plan": [{"name": n, "new": v, "current": self.fw.current(n)}
                                 for n, v in plan],
                        "problems": problems, "risks": risks,
                        "critical": core.critical(plan)})
        if path == "/api/apply":
            password = body.get("setup_password") or None
            if password is not None and not isinstance(password, str):
                raise ValidationError("setup_password must be text")
            confirmed = body.get("confirm_risky", [])
            if confirmed is None:
                confirmed = []
            if not isinstance(confirmed, list) or not all(isinstance(n, str) for n in confirmed):
                raise ValidationError("confirm_risky must be a list of the setting names "
                                      "whose warnings were shown")
            try:
                out = core.apply(self.fw, self.state, _changes(body), setup_password=password,
                                 confirm_risky=confirmed, source=source, actor=actor)
            except core.Refused as e:
                return _error(409, str(e), problems=e.problems, risks=e.risks,
                              critical=e.critical)
            finally:
                self.invalidate()
            return _ok(out)
        if path == "/api/import":
            text = body.get("text")
            if not isinstance(text, str):
                raise ValidationError("'text' must hold the file's contents")
            return _ok(core.import_plan(self.fw, text))
        if path == "/api/presets":
            pid = self.presets.save(self.fw, body.get("name", ""), body.get("values"),
                                    description=body.get("description", ""),
                                    replace=body.get("replace") is True)
            return _ok({"ok": True, "id": pid})
        if path == "/api/presets/delete":
            self.presets.delete(str(body.get("id", "")))
            return _ok({"ok": True})
        if path == "/api/reboot":
            if not self.allow_reboot:
                return _error(403, "Reboot from the web page is off. Start the server "
                                   "with --allow-reboot, or run 'sudo systemctl reboot'.")
            if body.get("confirm") != "reboot":
                raise ValidationError('Send {"confirm": "reboot"}')
            entry = {"source": source, "name": "(reboot)", "ok": True}
            if actor:
                entry["actor"] = actor
            self.state.record(entry)
            # The delay lets the answer reach the browser first.
            threading.Timer(1.0, lambda: subprocess.run(["systemctl", "reboot"])).start()
            return _ok({"ok": True})
        return _error(404, "Not found")


def _ok(body):
    return 200, body, "application/json", {}


def _error(code, message, **more):
    return code, dict(error=message, **more), "application/json", {}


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
