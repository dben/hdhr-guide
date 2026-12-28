import gzip
import http.client
import http.server
import importlib.util
import json
import pathlib
import threading
import unittest
import urllib.parse
from unittest import mock

SCRIPT = pathlib.Path(__file__).parent.parent / "hdhr-guide.py"
spec = importlib.util.spec_from_file_location("hdhr_guide", SCRIPT)
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)

XML = b'<?xml version="1.0"?><tv><channel id="1"/></tv>\n'
AUTH = "ab+c/d&e=="


def serve(test, handler):
    """Run handler on a free local port for the length of one test."""
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    test.addCleanup(httpd.server_close)
    test.addCleanup(httpd.shutdown)
    return httpd.server_address[1]


class ConfigTest(unittest.TestCase):
    URL = "http://tuner/discover.json"

    def test_defaults(self):
        self.assertEqual(guide.load_config({"HDHR_URL": self.URL}), (self.URL, 9000, 43200))

    def test_rejects_bad_values(self):
        for bad in (
            {"HDHR_URL": ""},
            {"HDHR_URL": "192.168.4.34"},
            {"PORT": "abc"},
            {"PORT": "70000"},
            {"REFRESH_HOURS": "0.1"},
            {"REFRESH_HOURS": "nan"},
            {"REFRESH_HOURS": "soon"},
        ):
            with self.subTest(bad), self.assertRaises(ValueError):
                guide.load_config({"HDHR_URL": self.URL, **bad})


class DelayTest(unittest.TestCase):
    def test_refresh_is_randomized_around_interval(self):
        for _ in range(100):
            self.assertTrue(36000 <= guide.next_delay(43200, 0) <= 50400)

    def test_retries_back_off_to_a_limit(self):
        with mock.patch.object(guide.random, "uniform", return_value=1):
            delays = [guide.next_delay(43200, n) for n in (1, 2, 3, 7, 5000)]
        self.assertEqual(delays, [60, 120, 240, 3600, 3600])


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.discover = {"DeviceID": "TEST", "DeviceAuth": AUTH}
        self.body = gzip.compress(XML)
        self.queries = []
        test = self

        class Upstream(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                self.send_response(200)
                if url.path == "/discover.json":
                    self.end_headers()
                    self.wfile.write(json.dumps(test.discover).encode())
                else:
                    test.queries.append(urllib.parse.parse_qs(url.query))
                    self.send_header("Content-Encoding", "gzip")
                    self.end_headers()
                    self.wfile.write(test.body)

            def log_message(self, *args):
                pass

        base = f"http://127.0.0.1:{serve(self, Upstream)}"
        self.tuner = f"{base}/discover.json"
        for name, value in (("API_URL", f"{base}/api"), ("GUIDE_XML", b""), ("log", mock.Mock())):
            patcher = mock.patch.object(guide, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_downloads_guide_with_encoded_auth(self):
        self.assertTrue(guide.update_guide(self.tuner))
        self.assertEqual(guide.GUIDE_XML, XML)
        self.assertEqual(self.queries, [{"DeviceAuth": [AUTH]}])

    def test_failures_keep_previous_guide(self):
        guide.GUIDE_XML = b"previous"
        for body in (b"", gzip.compress(b"<html>oops</html>"), gzip.compress(XML)[:-12]):
            with self.subTest(body):
                self.body = body
                self.assertFalse(guide.update_guide(self.tuner))
                self.assertEqual(guide.GUIDE_XML, b"previous")

    def test_missing_auth_skips_the_api(self):
        self.discover = {"DeviceID": "TEST"}
        self.assertFalse(guide.update_guide(self.tuner))
        self.assertEqual(self.queries, [])


class ServerTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guide.GuideHandler, "log_message")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.port = serve(self, guide.GuideHandler)

    def request(self, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read(), resp.headers

    def test_guide(self):
        with mock.patch.object(guide, "GUIDE_XML", b""):
            self.assertEqual(self.request("GET", "/xmlguide.xmltv")[0], 503)
        with mock.patch.object(guide, "GUIDE_XML", XML):
            self.assertEqual(self.request("GET", "/xmlguide.xmltv")[:2], (200, XML))
            status, body, headers = self.request("HEAD", "/xmlguide.xmltv")
        self.assertEqual((status, body), (200, b""))
        self.assertEqual(headers["Content-Length"], str(len(XML)))

    def test_health(self):
        self.assertEqual(self.request("GET", "/health")[:2], (200, b"OK"))

    def test_does_not_serve_files(self):
        for method in ("GET", "HEAD"):
            for path in ("/", "/hdhr-guide.py", "/README.md"):
                with self.subTest(f"{method} {path}"):
                    self.assertEqual(self.request(method, path)[0], 404)


if __name__ == "__main__":
    unittest.main()
