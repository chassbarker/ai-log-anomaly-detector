"""End-to-end HTTP routing checks for the isolated Docker Compose lab.

Run after the Compose services are healthy. Uses only the Python standard
library and Docker CLI; no AWS access or credentials.
"""

import base64
import collections
import hashlib
import http.client
import http.cookiejar
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", "compose.load-balancing.yml"]
PORT = int(os.environ.get("LAB_PORT", "8080"))
BASE = f"http://127.0.0.1:{PORT}"
HEALTH = "/_stcore/health"
ROUTE_COOKIE = "anomaly_lab_route"


def compose(*args):
    return subprocess.run(
        [*COMPOSE, *args], cwd=ROOT, check=True, text=True, capture_output=True
    ).stdout.strip()


def address(service):
    container = compose("ps", "-q", service)
    if not container:
        raise AssertionError(f"{service} is not running")
    ip = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            container,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not ip:
        raise AssertionError(f"{service} has no network address")
    return f"{ip}:8501"


def client():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)), jar


def get(opener, path=HEALTH):
    with opener.open(BASE + path, timeout=10) as response:
        upstream = response.headers.get("X-Lab-Upstream", "").split(",")[-1].strip()
        assert response.status == 200, response.status
        body = response.read()
        assert upstream, "Missing routing evidence header"
        if path == HEALTH:
            assert body.strip().lower() == b"ok", "Unexpected Streamlit health response"
        return upstream, body


def route_cookie(jar):
    values = [cookie.value for cookie in jar if cookie.name == ROUTE_COOKIE]
    assert len(values) == 1 and len(values[0]) == 32, "Missing affinity cookie"
    return values[0]


def websocket_check(jar, expected):
    # This verifies the HTTP upgrade, not a full browser interaction or message stream.
    key = base64.b64encode(os.urandom(16)).decode()
    accept = base64.b64encode(
        hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
    ).decode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    cookie = "; ".join(f"{c.name}={c.value}" for c in jar)
    try:
        conn.request(
            "GET",
            "/_stcore/stream",
            headers={
                "Origin": BASE,
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Key": key,
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Protocol": "streamlit",
                "Cookie": cookie,
            },
        )
        response = conn.getresponse()
        assert response.status == 101, f"WebSocket upgrade returned {response.status}"
        assert response.getheader("Sec-WebSocket-Accept") == accept
        upstream = response.getheader("X-Lab-Upstream", "").split(",")[-1].strip()
        assert upstream == expected, f"WebSocket affinity: {upstream} != {expected}"
        print(f"PASS: WebSocket upgraded through NGINX to {upstream}", flush=True)
    finally:
        conn.close()


def sample_routes(expected, count=48):
    counts = collections.Counter()
    sessions = {}
    for _ in range(count):
        opener, jar = client()
        upstream, _ = get(opener)
        assert upstream in expected, f"Unexpected backend: {upstream}"
        route_cookie(jar)
        counts[upstream] += 1
        sessions.setdefault(upstream, (opener, jar))
    assert set(counts) == expected, f"Both healthy replicas must receive traffic: {counts}"
    return counts, sessions


def failover(opener, expected, timeout=25):
    deadline = time.monotonic() + timeout
    transient_failures = 0
    while True:
        try:
            upstream, _ = get(opener)
            assert upstream == expected, f"Unexpected survivor: {upstream}"
            return transient_failures
        except (urllib.error.URLError, TimeoutError) as exc:
            transient_failures += 1
            if time.monotonic() >= deadline:
                raise AssertionError(f"No successful failover within {timeout}s") from exc
            time.sleep(1)


def main():
    first = address("app-a")
    second = address("app-b")
    assert first != second, "Replicas must be distinct"
    before, sessions = sample_routes({first, second})
    print(f"PASS: 48 independent sessions reached both replicas: {dict(before)}", flush=True)

    for upstream, (opener, jar) in sessions.items():
        initial_cookie = route_cookie(jar)
        for _ in range(4):
            current, _ = get(opener)
            assert current == upstream, f"Session moved from {upstream} to {current}"
        assert route_cookie(jar) == initial_cookie
        current, page = get(opener, "/")
        assert current == upstream and b"streamlit" in page.lower(), "Dashboard page check failed"
        websocket_check(jar, upstream)
    print("PASS: session affinity and dashboard HTML on both replicas", flush=True)

    opener, _ = sessions[first]
    print("Stopping only app-a to simulate a backend failure", flush=True)
    try:
        compose("stop", "-t", "5", "app-a")
        transient = failover(opener, second)
        print(
            f"PASS: stopped replica removed from request path; survivor served the session "
            f"after {transient} transient request failure(s)",
            flush=True,
        )
        for _ in range(8):
            new_opener, _ = client()
            current, _ = get(new_opener)
            assert current == second, f"Request did not use survivor: {current}"
        print("PASS: new sessions used the surviving replica", flush=True)
    finally:
        compose("up", "-d", "--no-build", "--no-deps", "--wait", "--wait-timeout", "120", "app-a")

    # Wait for NGINX DNS cache to refresh; do not require a particular new IP.
    restored = address("app-a")
    deadline = time.monotonic() + 35
    while True:
        try:
            after, _ = sample_routes({restored, second})
            break
        except AssertionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(3)
    print(f"PASS: restored replica rejoined the load balancer: {dict(after)}", flush=True)
    print("All local load-balancing checks passed. No AWS resources were used.", flush=True)


if __name__ == "__main__":
    main()
