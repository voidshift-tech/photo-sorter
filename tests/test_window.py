"""Running without a black window: a sharp folder picker, a Quit button and a second launch."""
import contextlib
import io
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from unittest import mock

import common
import mover
import server
from tests import helpers
from tests.test_server import JobTest, ServerCase


class PickerSharpTest(helpers.TempCase):
    def test_picker_handles_screen_scaling(self):
        """Without this Windows stretches the folder dialog on a 125% screen and it looks blurry."""
        spy = ("import ctypes, sys, tkinter.filedialog as f\n"
               "def fake(**k):\n"
               "    a = ctypes.c_int(-1)\n"
               "    ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(a))\n"
               "    sys.stderr.write(str(a.value))\n"
               "    return ''\n"
               "f.askdirectory = fake\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", spy + server._PICKER, "title"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "2")  # aware of each screen's own scaling


class QuitTest(ServerCase):
    def answers(self):
        try:
            return self.get("/api/state").status == 200
        except OSError:
            return False

    def test_quit_stops_the_app(self):
        self.assertEqual(self.post("/api/quit", {}).status, 200)
        self.assertTrue(self.httpd.app.quit_done.wait(10))  # serving has stopped

    def test_quit_needs_the_page(self):
        self.assertEqual(self.post("/api/quit", {}, token=False).status, 403)
        self.assertEqual(self.post("/api/quit", {}, origin="http://example.com").status, 403)
        self.assertTrue(self.answers())


class QuitDuringJobTest(JobTest):
    def test_quit_refused_while_files_are_moving(self):
        release, started = threading.Event(), threading.Event()
        real_move = mover.move

        def slow_move(plan, **options):
            started.set()
            release.wait(30)
            return real_move(plan, **options)

        self.addCleanup(release.set)
        with mock.patch("mover.move", slow_move):
            self.assertEqual(self.post("/api/move", {}).status, 200)
            self.assertTrue(started.wait(10))
            self.assertEqual(self.assert_plain_error(self.post("/api/quit", {}), 409), server.BUSY)
            release.set()
            self.assertIsNone(self.wait_job()["job"]["error"])

    def test_nothing_starts_once_quitting(self):
        self.httpd.app.quitting = True
        self.assert_plain_error(self.post("/api/move", {}), 409)
        self.assertTrue(self.photo.exists())


del JobTest  # imported only to be extended; its own tests run in test_server


class SecondLaunchTest(ServerCase):
    def test_second_launch_opens_the_page_already_running(self):
        with mock.patch.dict(os.environ, {"PORT": str(self.port)}), \
                mock.patch("webbrowser.open") as opened, mock.patch("server.say") as said:
            self.assertEqual(server.main([]), 0)
        opened.assert_called_once_with(f"http://127.0.0.1:{self.port}/")
        said.assert_not_called()

    def test_port_taken_by_something_else_is_said(self):
        with mock.patch.dict(os.environ, {"PORT": str(self.port)}), \
                mock.patch("server.already_running", return_value=False), \
                mock.patch("webbrowser.open") as opened, mock.patch("server.say") as said:
            self.assertEqual(server.main([]), 1)
        opened.assert_not_called()
        self.assertIn("in use", said.call_args[0][0])


class NoWindowTest(helpers.TempCase):
    def test_message_box_when_there_is_no_window(self):
        with mock.patch.object(sys, "stderr", None), mock.patch("server._message_box") as box:
            server.say("Port 1 is in use.")
        box.assert_called_once_with("Port 1 is in use.")

    def test_printed_when_there_is_a_window(self):
        with contextlib.redirect_stderr(io.StringIO()) as out, mock.patch("server._message_box") as box:
            server.say("hello")
        self.assertEqual(out.getvalue(), "hello\n")
        box.assert_not_called()

    def test_start_bat_leaves_no_window_open(self):
        text = (common.ROOT / "start.bat").read_text(encoding="ascii")
        self.assertIn('start "" ".venv\\Scripts\\pythonw.exe" scripts\\server.py %*', text)

    def test_app_runs_under_pythonw(self):
        """The real thing: no console, so no standard streams. It must serve and quit."""
        import http.client
        import re
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        windowless = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        proc = subprocess.Popen([windowless, "-B", os.fspath(common.ROOT / "scripts" / "server.py"), "--no-browser"],
                                env={**os.environ, "PORT": str(port)})
        self.addCleanup(lambda: proc.poll() is None and proc.kill())

        def call(method, path, headers=None, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                reply = conn.getresponse()
                return reply.status, reply.read().decode("utf-8")
            finally:
                conn.close()

        deadline = time.monotonic() + 30
        while True:
            try:
                status, page = call("GET", "/")
                break
            except OSError:
                self.assertLess(time.monotonic(), deadline, "the app did not start")
                time.sleep(0.2)
        self.assertEqual(status, 200)
        token = re.search(r'name="ps-token" content="([^"]+)"', page)[1]
        status, _ = call("POST", "/api/quit", {"X-PS-Token": token, "Origin": f"http://127.0.0.1:{port}",
                                               "Content-Type": "application/json"}, "{}")
        self.assertEqual(status, 200)
        self.assertEqual(proc.wait(20), 0)


class QuitButtonTest(helpers.TempCase):
    def test_page_has_a_quit_button_that_asks_the_app_to_stop(self):
        page = (common.ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        script = (common.ROOT / "dashboard" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="btnQuit"', page)
        self.assertIn('$("btnQuit").onclick = confirmQuit', script)
        self.assertIn('api("/api/quit", {})', script)
