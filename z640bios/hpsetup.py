"""HP "Replicated Setup" text files (HPSETUP.TXT), the format written by
hp-repsetup on Linux, BiosConfigUtility on Windows and the F10 menu's
"Replicated Setup > Save to Removable Media".

    Setting Name
    <TAB>Option
    <TAB>*Selected option
    Another Setting
    <TAB>free text value

A setting name starts in column one; its values are indented. For a choice
the selected option carries "*". For a boot order the values are the order.
HP's tools want the file as UTF-16 (UCS-2) with a byte-order mark.
"""

import codecs

from . import catalog

HEADERS = {"biosconfig 1.0", "english"}


def decode(data):
    if isinstance(data, str):
        return data
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        return data.decode("utf-16")
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace")
    if len(data) >= 2 and data[1:2] == b"\x00":  # UTF-16LE without a BOM
        return data.decode("utf-16-le", "replace")
    return data.decode("utf-8", "replace")


def encode(text, fmt="utf16"):
    if fmt == "utf16":
        return codecs.BOM_UTF16_LE + text.replace("\n", "\r\n").encode("utf-16-le")
    return text.encode("utf-8")


def parse(data):
    """Return [(name, [value lines])] in file order."""
    blocks = []
    for raw in decode(data).splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip() and not line[:1].isspace():
            continue
        if line[:1] in (" ", "\t"):
            if blocks:
                blocks[-1][1].append(line.strip())
            continue
        if line.startswith(";") or line.strip().lower() in HEADERS:
            continue
        blocks.append((line.strip(), []))
    return blocks


def _key(name):
    return " ".join(name.replace("!", "/").lower().split())


def to_changes(blocks, settings):
    """Turn parsed blocks into the value each one asks for.

    settings: list of setting dicts from Firmware.settings().
    Returns (wanted, unknown): wanted is [(setting, value)], unknown is the
    names in the file this machine does not have.
    """
    by_key = {_key(s["name"]): s for s in settings}
    wanted, unknown = [], []
    for name, lines in blocks:
        s = by_key.get(_key(name))
        if s is None:
            unknown.append(name)
            continue
        kind = s["type"]
        if kind == "enumeration":
            starred = [l[1:].strip() for l in lines if l.startswith("*")]
            if len(starred) == 1:
                value = starred[0]
            elif len(lines) == 1 and not starred:
                value = lines[0]  # a trimmed file may list only the wanted option
            else:
                continue  # nothing selected: the file leaves this setting alone
        elif kind == "ordered-list":
            items = [l for l in lines if l and not l.startswith("<")]
            if not items:
                continue
            value = ";".join(items)
        else:
            value = lines[0] if lines else ""
        wanted.append((s, value))
    return wanted, unknown


def dump(settings, redact=False, include_readonly=True):
    """Render settings as HPSETUP text (LF line ends, no BOM)."""
    out = []
    for s in settings:
        if s["readonly"] and not include_readonly:
            continue
        if redact and s["sensitive"]:
            continue
        out.append(s["label"])
        kind = s["type"]
        if kind == "enumeration":
            options = s.get("possible_values") or [s["value"]]
            for opt in options:
                out.append("\t" + ("*" if opt == s["value"] else "") + opt)
        elif kind == "ordered-list":
            for item in (s.get("items") or [s["value"]]):
                out.append("\t" + item)
        else:
            out.append("\t" + s["value"])
    return "\n".join(out) + "\n"
