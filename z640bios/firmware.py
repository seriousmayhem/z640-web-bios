"""Read and write BIOS settings through the kernel's firmware-attributes
interface (/sys/class/firmware-attributes/hp-bioscfg).

No HP tool and no out-of-tree module is involved: the hp-bioscfg driver has
been in mainline Linux since 6.6. Reading works for any user. Writing needs
root.
"""

import errno
import glob
import os
import re
import stat
import subprocess
import threading
import time

from . import catalog, helptext

SYSFS_CLASS = "/sys/class/firmware-attributes"
ENV_ROOT = "Z640BIOS_SYSFS"

# Sent as the "current password" when the firmware has no Setup Password but
# still refuses a bare write. See README, "The 0x4 refusal".
PLACEHOLDER_CREDENTIAL = "no-password-set"


class FirmwareError(Exception):
    pass


class ValidationError(FirmwareError):
    pass


def find_root(explicit=None):
    """Directory holding 'attributes' and 'authentication'."""
    root = explicit or os.environ.get(ENV_ROOT)
    if root:
        if not os.path.isdir(os.path.join(root, "attributes")):
            raise FirmwareError(f"{root} has no 'attributes' directory")
        return root
    preferred = os.path.join(SYSFS_CLASS, "hp-bioscfg")
    if os.path.isdir(os.path.join(preferred, "attributes")):
        return preferred
    raise FirmwareError(
        "The hp-bioscfg firmware-attributes interface was not found at "
        f"{preferred}. It needs Linux 6.6 or newer on an HP business machine; "
        "try 'sudo modprobe hp-bioscfg'."
    )


def _read(path, default=None):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().rstrip("\n")
    except OSError:
        return default


def _split(value, sep=";"):
    return [v for v in (value or "").split(sep) if v != ""]


def _decode_elements(raw):
    """The driver prints ordered-list elements either as text or as a run of
    hex bytes ("0x48 0x44 ...") holding a comma-separated list."""
    raw = (raw or "").strip()
    if not raw:
        return []
    tokens = raw.replace(";", " ").split()
    if tokens and all(re.fullmatch(r"0x[0-9A-Fa-f]{1,2}", t) for t in tokens):
        text = bytes(int(t, 16) for t in tokens).decode("utf-8", "replace").rstrip("\x00")
        return _split(text, ",")
    return _split(raw.replace(",", ";"))


class Firmware:
    def __init__(self, root=None, pci_root="/sys/bus/pci/devices", dmi_root="/sys/class/dmi/id"):
        self.root = find_root(root)
        self.attr_dir = os.path.join(self.root, "attributes")
        self.auth_dir = os.path.join(self.root, "authentication")
        self.pci_root = pci_root
        self.dmi_root = dmi_root
        self.is_real_sysfs = os.path.realpath(self.root).startswith("/sys/")
        self._meta = None
        self._lock = threading.RLock()

    # ---- reading -------------------------------------------------------

    def _load_meta(self):
        meta = {}
        for name in sorted(os.listdir(self.attr_dir)):
            d = os.path.join(self.attr_dir, name)
            kind = _read(os.path.join(d, "type"))
            if not os.path.isdir(d) or kind is None:
                continue  # pending_reboot, Sure_Start and other non-settings
            cv = os.path.join(d, "current_value")
            try:
                readonly = not (os.stat(cv).st_mode & stat.S_IWUSR)
            except OSError:
                continue
            m = {
                "name": name,
                "label": name.replace("!", "/"),  # the driver cannot put "/" in a file name
                "type": kind,
                "readonly": readonly,
                "sensitive": catalog.is_sensitive(name),
                "note": catalog.NOTES.get(name),
                "help": helptext.explain(name),
            }
            if kind == "enumeration":
                m["possible_values"] = _split(_read(os.path.join(d, "possible_values")))
            elif kind == "integer":
                for key in ("lower_bound", "upper_bound", "scalar_increment"):
                    v = _read(os.path.join(d, key))
                    m[key] = int(v) if v is not None and re.fullmatch(r"-?\d+", v) else None
            elif kind == "string":
                for key in ("min_length", "max_length"):
                    v = _read(os.path.join(d, key))
                    m[key] = int(v) if v is not None and v.isdigit() else None
            elif kind == "ordered-list":
                m["elements"] = _decode_elements(_read(os.path.join(d, "elements")))
            m["category"] = catalog.category(name, readonly and kind != "ordered-list")
            meta[name] = m
        return meta

    def meta(self):
        with self._lock:
            if self._meta is None:
                self._meta = self._load_meta()
            return self._meta

    def current(self, name):
        if name not in self.meta():
            raise ValidationError(f"Unknown setting: {name}")
        return _read(os.path.join(self.attr_dir, name, "current_value"), "")

    def settings(self):
        """Every setting with its current value. One firmware call per setting,
        so this takes a second or two on real hardware."""
        out = []
        for name, m in self.meta().items():
            s = dict(m)
            s["value"] = self.current(name)
            if m["type"] == "ordered-list":
                s["items"] = _split(s["value"])
                # "<no legacy boot options available>" and the like
                if s["value"].startswith("<") or not (m["elements"] or s["items"]):
                    s["readonly"] = True
            out.append(s)
        return out

    def values(self):
        return {name: self.current(name) for name in self.meta()}

    def pending_reboot(self):
        return _read(os.path.join(self.attr_dir, "pending_reboot"), "0").strip() == "1"

    def auth(self):
        d = os.path.join(self.auth_dir, "Setup Password")

        def num(key, default):
            v = _read(os.path.join(d, key))
            return int(v) if v and v.isdigit() else default

        return {
            "available": os.path.isdir(d),
            "setup_password_set": _read(os.path.join(d, "is_enabled"), "0").strip() == "1",
            "min_length": num("min_password_length", 4),
            "max_length": num("max_password_length", 32),
        }

    def machine(self):
        meta = self.meta()

        def attr(name):
            return self.current(name) if name in meta else None

        return {
            "product": attr("Product Name") or _read(os.path.join(self.dmi_root, "product_name"), ""),
            "bios": attr("System BIOS Version") or _read(os.path.join(self.dmi_root, "bios_version"), ""),
            "board": attr("System Board ID") or _read(os.path.join(self.dmi_root, "board_name"), ""),
        }

    def display_adapters(self):
        """PCI display-class devices. A VGA controller (class 0x0300) can show
        the BIOS screen; a '3D controller' (0x0302, e.g. a Tesla card) cannot."""
        out = []
        for path in sorted(glob.glob(os.path.join(self.pci_root, "*", "class"))):
            cls = (_read(path, "") or "").strip().lower()
            if cls.startswith("0x03"):
                out.append({
                    "slot": os.path.basename(os.path.dirname(path)),
                    "class": cls,
                    "vga": cls.startswith("0x0300"),
                })
        return out

    def can_write(self):
        return os.geteuid() == 0 or not self.is_real_sysfs

    # ---- validating ----------------------------------------------------

    def validate(self, name, value):
        """Return the exact string to write, or raise ValidationError."""
        m = self.meta().get(name)
        if m is None:
            raise ValidationError(f"Unknown setting: {name}")
        if isinstance(value, list):
            value = ";".join(str(v) for v in value)
        if not isinstance(value, str):
            value = str(value)
        if "\n" in value or "\r" in value or "\x00" in value:
            raise ValidationError("Value must be a single line")
        kind = m["type"]
        if kind == "enumeration":
            if value not in m["possible_values"]:
                raise ValidationError(
                    f"'{value}' is not one of: {', '.join(m['possible_values'])}")
        elif kind == "integer":
            if not re.fullmatch(r"-?\d+", value.strip()):
                raise ValidationError("Value must be a whole number")
            n = int(value)
            lo, hi = m.get("lower_bound"), m.get("upper_bound")
            if lo is not None and hi is not None and hi < lo:
                hi = None  # the driver prints an unsigned "no limit" as -1
            if lo is not None and n < lo or hi is not None and n > hi:
                raise ValidationError(f"Value must be between {lo} and {hi}" if hi is not None
                                      else f"Value must be at least {lo}")
            # scalar_increment is not enforced: on the Z640 the driver reports
            # steps the current values themselves do not follow. The BIOS decides.
            value = str(n)
        elif kind == "string":
            lo, hi = m.get("min_length"), m.get("max_length")
            if lo is not None and len(value) < lo or hi and len(value) > hi:
                raise ValidationError(f"Length must be between {lo or 0} and {hi}")
        elif kind == "ordered-list":
            items = _split(value)
            if not items:
                raise ValidationError("The list is empty")
            if len(set(items)) != len(items):
                raise ValidationError("The list repeats an entry")
            known = set(m.get("elements") or []) | set(_split(self.current(name)))
            unknown = [i for i in items if i not in known]
            if unknown:
                raise ValidationError(f"Not a known entry: {', '.join(unknown)}")
            value = ";".join(items)
        else:
            raise ValidationError(f"Settings of type '{kind}' cannot be written")
        if m["readonly"]:
            raise ValidationError("The firmware marks this setting read-only")
        return value

    # ---- writing -------------------------------------------------------

    def _write_file(self, path, text):
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC)
        try:
            os.write(fd, text.encode("utf-8"))
        finally:
            os.close(fd)

    def set_credential(self, password):
        """Hand the driver the Setup Password to send with later writes. The
        driver keeps it in kernel memory until reboot; it is never stored here."""
        if "\n" in password or "\x00" in password:
            raise ValidationError("Password must be a single line")
        path = os.path.join(self.auth_dir, "Setup Password", "current_password")
        try:
            self._write_file(path, password)
        except OSError as e:
            raise FirmwareError(f"The driver rejected the password ({_strerror(e)})") from e

    def _kernel_hint(self, since):
        if not self.is_real_sysfs:
            return None
        try:
            out = subprocess.run(
                ["journalctl", "-k", "--no-pager", "-o", "cat", "--since", f"@{int(since)}"],
                capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        lines = [l for l in out.splitlines() if "hp_bioscfg" in l]
        return lines[-1].strip() if lines else None

    def write(self, name, value, allow_placeholder=True):
        """Validate and write one setting. Returns a result dict; never raises
        for a firmware refusal, so a batch can carry on and report."""
        with self._lock:
            before = self.current(name)
            result = {"name": name, "old": before, "new": value, "ok": False}
            try:
                text = self.validate(name, value)
            except ValidationError as e:
                result["error"] = str(e)
                return result
            result["new"] = text
            path = os.path.join(self.attr_dir, name, "current_value")
            started = time.time()
            try:
                try:
                    self._write_file(path, text)
                except OSError as e:
                    # A firmware with no Setup Password can still refuse a write
                    # that carries no credential at all. Retry once with one.
                    if (e.errno == errno.EINVAL and allow_placeholder
                            and not self.auth()["setup_password_set"]
                            and not getattr(self, "_credential_given", False)):
                        self.set_credential(PLACEHOLDER_CREDENTIAL)
                        self._credential_given = True
                        result["used_placeholder_credential"] = True
                        self._write_file(path, text)
                    else:
                        raise
            except (OSError, FirmwareError) as e:
                result["error"] = _strerror(e) if isinstance(e, OSError) else str(e)
                hint = self._kernel_hint(started - 1)
                if hint:
                    result["kernel"] = hint
                if isinstance(e, PermissionError):
                    result["error"] = "Permission denied: writing BIOS settings needs root"
                return result
            after = self.current(name)
            result["readback"] = after
            result["ok"] = True
            result["verified"] = after == text
            return result

    def note_credential_given(self):
        self._credential_given = True


def _strerror(e):
    names = {
        errno.EINVAL: "the firmware refused the value (Invalid argument)",
        errno.EACCES: "Permission denied",
        errno.EPERM: "Operation not permitted",
        errno.EIO: "the firmware call failed (I/O error)",
        errno.EBUSY: "the firmware is busy",
    }
    # Not str(e): that carries the file name, and this text reaches the browser.
    return names.get(getattr(e, "errno", None), getattr(e, "strerror", None) or "the write failed")
