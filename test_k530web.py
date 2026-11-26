"""Tests for the local web interface, against the simulated keyboard.

Run:  python3 -B -m unittest -v test_k530web
"""
import json
import threading
import unittest
import urllib.error
import urllib.request

import k530ctl as k
import k530web as w
import protocol as p
from test_k530ctl import SimLink

TOKEN = "t0ken-for-tests"


class WebBase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        k.BACKUP_DIR = self.tmp.name
        self.sim = SimLink()
        self.httpd, self.api, self.port = w.make_server(self.sim, TOKEN, port=0)
        self.thread = threading.Thread(target=lambda: self.httpd.serve_forever(poll_interval=0.02), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.base = f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, path, body=None, headers=None, method=None, token=TOKEN, host=None):
        h = {"X-K530-Token": token} if token is not None else {}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        if host:
            h["Host"] = host
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}") if "json" in r.headers.get("Content-Type", "") else r.read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")


class SecurityTests(WebBase):
    def test_no_token_is_refused(self):
        self.assertEqual(self.call("/api/state", token=None)[0], 403)

    def test_wrong_token_is_refused(self):
        self.assertEqual(self.call("/api/state", token="nope")[0], 403)

    def test_foreign_host_header_is_refused(self):  # DNS rebinding
        self.assertEqual(self.call("/api/state", host="evil.example:80")[0], 403)

    def test_foreign_origin_is_refused(self):
        code, _ = self.call("/api/effect", {"effect": 6}, headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 403)
        self.assertEqual(self.sim.writes(), [])

    def test_post_needs_json_content_type(self):
        req = urllib.request.Request(self.base + "/api/effect", data=b"effect=6", method="POST",
                                     headers={"X-K530-Token": TOKEN,
                                              "Content-Type": "application/x-www-form-urlencoded"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 415)
        self.assertEqual(self.sim.writes(), [])

    def test_page_needs_the_token_in_the_url(self):
        self.assertEqual(self.call("/", token=None)[0], 403)
        code, body = self.call("/?t=" + TOKEN, token=None)
        self.assertEqual(code, 200)
        self.assertIn(b"Redragon K530", body)

    def test_oversized_body_is_refused(self):
        code, _ = self.call("/api/effect", {"effect": 6, "pad": "x" * 5000})
        self.assertEqual(code, 413)

    def test_listens_on_localhost_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")


class ReadTests(WebBase):
    def test_state(self):
        code, st = self.call("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(st["usb_id"], "0c45:5004")
        self.assertEqual(len(st["profiles"]), 3)
        self.assertEqual(st["profiles"][0]["effect"], 4)
        self.assertEqual(st["profiles"][0]["speed"], 2)
        self.assertEqual(len(st["effects"]), 19)
        self.assertFalse([e for e in st["effects"] if e["n"] == 20][0]["supported"])

    def test_keymap(self):
        code, km = self.call("/api/keymap?profile=0")
        self.assertEqual(code, 200)
        self.assertTrue([s for s in km["slots"] if s["idx"] == 37 and "pageup" in s["text"]])

    def test_keymap_bad_profile(self):
        self.assertEqual(self.call("/api/keymap?profile=7")[0], 400)

    def test_reads_do_not_write(self):
        self.call("/api/state")
        self.call("/api/keymap?profile=1")
        self.assertEqual(self.sim.writes(), [])


class WriteTests(WebBase):
    def test_effect_tested_needs_no_flag(self):
        code, res = self.call("/api/effect", {"effect": 6})
        self.assertEqual((code, res["ok"]), (200, True))
        self.assertEqual(self.sim.config[0], 6)

    def test_untested_effect_needs_the_experimental_flag(self):
        code, res = self.call("/api/effect", {"effect": 1})
        self.assertFalse(res["ok"])
        self.assertEqual(self.sim.writes(), [])
        code, res = self.call("/api/effect", {"effect": 1, "experimental": True})
        self.assertTrue(res["ok"])

    def test_bad_values_are_rejected_before_touching_the_keyboard(self):
        for path, body in (("/api/effect", {"effect": 99}), ("/api/brightness", {"level": 9}),
                           ("/api/brightness", {"level": True}), ("/api/speed", {"level": "2"}),
                           ("/api/color", {"color": "red"}), ("/api/profile", {"number": 5}),
                           ("/api/effect", {"effect": 6, "profile": 9}),
                           ("/api/effect", {"effect": 6, "try_seconds": 9999}),
                           ("/api/map", {"target": "", "action": ""}), ("/api/nope", {})):
            self.assertEqual(self.call(path, body)[0], 400, path)
        self.assertEqual(self.sim.writes(), [])

    def test_coastal_cannot_be_set(self):
        code, res = self.call("/api/effect", {"effect": 20, "experimental": True})
        self.assertFalse(res["ok"])
        self.assertEqual(self.sim.writes(), [])

    def test_brightness_and_speed(self):
        self.call("/api/brightness", {"level": 1})
        self.call("/api/speed", {"level": 4})
        self.assertEqual((self.sim.config[1], self.sim.config[2]), (1, 0))

    def test_color(self):
        res = self.call("/api/color", {"color": "#0a141e", "experimental": True})[1]
        self.assertTrue(res["ok"])
        self.assertEqual(bytes(self.sim.config[4:8]), bytes([0, 10, 20, 30]))

    def test_map_changes_one_entry_and_reports_in_the_log(self):
        res = self.call("/api/map", {"target": "37", "action": "media:playpause",
                                     "experimental": True, "profile": 0})[1]
        self.assertTrue(res["ok"])
        self.assertIn("PASS", res["log"])
        self.assertEqual(bytes(self.sim.keymap[0][111:114]), bytes([3, 0xCD, 0]))

    def test_map_without_experimental_flag_is_refused(self):
        res = self.call("/api/map", {"target": "37", "action": "key:a"})[1]
        self.assertFalse(res["ok"])
        self.assertEqual(self.sim.writes(), [])

    def test_try_mode_undoes(self):
        slept = []
        real = k.time.sleep
        k.time.sleep = lambda s: slept.append(s)
        self.addCleanup(lambda: setattr(k.time, "sleep", real))
        before = bytes(self.sim.config)
        res = self.call("/api/brightness", {"level": 1, "try_seconds": 5})[1]
        self.assertTrue(res["ok"])
        self.assertIn("undone", res["log"])
        self.assertEqual(slept, [5.0])
        self.assertEqual(bytes(self.sim.config), before)

    def test_failed_write_rolls_back_and_reports_failure(self):
        before = bytes(self.sim.config)
        self.sim.corrupt_count = 1
        res = self.call("/api/effect", {"effect": 6})[1]
        self.assertFalse(res["ok"])
        self.assertIn("rolled back", res["log"])
        self.assertEqual(bytes(self.sim.config), before)

    def test_backup_and_restore(self):
        self.call("/api/backup", {})
        names = self.call("/api/backups")[1]["backups"]
        self.assertEqual(len(names), 1)
        original = bytes(self.sim.config)
        self.call("/api/effect", {"effect": 6})
        res = self.call("/api/restore", {"file": names[0], "experimental": True})[1]
        self.assertTrue(res["ok"])
        self.assertEqual(bytes(self.sim.config), original)

    def test_restore_refuses_paths_outside_the_backup_folder(self):
        for name in ("../etc/passwd", "/etc/passwd", "k530-x/../../y.json", "other.json", ""):
            code, _ = self.call("/api/restore", {"file": name, "experimental": True})
            self.assertEqual(code, 400, name)
        self.assertEqual(self.sim.writes(), [])

    def test_profile_switch(self):
        res = self.call("/api/profile", {"number": 2, "experimental": True})[1]
        self.assertTrue(res["ok"])
        self.assertEqual(self.sim.struct[10], 2)

    def test_requests_are_serialised(self):
        results = []
        def go(level):
            results.append(self.call("/api/brightness", {"level": level})[1]["ok"])
        threads = [threading.Thread(target=go, args=(i % 5,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertTrue(all(results))


if __name__ == "__main__":
    unittest.main()
