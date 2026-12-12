import contextlib
import errno
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import fake  # noqa: E402
from z640bios import catalog, core, helptext, hpsetup, presets  # noqa: E402
from z640bios.firmware import PLACEHOLDER_CREDENTIAL, Firmware, ValidationError  # noqa: E402
from z640bios.server import App, load_or_create_token, make_server  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fake.build(os.path.join(self.tmp.name, "bios"))
        self.pci = os.path.join(self.tmp.name, "pci")
        self.add_pci("0000:03:00.0", "0x030200")  # a compute card: no display output
        self.fw = Firmware(self.root, pci_root=self.pci)
        self.state = core.State(os.path.join(self.tmp.name, "state"))

    def tearDown(self):
        self.tmp.cleanup()

    def add_pci(self, slot, cls):
        os.makedirs(os.path.join(self.pci, slot), exist_ok=True)
        with open(os.path.join(self.pci, slot, "class"), "w") as fh:
            fh.write(cls + "\n")

    def value(self, name):
        with open(os.path.join(self.root, "attributes", name, "current_value")) as fh:
            return fh.read().strip()


class FirmwareTests(Base):
    def test_reads_every_setting_of_the_capture(self):
        settings = self.fw.settings()
        self.assertEqual(len(settings), 216)
        by = {s["name"]: s for s in settings}
        self.assertEqual(by["Headless Boot"]["possible_values"], ["Disable", "Enable"])
        self.assertTrue(by["System BIOS Version"]["readonly"])
        self.assertEqual(by["System BIOS Version"]["category"], catalog.SYSTEM_INFO)
        self.assertEqual(by["Processor 1 Cache Size (L1!L2!L3)"]["label"], "Processor 1 Cache Size (L1/L2/L3)")
        self.assertEqual(by["UEFI Boot Order"]["items"][0], "HDD:SLOT4:1")
        self.assertTrue(by["Legacy Boot Order"]["readonly"])
        self.assertTrue(by["Serial Number"]["sensitive"])
        self.assertNotIn("Other", {s["category"] for s in settings})

    def test_hex_encoded_elements_are_decoded(self):
        path = os.path.join(self.root, "attributes", "UEFI Boot Order", "elements")
        with open(path, "w") as fh:
            fh.write(" ".join(hex(b) for b in b"HDD:SLOT4:1,CDROM:SATA:1") + "\n")
        fw = Firmware(self.root)
        self.assertEqual(fw.meta()["UEFI Boot Order"]["elements"], ["HDD:SLOT4:1", "CDROM:SATA:1"])

    def test_validation(self):
        v = self.fw.validate
        self.assertEqual(v("Headless Boot", "Disable"), "Disable")
        for name, bad in [("Headless Boot", "enable"), ("Headless Boot", "Enable\nx"),
                          ("OS Timer", "10"), ("BIOS Power-On Hour", "24"), ("BIOS Power-On Hour", "abc"),
                          ("System BIOS Version", "x"), ("No Such Setting", "x"),
                          ("UEFI Boot Order", "HDD:SLOT4:1;HDD:SLOT4:1"),
                          ("UEFI Boot Order", "FLOPPY:1"), ("Ownership Tag", "x" * 500)]:
            with self.assertRaises(ValidationError, msg=f"{name}={bad!r}"):
                v(name, bad)
        self.assertEqual(v("BIOS Power-On Hour", " 7"), "7")
        self.assertEqual(v("Remote HP PC Hardware Diagnostics Last Execution Status", "70000"), "70000")
        self.assertEqual(v("UEFI Boot Order", ["HDD:USB:1", "HDD:SLOT4:1"]), "HDD:USB:1;HDD:SLOT4:1")

    def test_write_and_readback(self):
        r = self.fw.write("Fast Boot", "Enable")
        self.assertTrue(r["ok"] and r["verified"])
        self.assertEqual(self.value("Fast Boot"), "Enable")

    def test_bare_write_refused_then_accepted_with_a_credential(self):
        """What a Z640 on BIOS 2.62 did: error 0x4 until a credential was sent."""
        fw, sent = self.fw, []
        real = fw._write_file

        def firmware(path, text):
            if path.endswith("current_password"):
                sent.append(text)
            elif not sent:
                raise OSError(errno.EINVAL, "Invalid argument")
            return real(path, text)

        fw._write_file = firmware
        r = fw.write("Virtualization Technology (VT-x)", "Disable")
        self.assertTrue(r["ok"])
        self.assertTrue(r["used_placeholder_credential"])
        self.assertEqual(sent, [PLACEHOLDER_CREDENTIAL])

    def test_no_placeholder_when_a_setup_password_exists(self):
        with open(os.path.join(self.root, "authentication", "Setup Password", "is_enabled"), "w") as fh:
            fh.write("1\n")
        fw, sent = self.fw, []

        def firmware(path, text):
            if path.endswith("current_password"):
                sent.append(text)
                return
            raise OSError(errno.EINVAL, "Invalid argument")

        fw._write_file = firmware
        r = fw.write("Fast Boot", "Enable")
        self.assertFalse(r["ok"])
        self.assertEqual(sent, [], "a wrong guess could count towards the BIOS lock-out")


class ApplyTests(Base):
    def test_invalid_value_stops_the_whole_batch(self):
        with self.assertRaises(core.Refused) as cm:
            core.apply(self.fw, self.state, {"Fast Boot": "Enable", "BIOS Power-On Hour": "99"})
        self.assertIn("BIOS Power-On Hour", cm.exception.problems)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_risky_change_needs_confirmation(self):
        with self.assertRaises(core.Refused) as cm:
            core.apply(self.fw, self.state, {"Headless Boot": "Disable", "Fast Boot": "Enable"})
        self.assertIn("Headless Boot", cm.exception.risks)
        self.assertEqual(self.value("Headless Boot"), "Enable")
        self.assertEqual(self.value("Fast Boot"), "Disable")
        with self.assertRaises(core.Refused):  # confirming another setting is not enough
            core.apply(self.fw, self.state, {"Headless Boot": "Disable"}, confirm_risky=["Fast Boot"])
        out = core.apply(self.fw, self.state, {"Headless Boot": "Disable"},
                         confirm_risky=["Headless Boot"])
        self.assertTrue(out["results"][0]["ok"])
        self.assertEqual(self.value("Headless Boot"), "Disable")

    def test_enabling_headless_boot_is_not_risky(self):
        with open(os.path.join(self.root, "attributes", "Headless Boot", "current_value"), "w") as fh:
            fh.write("Disable\n")
        out = core.apply(self.fw, self.state, {"Headless Boot": "Enable"})
        self.assertTrue(out["results"][0]["ok"])

    def test_snapshot_history_and_rollback(self):
        out = core.apply(self.fw, self.state, {"Fast Boot": "Enable", "BIOS Power-On Hour": "10",
                                               "Turbo Mode": self.value("Turbo Mode")})
        self.assertEqual([r["name"] for r in out["results"]], ["Fast Boot", "BIOS Power-On Hour"])
        hist = self.state.history()
        self.assertEqual({e["name"] for e in hist}, {"Fast Boot", "BIOS Power-On Hour"})
        diff = core.snapshot_diff(self.fw, self.state, out["snapshot"])
        self.assertEqual({c["name"]: c["new"] for c in diff["changes"]},
                         {"Fast Boot": "Disable", "BIOS Power-On Hour": "0"})
        mode = os.stat(os.path.join(self.state.snap_dir, out["snapshot"] + ".json")).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_sensitive_values_stay_out_of_the_history(self):
        core.apply(self.fw, self.state, {"Ownership Tag": "property of nobody"})
        with open(self.state.journal) as fh:
            self.assertNotIn("nobody", fh.read())

    def test_snapshot_id_cannot_leave_the_directory(self):
        with self.assertRaises(ValidationError):
            self.state.load_snapshot("../../etc/passwd")

    def test_history_is_trimmed_to_the_newest_entries(self):
        with open(self.state.journal, "w") as fh:
            for i in range(core.TRIM_HISTORY):
                fh.write(json.dumps({"name": f"old {i}", "ok": True}) + "\n")
        self.state.record({"name": "newest", "ok": True})  # line 6001: trims
        with open(self.state.journal) as fh:
            lines = fh.readlines()
        self.assertEqual(len(lines), core.KEEP_HISTORY)
        self.assertEqual(json.loads(lines[-1])["name"], "newest")
        self.assertEqual(json.loads(lines[0])["name"], f"old {core.TRIM_HISTORY - core.KEEP_HISTORY + 1}")
        self.assertEqual(os.stat(self.state.journal).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.exists(self.state.journal + ".tmp"))


class RiskTests(Base):
    def test_builtin_presets_carry_no_critical_risk(self):
        for p in presets.BUILTIN:
            for name, value in p["values"].items():
                self.assertNotEqual(catalog.risk_level(name, value), catalog.CRITICAL, (p["id"], name))

    def test_levels(self):
        for name, value, level in [
                ("Headless Boot", "Disable", catalog.CRITICAL),
                ("Headless Boot", "Enable", None),
                ("Cover Lock", "Lock", catalog.CRITICAL),
                ("Configure Option ROM Launch Policy", "All Legacy", catalog.CRITICAL),
                ("TPM Clear", "Clear", catalog.CRITICAL),
                ("Slot 2 - PCI Express x16", "Disable", catalog.CRITICAL),
                ("Network Controller (AMT)", "Disable", catalog.CRITICAL),
                ("S5 Wake On LAN", "Disable", catalog.CAUTION),
                ("Power state after power loss", "Previous State", catalog.CAUTION),
                ("Power state after power loss", "Power On", None),
                ("Cover Removal Sensor", "Notify User", catalog.CAUTION),
                ("Cover Removal Sensor", "Disable", None),
                ("MMIO Assignment Mode", "32 Bit", catalog.CAUTION),
                ("MMIO Assignment Mode", "64 Bit", None),
                ("Remote HP PC Hardware Diagnostics Execute On Next Boot", "Enable", catalog.CAUTION),
                ("Fast Boot", "Enable", None)]:
            self.assertEqual(catalog.risk_level(name, value), level, (name, value))
            self.assertEqual(catalog.risk(name, value) is None, level is None, (name, value))


class FixturePrivacyTests(unittest.TestCase):
    """This repository is public. A fresh capture of a real machine must not
    bring its serial number, UUID, MAC addresses or licence markers along."""

    def test_the_capture_holds_no_value_that_identifies_one_machine(self):
        fixtures = os.path.join(HERE, "fixtures")
        for fname in os.listdir(fixtures):
            if not fname.endswith(".json"):
                continue
            leaks = []

            def walk(o):
                if isinstance(o, dict):
                    name = o.get("name")
                    if isinstance(name, str) and catalog.is_sensitive(name) and o.get("value") not in ("", None):
                        leaks.append(name)
                    for v in o.values():
                        walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)

            with open(os.path.join(fixtures, fname)) as f:
                walk(json.load(f))
            self.assertEqual(leaks, [], fname + ": blank these values before committing")


class HelpTests(Base):
    def test_every_setting_of_the_capture_is_explained(self):
        missing = [s["name"] for s in self.fw.settings() if not s["help"]]
        self.assertEqual(missing, [])

    def test_explanations_name_real_settings(self):
        names = set(self.fw.meta())
        self.assertEqual([k for k in helptext.HELP if k not in names], [])
        self.assertEqual([k for k in catalog.NOTES if k not in names], [])
        self.assertIsNone(helptext.explain("A setting from some other machine"))


class PresetTests(Base):
    def setUp(self):
        super().setUp()
        self.store = presets.Presets(self.state.dir)

    def test_builtin_presets_fit_the_capture(self):
        for p in presets.BUILTIN:
            plan = core.values_plan(self.fw, p["values"])
            self.assertEqual(plan["unknown"], [], p["id"])
            self.assertEqual([c for c in plan["changes"] if c.get("error")], [], p["id"])

    def test_plan_lists_only_what_differs(self):
        plan = core.values_plan(self.fw, self.store.get("headless")["values"])
        self.assertEqual([(c["name"], c["new"]) for c in plan["changes"]],
                         [("Power state after power loss", "Power On")])
        self.assertEqual(plan["unchanged"], 5)
        plan = core.values_plan(self.fw, {"Headless Boot": "Disable", "No Such Thing": "1"})
        self.assertIn("risk", plan["changes"][0])
        self.assertEqual(plan["unknown"], ["No Such Thing"])

    def test_save_apply_and_delete(self):
        pid = self.store.save(self.fw, "Quiet  night", {"Fast Boot": "Enable", "BIOS Power-On Hour": 7},
                              description="test")
        self.assertEqual(pid, "quiet-night")
        saved = self.store.get("quiet-night")
        self.assertEqual(saved["values"], {"Fast Boot": "Enable", "BIOS Power-On Hour": "7"})
        self.assertFalse(saved["builtin"])
        self.assertEqual(os.stat(self.store.path).st_mode & 0o777, 0o600)
        self.assertEqual(self.value("Fast Boot"), "Disable")  # saving writes no setting
        plan = core.values_plan(self.fw, saved["values"])
        core.apply(self.fw, self.state, {c["name"]: c["new"] for c in plan["changes"]})
        self.assertEqual(self.value("Fast Boot"), "Enable")
        self.assertEqual(core.values_plan(self.fw, saved["values"])["changes"], [])
        with self.assertRaises(ValidationError):
            self.store.save(self.fw, "quiet night", {"Fast Boot": "Disable"})
        self.store.save(self.fw, "quiet night", {"Fast Boot": "Disable"}, replace=True)
        self.store.delete("quiet-night")
        self.assertEqual([p["id"] for p in self.store.all()], [p["id"] for p in presets.BUILTIN])

    def test_what_a_preset_may_not_hold(self):
        for name, values in (("x", {"Fast Boot": "Sideways"}),        # not a valid value
                             ("x", {"No Such Thing": "1"}),
                             ("x", {"System BIOS Version": "1"}),     # read-only
                             ("x", {"Asset Tracking Number": "A1"}),  # identifies the machine
                             ("x", {}),
                             ("!!!", {"Fast Boot": "Enable"}),
                             ("Headless essentials", {"Fast Boot": "Enable"})):
            with self.assertRaises(ValidationError, msg=(name, values)):
                self.store.save(self.fw, name, values)
        with self.assertRaises(ValidationError):
            self.store.delete("headless")
        self.assertFalse(os.path.exists(self.store.path))


class HpsetupTests(Base):
    def test_export_then_import_changes_nothing(self):
        text = hpsetup.dump(self.fw.settings())
        for data in (text, hpsetup.encode(text, "utf16"), hpsetup.encode(text, "ascii")):
            plan = core.import_plan(self.fw, data)
            self.assertEqual(plan["changes"], [])
            self.assertEqual(plan["unknown"], [])
        self.assertTrue(hpsetup.encode(text).startswith(b"\xff\xfe"))

    def test_redacted_export_has_no_identity_fields(self):
        text = hpsetup.dump(self.fw.settings(), redact=True)
        for name in ("Serial Number", "Universally Unique Identifier (UUID)", "MS Digital Marker"):
            self.assertNotIn(name, text)

    def test_trimmed_file_in_hp_layout(self):
        text = ("BIOSConfig 1.0\n;a comment\nHeadless Boot\n\t*Disable\n\tEnable\n"
                "Intel VT for Directed I/O (VT-d)\n\tDisable\n\t*Enable\n"
                "UEFI Boot Order\n\tHDD:USB:1\n\tHDD:SLOT4:1\n"
                "Setting From Another Model\n\t*Yes\n"
                "System BIOS Version\n\tM60 v01.00\n"
                "Fast Boot\n\t*Sideways\n")
        plan = core.import_plan(self.fw, text)
        by = {c["name"]: c for c in plan["changes"]}
        self.assertEqual(by["Headless Boot"]["new"], "Disable")
        self.assertIn("risk", by["Headless Boot"])
        self.assertEqual(by["Intel VT for Directed I!O (VT-d)"]["new"], "Enable")
        self.assertEqual(by["UEFI Boot Order"]["new"], "HDD:USB:1;HDD:SLOT4:1")
        self.assertIn("error", by["Fast Boot"])
        self.assertEqual(plan["unknown"], ["Setting From Another Model"])
        self.assertEqual(plan["readonly_differs"], ["System BIOS Version"])
        self.assertEqual(self.value("Headless Boot"), "Enable", "import must not write")


class ServerTests(Base):
    TOKEN = "t" * 40

    def setUp(self):
        super().setUp()
        self.app = App(self.fw, self.state, self.TOKEN, cache_seconds=0)
        self.httpd = make_server(self.app, "127.0.0.1", 0, quiet=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, path, body=None, token=TOKEN, headers=None):
        h = {"X-Z640-Bios": "1", "Content-Type": "application/json"} if body is not None else {}
        if token:
            h["Authorization"] = "Bearer " + token
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=h,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                raw = res.read()
                return res.status, (json.loads(raw) if "json" in res.headers["Content-Type"] else raw), res.headers
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}"), e.headers

    def test_everything_needs_the_token(self):
        for path in ("/api/state", "/api/export", "/api/history"):
            self.assertEqual(self.call(path, token=None)[0], 401)
            self.assertEqual(self.call(path, token="wrong" * 8)[0], 401)
        self.assertEqual(self.call("/api/apply", {"changes": {"Fast Boot": "Enable"}}, token=None)[0], 401)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_foreign_host_header_is_refused(self):
        code, body, _ = self.call("/api/state", headers={"Host": "evil.example:8640"})
        self.assertEqual(code, 403)

    def test_cross_site_post_is_refused(self):
        change = {"changes": {"Fast Boot": "Enable"}}
        self.assertEqual(self.call("/api/apply", change, headers={"X-Z640-Bios": None})[0], 400)
        self.assertEqual(self.call("/api/apply", change, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.call("/api/apply", change, headers={"Origin": "http://evil.example"})[0], 400)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_login_cookie_session(self):
        code, _, _ = self.call("/api/login", {"token": "nope"}, token=None)
        self.assertEqual(code, 401)
        code, _, headers = self.call("/api/login", {"token": self.TOKEN}, token=None)
        self.assertEqual(code, 200)
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertEqual(self.call("/api/state", token=None, headers={"Cookie": cookie})[0], 200)
        self.call("/api/logout", {}, token=None, headers={"Cookie": cookie})
        self.assertEqual(self.call("/api/state", token=None, headers={"Cookie": cookie})[0], 401)

    def test_state_apply_and_history(self):
        code, state, _ = self.call("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(len(state["settings"]), 216)
        self.assertFalse(state["has_vga"])
        self.assertTrue(state["settings"][0].keys() >= {"risky"})
        by = {s["name"]: s for s in state["settings"]}
        self.assertTrue(by["Headless Boot"]["risky"])
        self.assertEqual(by["Headless Boot"]["risk_level"], "critical")
        self.assertEqual(by["Password Minimum Length"]["risk_level"], "caution")
        self.assertIsNone(by["Fast Boot"]["risk_level"])
        self.assertFalse(by["Fast Boot"]["risky"])
        self.assertFalse(by["System BIOS Version"]["risky"])
        self.assertEqual((state["embedded"], state["actor"]), (False, None))
        code, out, _ = self.call("/api/apply", {"changes": {"Headless Boot": "Disable"}})
        self.assertEqual(code, 409)
        self.assertIn("Headless Boot", out["risks"])
        self.assertEqual(out["critical"], ["Headless Boot"])
        code, out, _ = self.call("/api/apply", {"changes": {"Fast Boot": "Enable"}})
        self.assertEqual(code, 200)
        self.assertTrue(out["results"][0]["ok"])
        self.assertEqual(self.value("Fast Boot"), "Enable")
        code, hist, _ = self.call("/api/history")
        self.assertEqual(hist["history"][0]["name"], "Fast Boot")
        self.assertEqual(len(hist["snapshots"]), 1)
        state = self.call("/api/state")[1]
        self.assertEqual(state["changed_since_boot"], ["Fast Boot"])
        self.assertEqual([(p["name"], p["old"], p["new"], p["source"]) for p in state["pending"]],
                         [("Fast Boot", "Disable", "Enable", "web 127.0.0.1")])

    def test_confirmation_is_bound_to_the_names_shown(self):
        changes = {"Headless Boot": "Disable", "Cover Lock": "Lock", "Fast Boot": "Enable"}
        code, chk, _ = self.call("/api/check", {"changes": changes})
        self.assertEqual(code, 200)
        self.assertEqual(set(chk["risks"]), {"Headless Boot", "Cover Lock"})
        self.assertEqual(set(chk["critical"]), {"Headless Boot", "Cover Lock"})
        for confirm in (True, "Headless Boot", [True]):
            self.assertEqual(self.call("/api/apply", {"changes": changes, "confirm_risky": confirm})[0], 400)
        code, out, _ = self.call("/api/apply", {"changes": changes, "confirm_risky": ["Headless Boot"]})
        self.assertEqual(code, 409)
        self.assertEqual(set(out["risks"]), {"Headless Boot", "Cover Lock"})
        self.assertIn("critical", out)
        for name in changes:
            self.assertNotEqual(self.value(name), changes[name], "nothing may be written")
        code, out, _ = self.call("/api/apply", {"changes": changes, "confirm_risky": list(chk["risks"])})
        self.assertEqual(code, 200)
        self.assertEqual(self.value("Cover Lock"), "Lock")

    def test_unexpected_file_errors_do_not_name_paths(self):
        def broken(limit=200):
            raise PermissionError(13, "Permission denied", "/var/lib/z640-web-bios/history.jsonl")
        self.state.history = broken
        with contextlib.redirect_stderr(io.StringIO()) as log:
            code, out, _ = self.call("/api/history")
        self.assertIn("/var/lib", log.getvalue())
        self.assertEqual(code, 500)
        self.assertNotIn("/var/lib", out["error"])

    def test_session_reports_the_mode(self):
        self.assertEqual(self.call("/api/session", token=None)[1],
                         {"authenticated": False, "embedded": False, "actor": None})
        self.assertTrue(self.call("/api/session")[1]["authenticated"])

    def test_standalone_refuses_framing(self):
        _, _, headers = self.call("/", token=None)
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

    def test_cookie_is_secure_only_when_asked(self):
        _, _, headers = self.call("/api/login", {"token": self.TOKEN}, token=None)
        self.assertNotIn("Secure", headers["Set-Cookie"])
        self.app.secure_cookie = True
        _, _, headers = self.call("/api/login", {"token": self.TOKEN}, token=None)
        self.assertIn("; Secure", headers["Set-Cookie"])

    def test_parallel_wrong_tokens_cannot_pass_the_limit(self):
        threads = [threading.Thread(target=self.app.login, args=("wrong" * 8,)) for _ in range(30)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(len(self.app.failed_logins), 10)
        self.assertEqual(self.app.login(self.TOKEN)[1], "Too many failed attempts. Wait five minutes.")

    # ---- a body must never be read as a second request ----------------------

    def raw(self, data):
        """Send bytes on one connection; return everything the server sends
        back until it closes the connection."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(data)
            chunks = []
            while True:
                try:
                    b = s.recv(65536)
                except socket.timeout:
                    chunks.append(b"<still open>")
                    break
                if not b:
                    break
                chunks.append(b)
        return b"".join(chunks)

    def smuggled(self):
        inner = (f"POST /api/apply HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {self.TOKEN}\r\n"
                 "X-Z640-Bios: 1\r\nContent-Type: application/json\r\n")
        body = json.dumps({"changes": {"Fast Boot": "Enable"}})
        return (inner + f"Content-Length: {len(body)}\r\n\r\n" + body).encode()

    def test_unread_body_closes_the_connection(self):
        inner = self.smuggled()
        for head in (b"POST /api/apply HTTP/1.1\r\nHost: 127.0.0.1\r\n",        # 401
                     b"POST /api/apply HTTP/1.1\r\nHost: evil.example\r\n",     # 403
                     b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n",         # GET with a body
                     b"POST /nothing HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer "
                     + self.TOKEN.encode() + b"\r\n"):                          # 400, no X-Z640-Bios
            out = self.raw(head + b"Content-Length: %d\r\n\r\n" % len(inner) + inner)
            self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)
            self.assertIn(b"Connection: close", out)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_transfer_encoding_and_missing_length_are_refused(self):
        inner = self.smuggled()
        chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(inner), inner)
        out = self.raw(b"POST /api/apply HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n"
                       + chunked)
        self.assertTrue(out.startswith(b"HTTP/1.1 400 "), out)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)
        out = self.raw(b"POST /api/apply HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n" + inner)
        self.assertTrue(out.startswith(b"HTTP/1.1 411 "), out)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)
        out = self.raw(b"POST /api/apply HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n"
                       b"Content-Length: 0\r\n\r\n{}" + inner)
        self.assertTrue(out.startswith(b"HTTP/1.1 400 "), out)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1, out)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_read_body_keeps_the_connection(self):
        """The fix closes only when it must: a request whose body was read
        leaves the connection open for the next one."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"X-Z640-Bios": "1", "Content-Type": "application/json",
             "Authorization": "Bearer " + self.TOKEN}
        for _ in range(2):
            conn.request("POST", "/api/check", body=json.dumps({"changes": {"Fast Boot": "Enable"}}),
                         headers=h)
            res = conn.getresponse()
            res.read()
            self.assertEqual(res.status, 200)
            self.assertNotEqual(res.getheader("Connection"), "close")
        conn.close()

    def test_export_download_and_static_files(self):
        code, raw, headers = self.call("/api/export?format=ascii&redact=1")
        self.assertEqual(code, 200)
        self.assertIn(b"Headless Boot\n\tDisable\n\t*Enable\n", raw)
        self.assertNotIn(b"Serial Number", raw)
        self.assertIn("attachment", headers["Content-Disposition"])
        for path in ("/", "/app.js", "/app.css"):
            code, _, headers = self.call(path, token=None)
            self.assertEqual(code, 200)
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(self.call("/../z640bios/server.py", token=None)[0], 404)

    def test_presets_over_http(self):
        self.assertEqual(self.call("/api/presets", token=None)[0], 401)
        code, out, _ = self.call("/api/presets")
        self.assertEqual(code, 200)
        headless = next(p for p in out["presets"] if p["id"] == "headless")
        self.assertEqual(len(headless["plan"]["changes"]), 1)
        code, out, _ = self.call("/api/presets", {"name": "Mine", "values": {"Fast Boot": "Enable"}})
        self.assertEqual((code, out["id"]), (200, "mine"))
        self.assertEqual(self.call("/api/presets", {"name": "Mine", "values": {"Fast Boot": "Enable"}})[0], 400)
        self.assertEqual(self.call("/api/presets", {"name": "Bad", "values": {"Fast Boot": "No"}})[0], 400)
        code, raw, headers = self.call("/api/preset-export?id=mine&format=ascii")
        self.assertEqual(raw, b"Fast Boot\n\tDisable\n\t*Enable\n")
        self.assertIn("mine.HPSETUP.TXT", headers["Content-Disposition"])
        self.assertEqual(self.call("/api/preset-export?id=../token")[0], 400)
        self.assertEqual(self.call("/api/presets/delete", {"id": "headless"})[0], 400)
        self.assertEqual(self.call("/api/presets/delete", {"id": "mine"})[0], 200)
        self.assertEqual(self.value("Fast Boot"), "Disable")
        self.assertTrue(all(s["help"] for s in self.call("/api/state")[1]["settings"]))

    def test_reboot_is_off_unless_enabled(self):
        self.assertEqual(self.call("/api/reboot", {"confirm": "reboot"})[0], 403)

    def test_token_file_is_tightened(self):
        path = os.path.join(self.tmp.name, "token")
        with open(path, "w") as fh:
            fh.write(self.TOKEN + "\n")
        os.chmod(path, 0o644)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(load_or_create_token(path), self.TOKEN)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.path)


class ProxyTests(Base):
    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.tmp.name, "web.sock")
        self.start(os.getuid())

    def start(self, uid, **kw):
        if getattr(self, "httpd", None):
            self.stop()
        self.app = App(self.fw, self.state, proxy_uid=uid, cache_seconds=0, **kw)
        self.httpd = make_server(self.app, "unix:" + self.sock, quiet=True)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None

    def tearDown(self):
        if self.httpd:
            self.stop()
        super().tearDown()

    def call(self, path, body=None, user="alice", headers=None):
        h = {"Host": "site.example"}
        if body is not None:
            h.update({"X-Z640-Bios": "1", "Content-Type": "application/json"})
        if user:
            h["X-Forwarded-User"] = user
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        conn = _UnixConnection(self.sock)
        try:
            conn.request("GET" if body is None else "POST", path, headers=h,
                         body=None if body is None else json.dumps(body))
            res = conn.getresponse()
            raw = res.read()
            ctype = res.getheader("Content-Type", "")
            return res.status, (json.loads(raw) if "json" in ctype else raw), res
        finally:
            conn.close()

    def test_socket_is_private(self):
        self.assertEqual(os.stat(self.sock).st_mode & 0o777, 0o600)

    def test_actor_reaches_state_session_and_history(self):
        self.assertEqual(self.call("/api/session")[1],
                         {"authenticated": True, "embedded": True, "actor": "alice"})
        state = self.call("/api/state")[1]
        self.assertEqual((state["embedded"], state["actor"]), (True, "alice"))
        code, out, _ = self.call("/api/apply", {"changes": {"Fast Boot": "Enable"}})
        self.assertEqual(code, 200, out)
        entry = self.state.history()[0]
        self.assertEqual((entry["actor"], entry["source"]), ("alice", "web alice"))
        self.assertEqual(self.call("/api/state")[1]["pending"][0]["source"], "web alice")

    def test_a_name_outside_ascii_is_read_as_utf8(self):
        # "ł" is C5 82 in UTF-8; read as Latin-1 the second byte is a control
        # character and the person would be refused.
        self.assertEqual(self.call("/api/session", user="Bartłomiej".encode())[1]["actor"], "Bartłomiej")
        self.assertEqual(self.call("/api/session", user=b"\xff\xfe")[0], 401)

    def test_forwarded_user_is_required(self):
        for user in (None, "", "x" * 129, "bob\x01"):
            code, _, _ = self.call("/api/state", user=user)
            self.assertEqual(code, 401, repr(user))
        self.assertEqual(self.call("/", user=None)[0], 401)
        self.assertEqual(self.call("/api/apply", {"changes": {"Fast Boot": "Enable"}}, user=None)[0], 401)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_wrong_peer_is_refused(self):
        self.start(os.getuid() + 1)
        code, _, res = self.call("/api/state")
        self.assertEqual(code, 403)
        self.assertEqual(res.getheader("Connection"), "close")
        self.assertEqual(self.call("/api/apply", {"changes": {"Fast Boot": "Enable"}})[0], 403)
        self.assertEqual(self.value("Fast Boot"), "Disable")

    def test_no_login_and_no_host_list(self):
        self.assertEqual(self.call("/api/login", {"token": "x" * 40})[0], 404)
        self.assertEqual(self.call("/api/logout", {})[0], 404)
        self.assertEqual(self.call("/api/state", headers={"Host": "anything.example"})[0], 200)

    def test_origin_is_checked_against_the_forwarded_host(self):
        change = {"changes": {"Fast Boot": "Enable"}}
        fwd = {"X-Forwarded-Host": "site.example:8443"}
        self.assertEqual(self.call("/api/check", change, headers=dict(fwd, Origin="https://evil.example"))[0], 400)
        self.assertEqual(self.call("/api/check", change, headers=dict(fwd, Origin="https://site.example"))[0], 400)
        self.assertEqual(self.call("/api/check", change, headers=dict(fwd, Origin="https://site.example:8443"))[0], 200)
        self.assertEqual(self.call("/api/check", change, headers={"Origin": "https://site.example"})[0], 200)
        self.assertEqual(self.call("/api/check", change, headers={"X-Z640-Bios": None})[0], 400)

    def test_frame_headers_follow_the_mode(self):
        _, _, res = self.call("/")
        self.assertEqual(res.getheader("X-Frame-Options"), "SAMEORIGIN")
        self.assertIn("frame-ancestors 'self'", res.getheader("Content-Security-Policy"))
        self.start(os.getuid(), frame_ancestors="none")
        _, _, res = self.call("/")
        self.assertEqual(res.getheader("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", res.getheader("Content-Security-Policy"))

    def test_stale_socket_is_replaced_but_other_files_are_not(self):
        self.stop()  # leaves the socket file behind
        self.start(os.getuid())
        self.assertEqual(self.call("/api/session")[0], 200)
        self.stop()
        os.unlink(self.sock)
        with open(self.sock, "w") as fh:
            fh.write("not a socket")
        with self.assertRaises(OSError):
            self.start(os.getuid())


class ServeCommandTests(unittest.TestCase):
    def run_main(self, *args):
        from z640bios.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit) as cm:
                main(["--sysfs", fake.build(os.path.join(d, "bios")), "--state-dir",
                      os.path.join(d, "state"), "serve", *args])
            self.assertFalse(os.path.exists(os.path.join(d, "state", "token")))
        return str(cm.exception.code)

    def test_behind_proxy_needs_a_socket_and_a_user(self):
        import pwd
        me = pwd.getpwuid(os.getuid()).pw_name
        self.assertIn("--behind-proxy needs", self.run_main("--behind-proxy", "--proxy-user", me))
        self.assertIn("--behind-proxy needs", self.run_main("--behind-proxy", "--listen", "unix:/nonexistent/x"))
        self.assertIn("--behind-proxy needs", self.run_main("--behind-proxy", "--listen", "127.0.0.1",
                                                            "--proxy-user", me))


if __name__ == "__main__":
    unittest.main()
