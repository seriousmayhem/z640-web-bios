"""Applying a batch of changes safely, plus the snapshot and history files."""

import json
import os
import threading
import time

from . import catalog, hpsetup
from .firmware import ValidationError

KEEP_SNAPSHOTS = 200


class Refused(Exception):
    """The batch was not applied. Nothing was written."""

    def __init__(self, message, problems=None, risks=None):
        super().__init__(message)
        self.problems = problems or {}
        self.risks = risks or {}


class State:
    """Snapshots and the change history, kept on the machine itself. These
    files hold the serial number and similar, so the directory is 0700."""

    def __init__(self, directory):
        self.dir = directory
        self.snap_dir = os.path.join(directory, "snapshots")
        self.journal = os.path.join(directory, "history.jsonl")
        os.makedirs(self.snap_dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass

    def snapshot(self, fw, reason):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(self.snap_dir, stamp + ".json")
        n = 1
        while os.path.exists(path):
            n += 1
            path = os.path.join(self.snap_dir, f"{stamp}-{n}.json")
        body = {"taken": time.time(), "reason": reason, "machine": fw.machine(),
                "values": fw.values()}
        _write_private(path, json.dumps(body, indent=1))
        for old in sorted(os.listdir(self.snap_dir))[:-KEEP_SNAPSHOTS]:
            try:
                os.unlink(os.path.join(self.snap_dir, old))
            except OSError:
                pass
        return os.path.basename(path)[:-5]

    def snapshots(self):
        out = []
        for f in sorted(os.listdir(self.snap_dir), reverse=True):
            if f.endswith(".json"):
                try:
                    with open(os.path.join(self.snap_dir, f)) as fh:
                        b = json.load(fh)
                    out.append({"id": f[:-5], "taken": b.get("taken"), "reason": b.get("reason"),
                                "count": len(b.get("values", {}))})
                except (OSError, ValueError):
                    continue
        return out

    def load_snapshot(self, snap_id):
        if not snap_id or any(c not in "0123456789-" for c in snap_id):
            raise ValidationError("Bad snapshot id")
        try:
            with open(os.path.join(self.snap_dir, snap_id + ".json")) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            raise ValidationError("No such snapshot")

    def record(self, entry):
        entry = dict(entry, time=time.time())
        fd = os.open(self.journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(entry) + "\n")

    def history(self, limit=200):
        try:
            with open(self.journal) as fh:
                lines = fh.readlines()[-limit:]
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out


def _write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)


_apply_lock = threading.Lock()


def check(fw, changes):
    """Validate a batch without writing. Returns (plan, problems, risks):
    plan is [(name, value)] for the settings that would really change."""
    plan, problems, risks = [], {}, {}
    has_vga = any(d["vga"] for d in fw.display_adapters())
    for name, value in changes.items():
        try:
            text = fw.validate(name, value)
        except ValidationError as e:
            problems[name] = str(e)
            continue
        if text == fw.current(name):
            continue
        why = catalog.risk(name, text)
        if why and name == "Headless Boot" and has_vga:
            why += " (A VGA adapter is fitted right now, so the next boot is safe.)"
        if why:
            risks[name] = why
        plan.append((name, text))
    return plan, problems, risks


def apply(fw, state, changes, setup_password=None, confirm_risky=False, source="web"):
    """Apply {name: value}. All-or-nothing on validation: if any value is
    invalid, or a risky change is not confirmed, nothing is written."""
    with _apply_lock:
        plan, problems, risks = check(fw, changes)
        if problems:
            raise Refused("Some values are not valid. Nothing was written.", problems=problems)
        if risks and not confirm_risky:
            raise Refused("These changes can lock you out of a headless machine and "
                          "need explicit confirmation. Nothing was written.", risks=risks)
        if not plan:
            return {"results": [], "snapshot": None, "pending_reboot": fw.pending_reboot()}
        if not fw.can_write():
            raise Refused("Not running as root, so BIOS settings cannot be written.")
        snap = state.snapshot(fw, f"before {len(plan)} change(s) from {source}") if state else None
        if setup_password:
            fw.set_credential(setup_password)
            fw.note_credential_given()
        results = []
        for name, value in plan:
            r = fw.write(name, value)
            results.append(r)
            if state:
                state.record({"source": source, "snapshot": snap, **_public(fw, r)})
        return {"results": results, "snapshot": snap, "pending_reboot": fw.pending_reboot()}


def _public(fw, result):
    """History entries keep sensitive values out of the log."""
    r = dict(result)
    if catalog.is_sensitive(r["name"]):
        for key in ("old", "new", "readback"):
            if key in r:
                r[key] = "(hidden)"
    return r


def _compare(fw, wanted, unknown):
    """wanted: [(setting dict, value)]. Sorts them into what would change,
    what already matches and what cannot be changed. Writes nothing."""
    changes, same, readonly = [], 0, []
    for s, value in wanted:
        if value == s["value"]:
            same += 1
        elif s["readonly"]:
            readonly.append(s["name"])
        else:
            entry = {"name": s["name"], "current": s["value"], "new": value}
            try:
                entry["new"] = fw.validate(s["name"], value)
            except ValidationError as e:
                entry["error"] = str(e)
            why = catalog.risk(s["name"], entry["new"])
            if why:
                entry["risk"] = why
            if entry["new"] == s["value"]:
                same += 1
            else:
                changes.append(entry)
    return {"changes": changes, "unchanged": same, "unknown": unknown,
            "readonly_differs": readonly}


def import_plan(fw, data):
    """Compare an HPSETUP file with the machine. Writes nothing."""
    wanted, unknown = hpsetup.to_changes(hpsetup.parse(data), fw.settings())
    return _compare(fw, wanted, unknown)


def values_plan(fw, values, settings=None):
    """Compare {name: value}, such as a preset, with the machine. Writes nothing."""
    by_name = {s["name"]: s for s in (settings or fw.settings())}
    wanted = [(by_name[n], v) for n, v in values.items() if n in by_name]
    return _compare(fw, wanted, [n for n in values if n not in by_name])


def snapshot_diff(fw, state, snap_id):
    """What it would take to go back to a snapshot."""
    snap = state.load_snapshot(snap_id)
    meta = fw.meta()
    changes = []
    for name, old in snap.get("values", {}).items():
        m = meta.get(name)
        if m is None or m["readonly"]:
            continue
        now = fw.current(name)
        if now != old:
            changes.append({"name": name, "current": now, "new": old})
    return {"id": snap_id, "taken": snap.get("taken"), "changes": changes}
