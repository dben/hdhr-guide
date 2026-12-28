#!/usr/bin/env python3
"""
HDHomeRun XMLTV Guide Server
- Fetches DeviceAuth from the HDHomeRun tuner
- Downloads XMLTV guide from Silicondust API
- Re-fetches every 12 hours by default, sooner after a failure
- Serves /xmlguide.xmltv on port 9000
"""

import gzip
import http.server
import json
import os
import random
import signal
import sys
import threading
import time
import urllib.parse
import urllib.request

API_URL = "https://api.hdhomerun.com/api/xmltv"
RETRY_MIN_SECONDS = 60
RETRY_MAX_SECONDS = 3600

GUIDE_XML = b""


def log(message):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def load_config(env):
    """Return (hdhr_url, port, refresh_seconds), or raise ValueError."""
    hdhr_url = env.get("HDHR_URL", "").strip()
    if not hdhr_url.startswith(("http://", "https://")):
        raise ValueError("HDHR_URL must be set, e.g. http://192.168.4.34/discover.json")

    try:
        port = int(env.get("PORT") or 9000)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be a number from 1 to 65535")

    try:
        hours = float(env.get("REFRESH_HOURS") or 12)
    except ValueError:
        hours = 0
    if not 1 <= hours <= 168:
        raise ValueError("REFRESH_HOURS must be a number from 1 to 168")

    return hdhr_url, port, int(hours * 3600)


def get_device_auth(hdhr_url):
    """Query HDHomeRun for a fresh DeviceAuth."""
    with urllib.request.urlopen(hdhr_url, timeout=10) as resp:
        data = json.loads(resp.read())
    auth = data.get("DeviceAuth")
    if not auth:
        raise ValueError("tuner response has no DeviceAuth")
    log(f"Got DeviceAuth from {data.get('DeviceID', 'unknown device')}")
    return auth


def download_guide(auth):
    """Download the XMLTV guide from the Silicondust API."""
    # DeviceAuth can contain characters such as "+", so it must be encoded.
    url = f"{API_URL}?{urllib.parse.urlencode({'DeviceAuth': auth})}"
    req = urllib.request.Request(url, headers={
        "Accept-Encoding": "gzip",
        "User-Agent": "HDHR-Guide/1.1",
    })
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
    if not data.rstrip().endswith(b"</tv>"):
        raise ValueError("response is not a complete XMLTV document")
    return data


def update_guide(hdhr_url):
    """Refresh the guide. On failure, keep the previous one and return False."""
    global GUIDE_XML
    step = "getting DeviceAuth"
    try:
        auth = get_device_auth(hdhr_url)
        step = "fetching guide"
        GUIDE_XML = download_guide(auth)
    except Exception as e:
        log(f"ERROR {step}: {e}")
        return False
    log(f"Guide updated ({len(GUIDE_XML)} bytes)")
    return True


def next_delay(refresh_seconds, failures):
    """Seconds until the next fetch, randomized as the API docs require."""
    if failures:
        delay = min(RETRY_MIN_SECONDS * 2 ** min(failures - 1, 10), RETRY_MAX_SECONDS)
    else:
        delay = refresh_seconds
    # Same spread as the "20 to 28 hours" example in the API docs.
    return delay * random.uniform(5 / 6, 7 / 6)


def guide_updater(hdhr_url, refresh_seconds):
    """Background thread that keeps the guide fresh."""
    failures = 0
    while True:
        failures = 0 if update_guide(hdhr_url) else failures + 1
        delay = next_delay(refresh_seconds, failures)
        log(f"Next {'retry' if failures else 'refresh'} in {delay / 60:.0f} minutes")
        time.sleep(delay)


class GuideHandler(http.server.BaseHTTPRequestHandler):
    timeout = 60  # drop stalled clients

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        guide = GUIDE_XML  # one reference, in case a refresh swaps it mid-response
        if path == "/xmlguide.xmltv":
            if guide:
                self.reply(200, guide, "text/xml")
            else:
                self.reply(503, b"Guide not yet loaded. Try again in a moment.")
        elif path == "/health":
            self.reply(200, b"OK")
        else:
            self.reply(404, b"404 - try /xmlguide.xmltv or /health")

    do_HEAD = do_GET

    def reply(self, status, body, content_type="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        # The container health check would otherwise fill the log.
        if self.path != "/health":
            super().log_request(code, size)


def main():
    try:
        hdhr_url, port, refresh_seconds = load_config(os.environ)
    except ValueError as e:
        sys.exit(f"Configuration error: {e}")

    # As PID 1 in a container, Python ignores SIGTERM unless it is handled.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    log("HDHomeRun Guide Server starting...")
    log(f"  HDHR URL: {hdhr_url}")
    log(f"  Refresh: about every {refresh_seconds / 3600:g} hours")

    with http.server.ThreadingHTTPServer(("", port), GuideHandler) as httpd:
        threading.Thread(
            target=guide_updater, args=(hdhr_url, refresh_seconds), daemon=True
        ).start()
        log(f"Serving at port {port}")
        httpd.serve_forever()


if __name__ == "__main__":
    main()
