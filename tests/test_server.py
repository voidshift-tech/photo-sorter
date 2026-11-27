"""Tests for the local server: request rules, routes and jobs. Each test runs its own server on port 0."""
import ctypes
import http.client
import json
import os
import re
import socket
import stat
import subprocess
import threading
import time
from pathlib import Path
from unittest import mock

from PIL import Image

import common
import mover
import safety
import server
from tests import helpers

OFFLINE = stat.FILE_ATTRIBUTE_OFFLINE
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'",
}


def set_offline(path):
    kernel32 = ctypes.windll.kernel32
    if not kernel32.SetFileAttributesW(str(path), kernel32.GetFileAttributesW(str(path)) | OFFLINE):
        raise OSError(f"could not set attributes on {path}")


class Response:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        return json.loads(self.body)

    def header(self, name):
        return self.headers.get(name.casefold())


class ServerCase(helpers.TempCase):
    """A server on a free port, in a thread, with app data in the test's scratch folder."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"PHOTOSORTER_FAKE_CLIP": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.data = common.data_root()
        self.httpd = server.make_server(0)
        self.port = self.httpd.server_address[1]
        self.token = self.httpd.app.token
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            self.httpd.shutdown()
            self.httpd.server_close()  # also stops a running job and its subprocess
            thread.join(10)

        self.addCleanup(stop)

    @property
    def host(self):
        return f"127.0.0.1:{self.port}"

    def request(self, method, path, body=None, *, host=None, token=True, origin=True, headers=(),
                data=None, content_type="application/json") -> Response:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for value in ([self.host] if host is None else host if isinstance(host, list) else [host]):
                conn.putheader("Host", value)
            if token is True:
                conn.putheader("X-PS-Token", self.token)
            elif token:
                conn.putheader("X-PS-Token", token)
            if method == "POST":
                if origin is True:
                    conn.putheader("Origin", f"http://{self.host}")
                elif origin:
                    conn.putheader("Origin", origin)
                if content_type:
                    conn.putheader("Content-Type", content_type)
                if data is None:
                    data = json.dumps({} if body is None else body).encode("utf-8")
                if not any(name.casefold() == "content-length" for name, _ in headers):
                    conn.putheader("Content-Length", str(len(data)))
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders(data if method == "POST" else None)
            resp = conn.getresponse()
            body_bytes = resp.read()
            return Response(resp.status, {k.casefold(): v for k, v in resp.getheaders()}, body_bytes)
        finally:
            conn.close()

    def get(self, path, **options):
        return self.request("GET", path, **options)

    def post(self, path, body=None, **options):
        return self.request("POST", path, body, **options)

    def state(self):
        response = self.get("/api/state")
        self.assertEqual(response.status, 200, response.body)
        return response.json()

    def wait_job(self, seconds=180):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            state = self.state()
            if not state["job"]["running"]:
                return state
            time.sleep(0.1)
        self.fail("the job did not finish")

    def assert_plain_error(self, response, status):
        self.assertEqual(response.status, status, response.body)
        text = response.body.decode("utf-8")
        self.assertNotIn("Traceback", text)
        self.assertNotIn('File "', text)
        return response.json()["error"] if response.header("Content-Type").startswith("application/json") else text

    def write_current(self, files, source, library, run="20260101-000000-abcd", items=()):
        """An inventory and a plan as a sort would leave them, without running one."""
        current = self.data / "current"
        current.mkdir(parents=True, exist_ok=True)
        common.save(current / "inventory.json", {"files": files, "skipped": [], "online_only": 0})
        common.save(current / "plan.json", {"run": run, "source": str(source), "library": str(library),
                                            "items": list(items), "left": []})
        common.save(self.data / "settings.json", {"source": str(source), "library": str(library),
                                                  "libraries": [str(library)]})


def record(number, path):
    path = Path(path)
    return {"id": number, "path": str(path), "name": path.name, "ext": path.suffix.casefold(),
            "kind": "video" if path.suffix.casefold() in common.VID else "photo", "companion_of": None}


class HostTest(ServerCase):
    def test_wrong_host_refused_get_head_post(self):
        port = self.port
        bad_hosts = [
            "evil.example", "127.0.0.1", "localhost", f"127.0.0.1:{port + 1}", f"localhost.:{port}",
            f"127.0.0.1.:{port}", f"[::1]:{port}", f"127.0.0.1:{port}.", f"LOCALHOST:{port}",
            f"127.0.0.1:{port} ", f"evil.example:{port}", f"127.1:{port}", f"0x7f000001:{port}",
            [f"127.0.0.1:{port}", "evil.example"], [], "",
        ]
        for host in bad_hosts:
            for method, path in (("GET", "/"), ("HEAD", "/"), ("GET", "/api/state"), ("POST", "/api/move"),
                                 ("OPTIONS", "/"), ("PUT", "/api/move"), ("BREW", "/")):
                with self.subTest(host=host, method=method, path=path):
                    response = self.request(method, path, host=host)
                    self.assertEqual(response.status, 403, response.body)
                    if method != "HEAD":
                        self.assertNotIn(self.token.encode(), response.body)
        for host in (f"127.0.0.1:{port}", f"localhost:{port}"):
            with self.subTest(good=host):
                self.assertEqual(self.request("GET", "/", host=host).status, 200)
                self.assertEqual(self.request("HEAD", "/", host=host).status, 200)
                self.assertEqual(self.request("GET", "/api/state", host=host).status, 200)

    def test_absolute_form_and_odd_paths_refused(self):
        for path in (f"http://{self.host}/api/state", f"http://evil.example/api/state", "*", "api/state",
                     "//api/state", "/\\api/state", "\\api\\state"):
            with self.subTest(path=path):
                response = self.get(path)
                self.assertIn(response.status, (400, 404), response.body)
                self.assertNotIn(b'"job"', response.body)

    def test_other_methods_refused(self):
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
            with self.subTest(method=method):
                response = self.request(method, "/api/state")
                self.assertEqual(response.status, 405)
                self.assertIsNone(response.header("Access-Control-Allow-Origin"))

    def test_security_headers_on_every_response(self):
        responses = [self.get("/"), self.get("/app.js"), self.get("/api/state"), self.get("/nothing"),
                     self.get("/api/state", token=False), self.get("/", host="evil.example"),
                     self.post("/api/peek", {"source": ""}), self.request("HEAD", "/")]
        for response in responses:
            with self.subTest(status=response.status):
                for name, value in SECURITY_HEADERS.items():
                    self.assertEqual(response.header(name), value)
                self.assertIsNone(response.header("Access-Control-Allow-Origin"))


class TokenTest(ServerCase):
    def test_missing_token_refused(self):
        (self.data / "current" / "thumbs").mkdir(parents=True)
        Image.new("RGB", (8, 8), (1, 2, 3)).save(self.data / "current" / "thumbs" / "0.jpg")
        for token in (False, "", "wrong", self.token + "x", self.token[:-1], "é" * 8):
            with self.subTest(token=token):
                self.assert_plain_error(self.get("/api/state", token=token), 403)
                self.assert_plain_error(self.get("/api/plan", token=token), 403)
                self.assert_plain_error(self.post("/api/move", {}, token=token), 403)
                self.assert_plain_error(self.get("/media/thumbs/0.jpg", token=token), 403)
        # /api/* other than /api/file takes the header only, never the query.
        self.assert_plain_error(self.get(f"/api/state?t={self.token}", token=False), 403)
        self.assert_plain_error(self.post(f"/api/move?t={self.token}", {}, token=False), 403)
        # Pictures may carry it in the query, once.
        response = self.get(f"/media/thumbs/0.jpg?t={self.token}", token=False)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header("Content-Type"), "image/jpeg")
        self.assert_plain_error(self.get(f"/media/thumbs/0.jpg?t={self.token}&t=x", token=False), 403)
        self.assert_plain_error(self.get("/media/thumbs/0.jpg?t=wrong", token=False), 403)
        self.assertEqual(self.get("/media/thumbs/0.jpg").status, 200)

    def test_page_carries_token_and_other_tokens_differ(self):
        page = self.get("/", token=False)
        self.assertEqual(page.status, 200)
        self.assertEqual(page.header("Content-Type"), "text/html; charset=utf-8")
        self.assertIn(f'<meta name="ps-token" content="{self.token}">'.encode(), page.body)
        self.assertEqual(self.get("/index.html", token=False).body, page.body)
        other = server.make_server(0)
        try:
            self.assertNotEqual(other.app.token, self.token)
            self.assertGreaterEqual(len(self.token), 32)
        finally:
            other.server_close()

    def test_token_never_logged(self):
        written = []
        with mock.patch("sys.stderr") as err:
            err.write.side_effect = written.append
            self.get(f"/media/thumbs/0.jpg?t={self.token}", token=False)
            self.get("/api/state")
            self.get("/api/file/0?t=" + self.token, token=False)
        self.assertNotIn(self.token, "".join(map(str, written)))


class OriginTest(ServerCase):
    def test_foreign_or_missing_origin_refused(self):
        port = self.port
        for origin in (False, "null", "http://evil.example", f"http://127.0.0.1:{port + 1}", f"https://{self.host}",
                       f"http://{self.host}/", f"http://localhost.:{port}", f"http://{self.host}.evil.example"):
            with self.subTest(origin=origin):
                self.assert_plain_error(self.post("/api/peek", {"source": str(self.tmp)}, origin=origin), 403)
        two = self.post("/api/peek", {"source": str(self.tmp)}, origin=False,
                        headers=[("Origin", f"http://{self.host}"), ("Origin", "http://evil.example")])
        self.assert_plain_error(two, 403)
        for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            with self.subTest(good=origin):
                response = self.post("/api/peek", {"source": "relative\\folder"}, origin=origin)
                self.assert_plain_error(response, 400)  # past the gate; the folder itself is refused

    def test_bad_bodies_refused_plainly(self):
        for content_type in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data",
                             "application/jsonx"):
            with self.subTest(content_type=content_type):
                self.assert_plain_error(self.post("/api/peek", {"source": "x"}, content_type=content_type), 415)
        self.assertEqual(self.post("/api/peek", {"source": "x"}, content_type="application/json; charset=utf-8").status, 400)
        cases = {
            b"{": 400, b"[1, 2]": 400, b'"text"': 400, b"\xff\xfe": 400, b"[" * 100000 + b"]" * 100000: 400,
            b'{"source": NaN}': 400,
        }
        for data, status in cases.items():
            with self.subTest(data=data[:20]):
                self.assert_plain_error(self.post("/api/peek", data=data), status)
        for length, status in (("-1", 400), ("abc", 400), ("+2", 400), ("2_0", 400), ("0x2", 400),
                               ("99999999999", 413), (str(2 * 1024 * 1024), 413)):
            with self.subTest(length=length):
                response = self.post("/api/peek", data=b"{}", headers=[("Content-Length", length)])
                self.assert_plain_error(response, status)
        response = self.post("/api/peek", data=b"{}", headers=[("Content-Length", "2"), ("Content-Length", "2")])
        self.assert_plain_error(response, 400)
        response = self.post("/api/peek", data=b"{}", headers=[("Transfer-Encoding", "chunked")])
        self.assert_plain_error(response, 400)
        self.assert_plain_error(self.post("/api/nothing", {}), 404)
        self.assert_plain_error(self.post("/", {}), 404)

    def test_slow_client_does_not_block_others(self):
        slow = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(slow.close)
        slow.sendall(f"POST /api/peek HTTP/1.1\r\nHost: {self.host}\r\n".encode())
        started = time.monotonic()
        self.assertEqual(self.get("/api/state").status, 200)
        self.assertLess(time.monotonic() - started, 5)


class StaticTest(ServerCase):
    def test_static_traversal_404(self):
        for path in ("/../scripts/server.py", "/%2e%2e/", "/%2e%2e/scripts/server.py", "/..%2fscripts%2fserver.py",
                     "/..%5cscripts%5cserver.py", "/dashboard/app.js", "/app.js/", "/APP.JS", "/app.js.",
                     "/app.js%00", "/scripts/server.py", "/LICENSE", "/categories.json", "/.git/config",
                     "/data/inventory.json", "/peek/0.jpg", "/media/thumbs/../../../LICENSE", "/media/%2e%2e/x.jpg",
                     "/media/thumbs/0.jpg/..", "/media/other/0.jpg", "/media/thumbs/-1.jpg", "/media/thumbs/1e3.jpg",
                     "/media/thumbs/%D9%A1.jpg", "/api/file/../0",
                     "/api/file/%30", "/api/file/-1", "/api/file/0x1"):
            with self.subTest(path=path):
                response = self.get(path)
                self.assertIn(response.status, (400, 404), response.body)
                self.assertNotIn(b"import ", response.body)
                self.assertNotIn(b"MIT License", response.body)
        for name, kind in (("app.js", "text/javascript; charset=utf-8"), ("app.css", "text/css; charset=utf-8"),
                           ("components.css", "text/css; charset=utf-8"), ("tokens.css", "text/css; charset=utf-8")):
            with self.subTest(name=name):
                response = self.get("/" + name, token=False)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.header("Content-Type"), kind)
                self.assertEqual(response.body, (common.ROOT / "dashboard" / name).read_bytes())
        self.assertEqual(self.request("HEAD", "/app.js").body, b"")

    def test_3d_modules_served_exactly(self):
        for name in ("stage3d.js", "vendor/three.module.js", "vendor/three.core.js"):
            with self.subTest(name=name):
                response = self.get("/" + name, token=False)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.header("Content-Type"), "text/javascript; charset=utf-8")
                self.assertEqual(response.body, (common.ROOT / "dashboard" / name).read_bytes())
                for header, value in SECURITY_HEADERS.items():
                    self.assertEqual(response.header(header), value)
        for path in ("/vendor/", "/vendor", "/vendor/three.module.js/", "/vendor/../app.js", "/vendor/%2e%2e/app.js",
                     "/dashboard/vendor/three.core.js", "/VENDOR/three.core.js", "/vendor/three.js",
                     "/vendor/three.module.min.js", "/preview-3d/main.js", "/main.js", "/Stage3d.js",
                     "/vendor\\three.core.js", "/stage3d.js/"):
            with self.subTest(path=path):
                response = self.get(path)
                self.assertIn(response.status, (400, 404), response.body)
                self.assertNotIn(b"import ", response.body)

    def test_every_module_import_is_served(self):
        """A module import the server does not serve would only show as a blank 3D view."""
        served = {route.lstrip("/") for route in server.STATIC}
        pending, seen = ["stage3d.js"], set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            self.assertIn(name, served)
            text = (common.ROOT / "dashboard" / name).read_text(encoding="utf-8")
            for found in re.finditer(r"""(?:\bfrom\s*|\bimport\s*\(?\s*)["']([^"']+)["']""", text):
                target = os.path.normpath(os.path.join(os.path.dirname(name), found[1])).replace("\\", "/")
                self.assertFalse(target.startswith(".."), found[1])
                pending.append(target)
        app = (common.ROOT / "dashboard" / "app.js").read_text(encoding="utf-8")
        for found in re.finditer(r"""\bimport\(\s*["']\./([^"']+)["']""", app):
            self.assertIn(found[1], served)
        self.assertEqual(seen, {"stage3d.js", "vendor/three.module.js", "vendor/three.core.js"})

    def test_vendor_files_keep_their_licence_header(self):
        for name in ("three.module.js", "three.core.js"):
            with self.subTest(name=name):
                head = (common.ROOT / "dashboard" / "vendor" / name).read_text(encoding="utf-8")[:200]
                self.assertIn("SPDX-License-Identifier: MIT", head)
                self.assertIn("Three.js Authors", head)


class PortTest(helpers.TempCase):
    def test_port_cannot_be_shared(self):
        first = server.make_server(0)
        self.addCleanup(first.server_close)
        port = first.server_address[1]
        self.assertEqual(first.server_address[0], "127.0.0.1")
        self.assertFalse(first.allow_reuse_address)
        self.assertEqual(first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE), 1)
        self.assertEqual(first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR), 0)
        with self.assertRaises(OSError):
            server.make_server(port).server_close()
        # A program asking to share the address cannot take it over either.
        thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(thief.close)
        thief.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with self.assertRaises(OSError):
            thief.bind(("127.0.0.1", port))


class PeekTest(ServerCase):
    def test_peek_reports_online_only_and_refusals(self):
        source = self.tmp / "Photos"
        helpers.make_photo(source / "a.jpg", (200, 30, 30), noise_seed=1)
        helpers.make_photo(source / "trip" / "b.png", (30, 200, 30), noise_seed=2)
        away = helpers.make_photo(source / "away.jpg", (30, 30, 200), noise_seed=3)
        set_offline(away)
        (source / "clip.mp4").write_bytes(b"\0" * 100)
        (source / ".hidden").mkdir()
        helpers.make_photo(source / ".hidden" / "c.jpg", (1, 1, 1))
        (source / "notes.txt").write_text("not a photo", encoding="utf-8")
        real_open = open
        opened = []

        def watch(file, *args, **kwargs):
            opened.append(os.path.abspath(os.fspath(file)).casefold() if not isinstance(file, int) else file)
            return real_open(file, *args, **kwargs)

        with mock.patch("builtins.open", watch):
            response = self.post("/api/peek", {"source": f'  "{source}"  '})
        self.assertEqual(response.status, 200, response.body)
        peek = response.json()
        self.assertEqual(peek["source"], str(source))
        self.assertEqual((peek["photos"], peek["videos"], peek["online_only"]), (2, 1, 1))
        self.assertEqual(peek["bytes"], sum(os.path.getsize(source / name) for name in ("a.jpg", "trip/b.png", "clip.mp4")))
        self.assertEqual(peek["skipped"], {"hidden": 1})
        self.assertEqual(peek["suggested_library"], str(source) + " (sorted)")
        self.assertEqual(len(peek["previews"]), 2)
        self.assertNotIn(str(away).casefold(), opened)
        for url in peek["previews"]:
            self.assertRegex(url, r"^/media/peek/[0-9]+\.jpg$")
            preview = self.get(url)
            self.assertEqual(preview.status, 200)
            self.assertEqual(preview.header("Content-Type"), "image/jpeg")

        # A library used before on the same side is offered again.
        library = self.tmp / "Sorted photos"
        common.save(self.data / "settings.json", {"source": str(self.tmp / "Old"), "library": str(library),
                                                  "libraries": [str(source / "inside"), str(library)]})
        self.assertEqual(self.post("/api/peek", {"source": str(source)}).json()["suggested_library"], str(library))

        refused = {
            "a drive root": "C:\\",
            "a missing folder": str(self.tmp / "missing"),
            "a relative path": "Photos",
            "the data folder": str(self.data),
            "the project": str(common.ROOT),
            "a file": str(source / "a.jpg"),
            "a network path": "\\\\server\\share\\photos",
            "nothing": "   ",
            "Windows": os.environ.get("SystemRoot", "C:\\Windows"),
        }
        for what, folder in refused.items():
            with self.subTest(what):
                message = self.assert_plain_error(self.post("/api/peek", {"source": folder}), 400)
                self.assertTrue(message)
        for body in ({}, {"source": 5}, {"source": None}, {"source": ["C:\\"]}):
            with self.subTest(body=body):
                self.assert_plain_error(self.post("/api/peek", body), 400)

    def test_peek_raw_os_error_is_a_message(self):
        source = self.tmp / "Photos"
        source.mkdir()
        error = OSError(362, "The cloud file provider is not running.", str(source))
        with mock.patch("safety.check_source", side_effect=error):
            message = self.assert_plain_error(self.post("/api/peek", {"source": str(source)}), 400)
        self.assertIn("cloud file provider", message)
        self.assertNotIn("362", message)


class FileTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.source = self.tmp / "Photos"
        self.library = self.tmp / "Photos (sorted)"
        self.files = {
            0: helpers.make_photo(self.source / "a.jpg", (200, 30, 30), noise_seed=1),
            1: helpers.make_photo(self.source / "away.jpg", (30, 30, 200), noise_seed=3),
            2: helpers.make_photo(self.tmp / "elsewhere" / "x.jpg", (9, 9, 9)),
            3: helpers.make_photo(self.source / "phone.heic", (30, 200, 30)),
            4: self.source / "clip.mp4",
            5: self.library / "Pets and animals" / "2026-01" / "moved.jpg",
            6: self.source / "gone.jpg",
            7: self.source / "notes.txt",
        }
        self.files[4].write_bytes(bytes(range(256)) * 40)
        helpers.make_photo(self.files[5], (5, 5, 5))
        self.files[7].write_text("text", encoding="utf-8")
        set_offline(self.files[1])
        self.write_current([record(n, path) for n, path in self.files.items()], self.source, self.library)

    def test_file_route_checks_online_only(self):
        real_open = open
        opened = []

        def watch(file, *args, **kwargs):
            if not isinstance(file, int):
                opened.append(os.path.abspath(os.fspath(file)).casefold())
            return real_open(file, *args, **kwargs)

        with mock.patch("builtins.open", watch):
            away = self.get("/api/file/1")
        self.assertEqual(self.assert_plain_error(away, 409), server.ONLINE_ONLY_MESSAGE)
        self.assertNotIn(str(self.files[1]).casefold(), opened)
        self.assert_plain_error(self.get("/api/file/2"), 403)  # outside the folders of the sort
        self.assert_plain_error(self.get("/api/file/6"), 404)  # no longer there
        self.assert_plain_error(self.get("/api/file/7"), 404)  # not a photo or video
        self.assert_plain_error(self.get("/api/file/99"), 404)
        self.assert_plain_error(self.get("/api/file/0", token=False), 403)

        response = self.get(f"/api/file/0?t={self.token}", token=False)
        self.assertEqual((response.status, response.header("Content-Type")), (200, "image/jpeg"))
        self.assertEqual(response.body, self.files[0].read_bytes())
        moved = self.get("/api/file/5")
        self.assertEqual((moved.status, moved.body), (200, self.files[5].read_bytes()))
        heic = self.get("/api/file/3")
        self.assertEqual((heic.status, heic.header("Content-Type"), heic.body[:2]), (200, "image/jpeg", b"\xff\xd8"))

    def test_file_route_refuses_links(self):
        link = self.source / "junction"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.tmp / "elsewhere")], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(os.rmdir, link)
        self.write_current([record(0, link / "x.jpg")], self.source, self.library)
        self.assertIn(self.get("/api/file/0").status, (403, 404))

    def test_video_byte_ranges(self):
        data = self.files[4].read_bytes()
        size = len(data)
        whole = self.get("/api/file/4")
        self.assertEqual((whole.status, whole.header("Content-Type"), whole.header("Accept-Ranges")),
                         (200, "video/mp4", "bytes"))
        self.assertEqual(whole.body, data)
        cases = {"bytes=0-99": (0, 99), "bytes=100-": (100, size - 1), "bytes=-50": (size - 50, size - 1),
                 f"bytes=10-{size + 500}": (10, size - 1), "bytes=-99999999": (0, size - 1)}
        for value, (start, end) in cases.items():
            with self.subTest(range=value):
                part = self.get("/api/file/4", headers=[("Range", value)])
                self.assertEqual(part.status, 206)
                self.assertEqual(part.header("Content-Range"), f"bytes {start}-{end}/{size}")
                self.assertEqual(part.body, data[start:end + 1])
        for value in (f"bytes={size}-", "bytes=999999999999999999-", "bytes=-0"):
            with self.subTest(unsatisfiable=value):
                part = self.get("/api/file/4", headers=[("Range", value)])
                self.assertEqual(part.status, 416)
                self.assertEqual(part.header("Content-Range"), f"bytes */{size}")
        for value in ("bytes=0-1,5-9", "bytes=9-1", "items=0-5", "bytes=a-b", "bytes=" + "9" * 40 + "-"):
            with self.subTest(ignored=value):
                part = self.get("/api/file/4", headers=[("Range", value)])
                self.assertIn(part.status, (200, 416))
                if part.status == 200:
                    self.assertEqual(part.body, data)

    def test_client_disconnect_mid_file_is_harmless(self):
        big = self.source / "big.mp4"
        big.write_bytes(b"\1" * (8 << 20))
        self.write_current([record(0, big)], self.source, self.library)
        conn = socket.create_connection(("127.0.0.1", self.port))
        conn.sendall(f"GET /api/file/0 HTTP/1.1\r\nHost: {self.host}\r\nX-PS-Token: {self.token}\r\n\r\n".encode())
        conn.recv(1000)
        conn.close()
        self.assertEqual(self.get("/api/state").status, 200)

    def test_open_checks_paths(self):
        launched = []
        with mock.patch("server.launch_explorer", side_effect=launched.append):
            self.assertEqual(self.post("/api/open", {"id": 0}).status, 200)
            self.assertEqual(self.post("/api/open", {"id": 5}).status, 200)
            self.library.joinpath("_Review", "duplicates").mkdir(parents=True)
            self.assertEqual(self.post("/api/open", {"folder": "_Review\\duplicates"}).status, 200)
            self.assertEqual(self.post("/api/open", {"folder": ""}).status, 200)
            for body in ({"id": 2}, {"id": 99}, {"id": "0"}, {"id": True}, {"folder": "..\\elsewhere"},
                         {"folder": "..\\..\\..\\Windows"}, {"folder": str(self.tmp / "elsewhere")},
                         {"folder": "C:\\Windows"}, {"folder": "missing"}, {"folder": "Pets and animals\\2026-01\\moved.jpg"},
                         {"folder": 5}, {}, {"id": 0, "folder": ""}):
                with self.subTest(body=body):
                    self.assert_plain_error(self.post("/api/open", body), 400)
            resolved = []
            real_key = safety.key

            def watch_key(path):
                resolved.append(os.fspath(path))
                if os.fspath(path).replace("/", "\\").startswith("\\\\"):
                    return os.fspath(path).casefold()  # never resolved here either: no network in tests
                return real_key(path)

            with mock.patch("safety.key", watch_key):
                for folder in ("\\\\server\\share", "//server/share", "\\\\?\\C:\\Windows", "\\\\.\\C:\\"):
                    with self.subTest(network=folder):
                        self.assert_plain_error(self.post("/api/open", {"folder": folder}), 400)
            self.assertFalse([path for path in resolved if path.replace("/", "\\").startswith("\\\\")], resolved)
        self.assertEqual(launched, [
            f'explorer.exe /select,"{self.files[0]}"',
            f'explorer.exe /select,"{self.files[5]}"',
            f'explorer.exe "{self.library / "_Review" / "duplicates"}"',
            f'explorer.exe "{self.library}"',
        ])

    def test_pick_runs_dialog_and_checks_kind(self):
        with mock.patch("server.run_picker", return_value="C:/Users/me/Pictures/") as picker:
            self.assertEqual(self.post("/api/pick", {"kind": "source"}).json(), {"path": "C:\\Users\\me\\Pictures"})
            self.assertEqual(self.post("/api/pick", {"kind": "library"}).status, 200)
            for body in ({}, {"kind": "other"}, {"kind": 1}):
                with self.subTest(body=body):
                    self.assert_plain_error(self.post("/api/pick", body), 400)
        self.assertEqual(picker.call_count, 2)
        with mock.patch("server.run_picker", return_value=None):
            self.assertEqual(self.post("/api/pick", {"kind": "source"}).json(), {"path": None})

    def test_picker_script_is_a_folder_dialog(self):
        calls = []

        def fake_run(args, **options):
            calls.append((args, options))
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps("C:/Fotos/é").encode("utf-8"), stderr=b"")

        with mock.patch("subprocess.run", fake_run):
            self.assertEqual(server.run_picker("source"), "C:/Fotos/é")
        args, options = calls[0]
        self.assertEqual(args[1:3], ["-I", "-B"])
        self.assertIn("askdirectory", args[4])
        self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)


class FlowTest(ServerCase):
    def make_source(self):
        source = self.tmp / "Photos"
        helpers.make_photo(source / "IMG_0001.jpg", (200, 30, 30), taken="2026:01:05 10:00:00", noise_seed=1)
        helpers.make_photo(source / "IMG_0002.jpg", (30, 200, 30), taken="2026:02:05 10:00:00", noise_seed=2)
        helpers.make_photo(source / "trip" / "IMG_0003.jpg", (30, 30, 200), taken="2026:03:05 10:00:00", noise_seed=3)
        helpers.make_photo(source / "trip" / "IMG_0004.jpg", (90, 90, 30), noise_seed=4)
        (source / "WhatsApp").mkdir()
        (source / "WhatsApp" / "copy.jpg").write_bytes((source / "IMG_0001.jpg").read_bytes())
        return source

    def sort(self, source, library):
        response = self.post("/api/sort", {"source": str(source), "library": str(library), "limit": 0})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.json()["job"]["kind"], "sort")
        state = self.wait_job()
        self.assertIsNone(state["job"]["error"], state["job"])
        return state

    def test_sort_reassign_move_undo_flow(self):
        source = self.make_source()
        library = self.tmp / "Photos (sorted)"
        before = helpers.snapshot(source)
        state = self.sort(source, library)
        self.assertTrue(state["test"])
        self.assertTrue(state["has_plan"])
        self.assertEqual(state["files"], 5)
        self.assertEqual(state["settings"], {"source": str(source), "library": str(library)})
        self.assertIn("PHASE plan", state["job"]["log"])
        self.assertEqual(state["job"]["phase"], "plan")
        self.assertEqual(helpers.snapshot(source), before)

        preview = self.get("/api/plan").json()
        self.assertFalse(preview["moved"])
        self.assertEqual(preview["summary"]["exact"], 1)
        items = {Path(item["files"][0]["src"]).name: item for item in preview["plan"]["items"]}
        self.assertEqual(len(items), 5)
        target = items["IMG_0002.jpg"]
        new_key = "pets" if target["category"] != "pets" else "food"
        labels = self.get("/api/labels").json()
        self.assertEqual(set(labels), {str(item["id"]) for item in items.values()})
        inventory = self.get("/api/inventory").json()
        self.assertEqual(set(inventory), {"files", "skipped", "online_only"})

        for body in ({"id": target["id"], "target": "nowhere"}, {"id": 999, "target": "pets"},
                     {"id": target["id"], "target": "vtalk"}, {"id": str(target["id"]), "target": "pets"},
                     {"id": True, "target": "pets"}, {"id": target["id"]}):
            with self.subTest(body=body):
                self.assert_plain_error(self.post("/api/reassign", body), 400)
        response = self.post("/api/reassign", {"id": target["id"], "target": new_key})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.json()["item"]["category"], new_key)
        self.assertEqual(self.get("/api/labels").json()[str(target["id"])], new_key)
        saved = common.load(self.data / "current" / "plan.json")
        moved_by_you = next(item for item in saved["items"] if item["id"] == target["id"])
        self.assertEqual(moved_by_you["reason"], "moved by you")

        response = self.post("/api/move", {})
        self.assertEqual(response.status, 200, response.body)
        state = self.wait_job()
        self.assertIsNone(state["job"]["error"], state["job"])
        report = state["report"]
        self.assertEqual((report["kind"], report["moved"], report["stayed"]), ("move", 5, []))
        self.assertFalse(state["has_plan"])
        self.assertEqual([(run["run"], run["state"]) for run in state["runs"]], [(saved["run"], "moved")])
        self.assertEqual(list(source.rglob("*.jpg")), [])
        folder = "Pets and animals" if new_key == "pets" else "Food and drinks"
        expected = library / folder / "2026-02" / "IMG_0002.jpg"
        self.assertTrue(expected.is_file())
        inventory = common.load(self.data / "current" / "inventory.json")
        by_id = {rec["id"]: rec for rec in inventory["files"]}
        self.assertEqual(by_id[target["id"]]["path"], str(expected))
        for rec in inventory["files"]:
            self.assertTrue(os.path.isfile(rec["path"]), rec["path"])
        self.assertEqual(self.get(f"/api/file/{target['id']}").body, expected.read_bytes())

        self.assertTrue(self.get("/api/plan").json()["moved"])
        self.assertEqual(self.assert_plain_error(self.post("/api/move", {}), 409), server.ALREADY_MOVED)
        self.assert_plain_error(self.post("/api/reassign", {"id": target["id"], "target": "food"}), 409)
        for body in ({}, {"run": "../x"}, {"run": "nope"}, {"run": 5}):
            with self.subTest(undo=body):
                self.assert_plain_error(self.post("/api/undo", body), 400)

        response = self.post("/api/undo", {"run": saved["run"]})
        self.assertEqual(response.status, 200, response.body)
        state = self.wait_job()
        self.assertIsNone(state["job"]["error"], state["job"])
        self.assertEqual((state["report"]["kind"], state["report"]["restored"]), ("undo", 5))
        self.assertEqual(state["runs"][0]["state"], "undone")
        self.assertEqual(helpers.snapshot(source), before)
        self.assertEqual([p for p in library.rglob("*") if p.is_file()], [])
        inventory = common.load(self.data / "current" / "inventory.json")
        self.assertEqual({Path(rec["path"]).relative_to(source).as_posix() for rec in inventory["files"]},
                         set(before))
        self.assertEqual(self.post("/api/undo", {"run": saved["run"]}).status, 400)
        self.assertEqual(self.post("/api/move", {}).status, 409)

    def test_undo_of_an_older_sort_leaves_the_new_inventory(self):
        source = self.make_source()
        library = self.tmp / "Photos (sorted)"
        self.sort(source, library)
        first = common.load(self.data / "current" / "plan.json")["run"]
        self.post("/api/move", {})
        self.wait_job()
        other = self.tmp / "More"
        helpers.make_photo(other / "IMG_0100.jpg", (10, 120, 40), noise_seed=9)
        self.sort(other, self.tmp / "More (sorted)")
        current = common.load(self.data / "current" / "inventory.json")
        self.assertEqual(self.post("/api/undo", {"run": first}).status, 200)
        state = self.wait_job()
        self.assertIsNone(state["job"]["error"])
        self.assertEqual(common.load(self.data / "current" / "inventory.json"), current)

    def test_failed_sort_is_a_plain_error(self):
        source = self.make_source()
        message = self.assert_plain_error(self.post("/api/sort", {"source": str(source), "library": str(source / "x")}), 400)
        self.assertIn("cannot be the folder to sort", message)
        for body in ({"source": str(source)}, {"source": str(source), "library": 5},
                     {"source": str(source), "library": str(self.tmp / "L"), "limit": -1},
                     {"source": str(source), "library": str(self.tmp / "L"), "limit": "5"},
                     {"source": str(source), "library": str(self.tmp / "L"), "limit": True}):
            with self.subTest(body=body):
                self.assert_plain_error(self.post("/api/sort", body), 400)
        self.assertFalse(self.state()["job"]["running"])

        # The pipeline's own ERROR line becomes the job's error.
        script = self.tmp / "fail.py"
        script.write_text("print('PHASE scan', flush=True)\nprint('ERROR The folder went away', flush=True)\n"
                          "import sys\nsys.exit(1)\n", encoding="utf-8")
        with mock.patch("server.PIPELINE", script):
            self.assertEqual(self.post("/api/sort", {"source": str(source), "library": str(self.tmp / "L")}).status, 200)
            state = self.wait_job()
        self.assertEqual(state["job"]["error"], "The folder went away")
        crash = self.tmp / "crash.py"
        crash.write_text("raise SystemExit(3)\n", encoding="utf-8")
        with mock.patch("server.PIPELINE", crash):
            self.post("/api/sort", {"source": str(source), "library": str(self.tmp / "L")})
            state = self.wait_job()
        self.assertEqual(state["job"]["error"], server.SORT_FAILED)


class JobTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.source = self.tmp / "Photos"
        self.library = self.tmp / "Photos (sorted)"
        photo = helpers.make_photo(self.source / "a.jpg", (200, 30, 30), noise_seed=1)
        st = os.stat(photo)
        item = {"id": 0, "files": [{"src": str(photo), "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "role": "main"}],
                "folder": "Selfies\\2026-01", "month": "2026-01", "category": "selfies", "reason": "category",
                "unsure": False, "kept": None, "kept_id": None, "lookalike": None}
        self.write_current([record(0, photo)], self.source, self.library, items=[item])
        self.photo = photo

    def test_second_job_409(self):
        release, started = threading.Event(), threading.Event()
        real_move = mover.move

        def slow_move(plan, **options):
            started.set()
            release.wait(30)
            return real_move(plan, **options)

        self.addCleanup(release.set)
        valid_cats = common.categories()
        with mock.patch("mover.move", slow_move):
            self.assertEqual(self.post("/api/move", {}).status, 200)
            self.assertTrue(started.wait(10))
            busy = "Something is already running."
            for path, body in (("/api/move", {}), ("/api/undo", {"run": "20260101-000000-abcd"}),
                               ("/api/sort", {"source": str(self.source), "library": str(self.library)}),
                               ("/api/categories", {"categories": valid_cats}),
                               ("/api/reassign", {"id": 0, "target": "people"})):
                with self.subTest(path=path):
                    self.assertEqual(self.assert_plain_error(self.post(path, body), 409), busy)
            state = self.state()
            self.assertEqual((state["job"]["running"], state["job"]["kind"]), (True, "move"))
            release.set()
            state = self.wait_job()
        self.assertIsNone(state["job"]["error"])
        self.assertEqual(state["report"]["moved"], 1)
        self.assertEqual(self.assert_plain_error(self.post("/api/move", {}), 409), server.ALREADY_MOVED)

    def test_move_refused_while_another_process_holds_the_lock(self):
        with mover.lock():
            self.assertEqual(self.assert_plain_error(self.post("/api/move", {}), 409), mover.BUSY)
        self.assertTrue(self.photo.exists())

    def test_job_that_raises_records_a_plain_error(self):
        with mock.patch("mover.move", side_effect=RuntimeError("secret internals C:\\x")):
            self.assertEqual(self.post("/api/move", {}).status, 200)
            state = self.wait_job()
        self.assertFalse(state["job"]["running"])
        self.assertEqual(state["job"]["error"], server.UNEXPECTED)
        with mock.patch("mover.move", side_effect=mover.Busy()):
            self.post("/api/move", {})
            self.assertEqual(self.wait_job()["job"]["error"], mover.BUSY)
        with mock.patch("mover.move", side_effect=OSError(5, "Access is denied", "C:\\x")):
            self.post("/api/move", {})
            self.assertEqual(self.wait_job()["job"]["error"], "Access is denied")
        self.assertTrue(self.photo.exists())

    def test_no_plan_to_move(self):
        os.remove(self.data / "current" / "plan.json")
        self.assert_plain_error(self.post("/api/move", {}), 409)
        self.assert_plain_error(self.post("/api/reassign", {"id": 0, "target": "people"}), 409)
        self.assertEqual(self.get("/api/plan").json(), {"plan": None, "summary": None, "moved": False})

    def test_recover_runs_at_start(self):
        with mock.patch("mover.recover", return_value=[{"run": "r", "settled": [], "rolled_back": [],
                                                        "unsure": [{"path": "a", "now": "b", "reason": "c"}]}]) as rec:
            other = server.make_server(0)
            other.server_close()
        rec.assert_called_once()
        self.assertEqual(other.app.report["kind"], "recover")
        with mock.patch("mover.recover", side_effect=mover.Busy()):
            other = server.make_server(0)
            other.server_close()
        self.assertEqual(other.app.report, {"kind": "recover", "error": mover.BUSY})


class RecoveredInventoryTest(ServerCase):
    def test_inventory_follows_the_journal_after_an_interrupted_move(self):
        source, library = self.tmp / "Photos", self.tmp / "Sorted"
        photos = [helpers.make_photo(source / f"{n}.jpg", (200, 30 * n, 30), noise_seed=n) for n in (1, 2)]
        items = []
        for number, photo in enumerate(photos):
            st = os.stat(photo)
            items.append({"id": number, "files": [{"src": str(photo), "bytes": st.st_size,
                                                   "mtime_ns": st.st_mtime_ns, "role": "main"}],
                          "folder": "Selfies\\2026-01"})
        self.write_current([record(n, photo) for n, photo in enumerate(photos)], source, library, items=items)
        done = []

        def crash(a, b):  # the first rename happens, and the app dies before it can note that
            os.rename(a, b)
            done.append(b)
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            mover.move(common.load(self.data / "current" / "plan.json"), rename=crash, roots=[])
        other = server.make_server(0)
        other.server_close()
        self.assertEqual(other.app.report["kind"], "recover")
        files = common.load(self.data / "current" / "inventory.json")["files"]
        self.assertEqual([f["path"] for f in files], [done[0], str(photos[1])])
        self.assertEqual(self.get("/api/file/0").status, 200)


class CategoriesTest(ServerCase):
    def categories(self):
        return [{k: v for k, v in cat.items() if k != "prompts"} for cat in common.categories()]

    def test_bad_category_names_400(self):
        good = self.categories()
        own = self.data / "categories.json"

        def changed(index, **fields):
            cats = [dict(cat) for cat in good]
            cats[index].update(fields)
            return cats

        bad = {
            "device name": changed(0, label="CON"),
            "device name with extension": changed(0, label="nul.txt"),
            "review folder": changed(0, label="_Review"),
            "sorted suffix": changed(0, label="Holiday (sorted)"),
            "program folder": changed(0, label="node_modules"),
            "empty name": changed(0, label="  ...  "),
            "same name twice": changed(1, label=good[0]["label"]),
            "same name after cleaning": changed(1, label=good[0]["label"].replace("&", "and")),
            "same key twice": changed(1, key=good[0]["key"]),
            "review key": changed(0, key="_duplicates"),
            "odd key": changed(0, key="a b/c"),
            "no key": changed(0, key=""),
            "number label": changed(0, label=5),
            "wrong kind": changed(0, kind="audio"),
            "too long": changed(0, label="x" * 500),
            "rule not text": changed(0, rule=["x"]),
            "no video folder": [cat for cat in good if cat["kind"] == "photo"],
            "empty list": [],
            "not a list": {"key": "x"},
            "item not an object": ["Selfies"],
            "too many": good + [{"key": f"k{n}", "kind": "photo", "label": f"Folder {n}", "rule": ""} for n in range(200)],
        }
        for what, cats in bad.items():
            with self.subTest(what):
                self.assert_plain_error(self.post("/api/categories", {"categories": cats}), 400)
                self.assertFalse(own.exists())
        self.assert_plain_error(self.post("/api/categories", {}), 400)
        self.assertFalse(self.state()["job"]["running"])

    def test_categories_saved_keep_prompts_and_embed(self):
        shipped = {cat["key"]: cat for cat in common.categories()}
        cats = self.categories()
        cats[0]["label"] = "Me myself"
        cats[1]["emoji"] = "x"
        cats[2]["extra"] = "dropped"
        cats.append({"key": "cars", "kind": "photo", "label": "Cars", "emoji": "", "rule": "cars and bikes"})
        response = self.post("/api/categories", {"categories": cats})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.json()["job"]["kind"], "embed")
        state = self.wait_job()
        self.assertIsNone(state["job"]["error"], state["job"])
        saved = common.load(self.data / "categories.json")
        by_key = {cat["key"]: cat for cat in saved}
        self.assertNotIn("prompts", by_key[cats[0]["key"]])  # its name changed
        self.assertEqual(by_key[cats[1]["key"]]["prompts"], shipped[cats[1]["key"]]["prompts"])
        self.assertNotIn("extra", by_key[cats[2]["key"]])
        self.assertNotIn("prompts", by_key["cars"])
        self.assertEqual(state["categories"], saved)
        self.assertTrue((self.data / "embeddings.npz").is_file())
