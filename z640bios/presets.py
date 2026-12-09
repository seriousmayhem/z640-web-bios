"""Presets: named groups of setting values that are applied together.

A preset never writes anything by itself. Choosing one compares it with the
machine and stages the differences, which then go through the same review,
warnings and snapshot as any other change.

Built-in presets are written for the Z640 (BIOS M60 v02.62). On another
machine, names or values that do not exist are reported, not written.
Your own presets are kept in presets.json in the state directory.
"""

import json
import os
import re
import threading
import time

from . import catalog
from .firmware import ValidationError

BUILTIN = [
    {
        "id": "headless",
        "name": "Headless essentials",
        "description": "Starts with no graphics card, comes back by itself after a power cut, "
                       "can be woken over the network and does not wait at prompts.",
        "values": {
            "Headless Boot": "Enable",
            "POST Delay (in seconds)": "Disable",
            "Power state after power loss": "Power On",
            "S5 Wake On LAN": "Boot to Hard Drive",
            "S4!S5 Max Power Savings": "Disable",
            "Cover Removal Sensor": "Disable",
        },
    },
    {
        "id": "compute-gpus",
        "name": "Compute GPUs",
        "description": "For cards with very large memory windows, such as 16 GB and larger "
                       "data-centre GPUs, used directly by the host: 64-bit MMIO, and the "
                       "IOMMU off so that transfers between cards take the direct path.",
        "values": {
            "MMIO Assignment Mode": "64 Bit",
            "Intel VT for Directed I!O (VT-d)": "Disable",
        },
    },
    {
        "id": "virtual-machines",
        "name": "Virtual machines",
        "description": "Turns on VT-x, which KVM and other hypervisors need.",
        "values": {
            "Virtualization Technology (VT-x)": "Enable",
        },
    },
    {
        "id": "pci-passthrough",
        "name": "Virtual machines with PCI passthrough",
        "description": "VT-x plus the IOMMU and ACS, so that whole cards can be handed to "
                       "virtual machines. Undoes the IOMMU part of Compute GPUs.",
        "values": {
            "Virtualization Technology (VT-x)": "Enable",
            "Intel VT for Directed I!O (VT-d)": "Enable",
            "PCIe ACS": "Enable",
        },
    },
]
for _p in BUILTIN:
    _p["builtin"] = True

MAX_PRESETS = 100
MAX_NAME = 60
MAX_DESCRIPTION = 400


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class Presets:
    def __init__(self, directory):
        self.path = os.path.join(directory, "presets.json")
        self._lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _store(self, data):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.path)

    def all(self):
        """Built-in presets first, then your own by name."""
        own = [dict(p, id=pid, builtin=False) for pid, p in self._load().items()
               if isinstance(p, dict) and isinstance(p.get("values"), dict)]
        return [dict(p) for p in BUILTIN] + sorted(own, key=lambda p: p.get("name", "").lower())

    def get(self, preset_id):
        for p in self.all():
            if p["id"] == preset_id or p["name"] == preset_id:
                return p
        raise ValidationError(f"No such preset: {preset_id}")

    def save(self, fw, name, values, description="", replace=False):
        """Store a preset. Every value must be valid for this machine now."""
        name = " ".join(str(name).split())
        description = " ".join(str(description or "").split())
        pid = slug(name)
        if not pid or len(name) > MAX_NAME:
            raise ValidationError(f"Give the preset a name of up to {MAX_NAME} characters, "
                                  "with at least one letter or digit")
        if len(description) > MAX_DESCRIPTION:
            raise ValidationError(f"Keep the description under {MAX_DESCRIPTION} characters")
        if any(pid in (p["id"], slug(p["name"])) for p in BUILTIN):
            raise ValidationError(f"'{name}' is the name of a built-in preset")
        if not isinstance(values, dict) or not values:
            raise ValidationError("A preset needs at least one setting")
        meta = fw.meta()
        clean = {}
        for setting, value in values.items():
            m = meta.get(setting)
            if m is None:
                raise ValidationError(f"Unknown setting: {setting}")
            if m["readonly"]:
                raise ValidationError(f"{m['label']} is read-only and cannot be in a preset")
            if catalog.is_sensitive(setting):
                raise ValidationError(f"{m['label']} identifies this machine and cannot be "
                                      "in a preset")
            clean[setting] = fw.validate(setting, value)
        with self._lock:
            data = self._load()
            if pid in data and not replace:
                raise ValidationError(f"A preset named '{data[pid].get('name', name)}' exists")
            if pid not in data and len(data) >= MAX_PRESETS:
                raise ValidationError("Too many presets. Delete one first.")
            data[pid] = {"name": name, "description": description, "values": clean,
                         "saved": time.time()}
            self._store(data)
        return pid

    def delete(self, preset_id):
        if any(p["id"] == preset_id for p in BUILTIN):
            raise ValidationError("Built-in presets cannot be deleted")
        with self._lock:
            data = self._load()
            if preset_id not in data:
                raise ValidationError(f"No such preset: {preset_id}")
            del data[preset_id]
            self._store(data)


def as_settings(fw, preset):
    """The preset as setting dicts carrying its values, for an HPSETUP export."""
    by_name = {s["name"]: s for s in fw.settings()}
    out = []
    for name, value in preset["values"].items():
        s = by_name.get(name)
        if s is not None:
            out.append(dict(s, value=value, items=value.split(";")))
    return out
