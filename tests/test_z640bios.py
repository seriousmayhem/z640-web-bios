import errno
import json
import os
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
from z640bios import catalog, core, hpsetup  # noqa: E402
from z640bios.firmware import PLACEHOLDER_CREDENTIAL, Firmware, ValidationError  # noqa: E402
from z640bios.server import App, make_server  # noqa: E402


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
        out = core.apply(self.fw, self.state, {"Headless Boot": "Disable"}, confirm_risky=True)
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
        code, out, _ = self.call("/api/apply", {"changes": {"Headless Boot": "Disable"}})
        self.assertEqual(code, 409)
        self.assertIn("Headless Boot", out["risks"])
        code, out, _ = self.call("/api/apply", {"changes": {"Fast Boot": "Enable"}})
        self.assertEqual(code, 200)
        self.assertTrue(out["results"][0]["ok"])
        self.assertEqual(self.value("Fast Boot"), "Enable")
        code, hist, _ = self.call("/api/history")
        self.assertEqual(hist["history"][0]["name"], "Fast Boot")
        self.assertEqual(len(hist["snapshots"]), 1)
        self.assertEqual(self.call("/api/state")[1]["changed_since_boot"], ["Fast Boot"])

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

    def test_reboot_is_off_unless_enabled(self):
        self.assertEqual(self.call("/api/reboot", {"confirm": "reboot"})[0], 403)


if __name__ == "__main__":
    unittest.main()
