"""Command line: python3 -m z640bios <command>"""

import argparse
import ipaddress
import json
import os
import pwd
import sys

from . import __version__, catalog, core, hpsetup, presets
from .firmware import Firmware, FirmwareError
from .server import App, load_or_create_token, make_server

DEFAULT_PORT = 8640


def default_state_dir():
    if os.geteuid() == 0:
        return "/var/lib/z640-web-bios"
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "z640-web-bios")


def cmd_serve(args, fw):
    state = core.State(args.state_dir)
    unix = args.listen.startswith("unix:")
    if args.behind_proxy and not (unix and args.proxy_user):
        # A TCP port any local process can reach must never trust these headers.
        sys.exit("error: --behind-proxy needs --listen unix:PATH and --proxy-user NAME")
    owner = None
    if args.proxy_user:
        try:
            owner = pwd.getpwnam(args.proxy_user).pw_uid
        except KeyError:
            sys.exit(f"error: no such user: {args.proxy_user}")
    token = token_file = None
    if not args.behind_proxy:
        token_file = args.token_file or os.path.join(args.state_dir, "token")
        token = load_or_create_token(token_file)
    loopback = unix or args.listen in ("localhost",) or _is_loopback(args.listen)
    if not loopback and not args.tls_cert:
        print("warning: listening beyond localhost without TLS. The access token and any BIOS\n"
              "         password cross the network in clear text. Use this only on a network\n"
              "         that encrypts for you (Tailscale, WireGuard), or pass --tls-cert/--tls-key.",
              file=sys.stderr)
    app = App(fw, state, token, allow_hosts=args.allow_host, allow_reboot=args.allow_reboot,
              proxy_uid=owner if args.behind_proxy else None,
              secure_cookie=args.secure_cookie, frame_ancestors=args.frame_ancestors)
    httpd = make_server(app, args.listen, args.port, args.tls_cert, args.tls_key,
                        quiet=args.quiet, socket_owner=owner)
    if unix:
        print(f"z640bios {__version__}: listening on {args.listen}")
    else:
        scheme = "https" if args.tls_cert else "http"
        shown = f"[{args.listen}]" if ":" in args.listen else args.listen
        print(f"z640bios {__version__}: {scheme}://{shown}:{args.port}/")
    if args.behind_proxy:
        print(f"behind a proxy: trusting X-Forwarded-User from user {args.proxy_user} only")
    else:
        print(f"access token is in {token_file}")
    if not fw.can_write():
        print("not running as root: settings are shown but cannot be changed", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def _is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def cmd_list(args, fw):
    settings = fw.settings()
    if args.json:
        if args.redact:
            for s in settings:
                if s["sensitive"]:
                    s["value"] = ""
        json.dump(settings, sys.stdout, indent=1)
        print()
        return
    for cat in catalog.CATEGORY_ORDER:
        rows = [s for s in settings if s["category"] == cat
                and (not args.filter or args.filter.lower() in s["name"].lower())]
        if not rows:
            continue
        print(f"\n== {cat}")
        for s in rows:
            value = "(hidden)" if s["sensitive"] and args.redact else s["value"]
            flag = " [read-only]" if s["readonly"] else ""
            print(f"{s['label']}: {value}{flag}")


def cmd_get(args, fw):
    s = next((s for s in fw.settings() if s["name"] == args.name or s["label"] == args.name), None)
    if s is None:
        sys.exit(f"Unknown setting: {args.name}")
    print(s["value"])
    if args.verbose:
        if s.get("help"):
            print(f"  {s['help']}", file=sys.stderr)
        for key in ("type", "possible_values", "lower_bound", "upper_bound", "scalar_increment",
                    "min_length", "max_length", "elements", "readonly"):
            if s.get(key) not in (None, []):
                print(f"  {key}: {s[key]}", file=sys.stderr)


def _apply(fw, args, changes, source):
    state = core.State(args.state_dir)
    password = None
    if args.password_file:
        with open(args.password_file) as fh:
            password = fh.read().rstrip("\n")
    try:
        out = core.apply(fw, state, changes, setup_password=password,
                         confirm_risky=core.ALL if args.yes_risky else (),
                         source=source)
    except core.Refused as e:
        print(e, file=sys.stderr)
        for name, why in {**e.problems, **e.risks}.items():
            print(f"  {name}: {why}", file=sys.stderr)
        if e.risks:
            print("Re-run with --yes-risky to go ahead.", file=sys.stderr)
        sys.exit(2)
    failed = 0
    for r in out["results"]:
        if r["ok"]:
            note = "" if r.get("verified") else f" (reads back as '{r.get('readback')}')"
            print(f"ok    {r['name']}: {r['old']} -> {r['new']}{note}")
        else:
            failed += 1
            print(f"FAIL  {r['name']}: {r.get('error')}", file=sys.stderr)
            if r.get("kernel"):
                print(f"      kernel: {r['kernel']}", file=sys.stderr)
    if not out["results"]:
        print("Nothing to change.")
    elif not failed:
        print("Changes take effect at the next boot.")
    sys.exit(1 if failed else 0)


def cmd_set(args, fw):
    _apply(fw, args, _pairs(fw, args.assignments), "cli set")


def cmd_export(args, fw):
    text = hpsetup.dump(fw.settings(), redact=args.redact, include_readonly=args.readonly)
    data = hpsetup.encode(text, "ascii" if args.ascii else "utf16")
    if args.file == "-":
        sys.stdout.buffer.write(data)
    else:
        with open(args.file, "wb") as fh:
            fh.write(data)
        print(f"wrote {args.file}")


def cmd_import(args, fw):
    with open(args.file, "rb") as fh:
        plan = core.import_plan(fw, fh.read())
    for c in plan["changes"]:
        mark = "INVALID" if c.get("error") else ("RISKY" if c.get("risk") else "change")
        print(f"{mark:8}{c['name']}: {c['current']} -> {c['new']}"
              + (f"   ({c['error']})" if c.get("error") else ""))
    print(f"{len(plan['changes'])} to change, {plan['unchanged']} already match, "
          f"{len(plan['unknown'])} not on this machine, "
          f"{len(plan['readonly_differs'])} read-only and different")
    if args.apply and plan["changes"]:
        _apply(fw, args, {c["name"]: c["new"] for c in plan["changes"]}, f"cli import {args.file}")
    elif plan["changes"]:
        print("Nothing written. Re-run with --apply to write these.")


def cmd_preset(args, fw):
    store = presets.Presets(args.state_dir)
    if args.action == "list":
        for p in store.all():
            plan = core.values_plan(fw, p["values"])
            status = (f"{len(plan['changes'])} of {len(p['values'])} differ"
                      if plan["changes"] else "matches this machine")
            kind = "built-in" if p["builtin"] else "yours"
            print(f"{p['id']:24} {p['name']}  [{kind}, {status}]")
        return
    if args.action == "save":
        if not args.rest or not args.rest[0] or "=" in args.rest[0]:
            sys.exit('Usage: preset save "Preset name" "Setting=Value" ...')
        pid = store.save(fw, args.rest[0], _pairs(fw, args.rest[1:]),
                         description=args.description or "", replace=args.replace)
        print(f"saved preset {pid}")
        return
    if len(args.rest) != 1:
        sys.exit(f"Usage: preset {args.action} PRESET")
    p = store.get(args.rest[0])
    if args.action == "delete":
        store.delete(p["id"])
        print(f"deleted preset {p['id']}")
        return
    plan = core.values_plan(fw, p["values"])
    if args.action == "show":
        print(f"{p['name']}\n{p.get('description', '')}\n")
        differs = {c["name"]: c for c in plan["changes"]}
        for name, value in p["values"].items():
            label = name.replace("!", "/")
            if name in plan["unknown"]:
                print(f"  {label} = {value}   (not on this machine)")
            elif name in differs:
                print(f"  {label} = {value}   (now: {differs[name]['current']})")
            else:
                print(f"  {label} = {value}")
        return
    # apply
    if not plan["changes"]:
        print("This machine already matches the preset.")
        return
    bad = [c for c in plan["changes"] if c.get("error")]
    if bad:
        for c in bad:
            print(f"INVALID {c['name']}: {c['error']}", file=sys.stderr)
        sys.exit(2)
    _apply(fw, args, {c["name"]: c["new"] for c in plan["changes"]}, f"cli preset {p['id']}")


def _pairs(fw, assignments):
    changes = {}
    for pair in assignments:
        name, sep, value = pair.partition("=")
        if not sep:
            sys.exit(f"Expected NAME=VALUE, got: {pair}")
        changes[name.replace("/", "!") if name.replace("/", "!") in fw.meta() else name] = value
    return changes


def cmd_token(args, fw):
    print(load_or_create_token(args.token_file or os.path.join(args.state_dir, "token")))


def main(argv=None):
    p = argparse.ArgumentParser(prog="z640bios", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--sysfs", help="firmware-attributes directory (default: "
                                   "/sys/class/firmware-attributes/hp-bioscfg)")
    p.add_argument("--state-dir", default=default_state_dir(),
                   help="where the token, snapshots and history live (default: %(default)s)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="run the web interface")
    s.add_argument("--listen", default="127.0.0.1",
                   help="address to listen on, or unix:PATH for a unix socket (default: %(default)s)")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                   help="extra host name the page may be reached under (repeatable)")
    s.add_argument("--allow-reboot", action="store_true", help="offer a reboot button")
    s.add_argument("--token-file", help="file holding the access token (created if missing)")
    s.add_argument("--tls-cert")
    s.add_argument("--tls-key")
    s.add_argument("--quiet", action="store_true", help="do not log requests")
    s.add_argument("--secure-cookie", action="store_true",
                   help="mark the session cookie Secure, for when TLS ends in front of this "
                        "server (tailscale serve, a reverse proxy)")
    s.add_argument("--behind-proxy", action="store_true",
                   help="serve a parent site that signs people in: no token, trust "
                        "X-Forwarded-User from --proxy-user's connections (needs unix:PATH)")
    s.add_argument("--proxy-user", metavar="NAME",
                   help="the account the parent site runs as; the socket is handed to it")
    s.add_argument("--frame-ancestors", choices=["none", "self"],
                   help="who may frame the page (default: self behind a proxy, else none)")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("list", help="print every setting")
    s.add_argument("filter", nargs="?", help="only names containing this text")
    s.add_argument("--json", action="store_true")
    s.add_argument("--redact", action="store_true", help="hide serial numbers and similar")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("get", help="print one setting")
    s.add_argument("name")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(func=cmd_get)

    def writer(s):
        s.add_argument("--password-file", help="file holding the BIOS Setup Password, if one is set")
        s.add_argument("--yes-risky", action="store_true",
                       help="confirm changes that can lock you out of a headless machine")

    s = sub.add_parser("set", help='change settings: set "Name=Value" ...')
    s.add_argument("assignments", nargs="+", metavar="NAME=VALUE")
    writer(s)
    s.set_defaults(func=cmd_set)

    s = sub.add_parser("export", help="write an HPSETUP.TXT file")
    s.add_argument("file", help="output file, or - for standard output")
    s.add_argument("--ascii", action="store_true", help="plain text instead of UTF-16 (for reading; "
                                                        "HP's tools want UTF-16)")
    s.add_argument("--redact", action="store_true", help="leave out serial numbers and similar")
    s.add_argument("--readonly", action="store_true", help="include read-only information fields")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("import", help="compare an HPSETUP.TXT file with this machine")
    s.add_argument("file")
    s.add_argument("--apply", action="store_true", help="write the differences")
    writer(s)
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("preset", help="named groups of settings: list, show, apply, save, delete")
    s.add_argument("action", choices=["list", "show", "apply", "save", "delete"])
    s.add_argument("rest", nargs="*", metavar="PRESET or NAME=VALUE",
                   help='the preset; for save, its name followed by "Setting=Value" pairs')
    s.add_argument("--description", help="for save: what the preset is for")
    s.add_argument("--replace", action="store_true", help="for save: overwrite an existing preset")
    writer(s)
    s.set_defaults(func=cmd_preset)

    s = sub.add_parser("token", help="print the web access token")
    s.add_argument("--token-file")
    s.set_defaults(func=cmd_token)

    args = p.parse_args(argv)
    try:
        fw = None if args.command == "token" else Firmware(args.sysfs)
        args.func(args, fw)
    except FirmwareError as e:
        sys.exit(f"error: {e}")
    except PermissionError as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
