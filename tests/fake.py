"""Build a stand-in for /sys/class/firmware-attributes/hp-bioscfg out of plain
files, from the settings captured in tests/fixtures. Used by the tests, and
handy for trying the web page without touching a real BIOS:

    python3 tests/fake.py /tmp/fake-bios
    python3 -m z640bios --sysfs /tmp/fake-bios --state-dir /tmp/fake-state serve
"""

import json
import os
import sys

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "z640-m60-v02.62.json")


def build(root, fixture=FIXTURE):
    with open(fixture) as fh:
        data = json.load(fh)
    attrs = os.path.join(root, "attributes")
    os.makedirs(attrs, exist_ok=True)
    for s in data["settings"]:
        d = os.path.join(attrs, s["name"])
        os.makedirs(d, exist_ok=True)
        files = {"type": s["type"], "display_name": s["name"], "current_value": s["value"]}
        if "possible_values" in s:
            files["possible_values"] = ";".join(s["possible_values"])
        if "elements" in s:
            files["elements"] = ";".join(s["elements"])
        for key in ("lower_bound", "upper_bound", "scalar_increment", "min_length", "max_length"):
            if s.get(key) is not None:
                files[key] = str(s[key])
        for name, text in files.items():
            path = os.path.join(d, name)
            if os.path.exists(path):
                os.chmod(path, 0o644)
            with open(path, "w") as fh:
                fh.write(text + "\n")
        os.chmod(os.path.join(d, "current_value"), 0o444 if s["readonly"] else 0o644)
    with open(os.path.join(attrs, "pending_reboot"), "w") as fh:
        fh.write("0\n")
    auth = os.path.join(root, "authentication", "Setup Password")
    os.makedirs(auth, exist_ok=True)
    for name, text in {"is_enabled": "0", "min_password_length": "4", "max_password_length": "32",
                       "current_password": "", "new_password": ""}.items():
        with open(os.path.join(auth, name), "w") as fh:
            fh.write(text + ("\n" if text else ""))
    return root


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(build(sys.argv[1]))
