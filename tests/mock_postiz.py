"""A small fake Postiz instance, for tests that must never touch the network.

It speaks the slices of the Public API v1 that Clips Kitty uses, on a real
socket, so the client is exercised over HTTP exactly as it is in production:
URL building, headers, multipart bodies, JSON payloads and status codes.

Deliberately not a mock object. The bugs this catches are the ones mocks hide —
a wrong path, a key sent as a Bearer token, a body Postiz would reject — and
`requests` records what actually arrived so a test can assert on it.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

API = "/api/public/v1"


class MockPostiz:
    def __init__(self, *, api_key: str = "test-api-key", port: int = 0):
        self.api_key = api_key
        self.integrations: list[dict] = [
            {
                "id": "int-yt",
                "name": "My Channel",
                "identifier": "youtube",
                "profile": "mychannel",
                "picture": "",
                "disabled": False,
                "customer": {"id": "c1", "name": "Me"},
            },
            {
                "id": "int-ig",
                "name": "My Instagram",
                "identifier": "instagram",
                "profile": "me",
                "picture": "",
                "disabled": False,
                "customer": {"id": "c1", "name": "Me"},
            },
            {
                "id": "int-tt",
                "name": "My TikTok",
                "identifier": "tiktok",
                "profile": "me",
                "picture": "",
                "disabled": False,
                "customer": {"id": "c1", "name": "Me"},
            },
        ]
        # postId -> post record, as Postiz would hold it.
        self.posts: dict[str, dict] = {}
        self.requests: list[dict] = []
        self.upload_response: dict | None = None
        # Force a failure: (status, body) returned by the next create call.
        self.fail_next: tuple[int, dict] | None = None
        self.counter = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = port

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> "MockPostiz":
        handler = self._handler()
        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # ---- helpers ---------------------------------------------------------

    def publish(self, post_id: str, url: str = "https://youtu.be/abc") -> None:
        """Mark a post as delivered, as the worker eventually would."""
        if post_id in self.posts:
            self.posts[post_id]["state"] = "PUBLISHED"
            self.posts[post_id]["releaseURL"] = url

    def fail(self, post_id: str, error: str = "The platform rejected it.") -> None:
        if post_id in self.posts:
            self.posts[post_id]["state"] = "ERROR"
            self.posts[post_id]["error"] = error

    def created(self) -> list[dict]:
        """Each POST /posts body that arrived, newest last."""
        return [r["json"] for r in self.requests if r["method"] == "POST" and r["path"].endswith("/posts")]

    def _next_id(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}{self.counter}"

    # ---- the server ------------------------------------------------------

    def _handler(self):
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep pytest output clean
                return

            def _send(self, status: int, payload) -> None:
                body = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _authorised(self) -> bool:
                header = self.headers.get("Authorization") or ""
                # Postiz takes the raw key, not "Bearer <key>".
                return header == mock.api_key

            def _record(self, method: str, path: str, *, body: dict | None = None) -> None:
                mock.requests.append(
                    {
                        "method": method,
                        "path": path,
                        "query": parse_qs(urlparse(self.path).query),
                        "json": body,
                        "authorization": self.headers.get("Authorization") or "",
                        "content_type": self.headers.get("Content-Type") or "",
                    }
                )

            def do_GET(self):
                path = urlparse(self.path).path
                query = parse_qs(urlparse(self.path).query)
                self._record("GET", path)
                if path == f"{API}/is-connected":
                    if not self._authorised():
                        # A fresh instance with no key still answers; only a
                        # wrong key is a 401.
                        return self._send(401, {"message": "Unauthorized"})
                    return self._send(200, {"connected": True})
                if not self._authorised():
                    return self._send(401, {"message": "Unauthorized"})
                if path == f"{API}/me":
                    return self._send(200, {"user": None, "organization": {"id": "org1"}})
                if path == f"{API}/integrations":
                    return self._send(200, mock.integrations)
                if path == f"{API}/posts":
                    start = (query.get("startDate") or [""])[0]
                    end = (query.get("endDate") or [""])[0]
                    rows = [
                        p
                        for p in mock.posts.values()
                        if (not start or p["publishDate"] >= start)
                        and (not end or p["publishDate"] <= end)
                    ]
                    return self._send(200, {"posts": rows})
                return self._send(404, {"message": "Not found"})

            def do_POST(self):
                path = urlparse(self.path).path
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                content_type = self.headers.get("Content-Type") or ""
                body = None
                if path.endswith("/upload"):
                    self._record("POST", path)
                else:
                    try:
                        body = json.loads(raw or b"{}")
                    except ValueError:
                        body = {}
                    self._record("POST", path, body=body)
                if not self._authorised():
                    return self._send(401, {"message": "Unauthorized"})
                if path == f"{API}/upload":
                    if "multipart/form-data" not in content_type:
                        return self._send(400, {"message": "Expected a multipart file"})
                    if mock.upload_response is not None:
                        return self._send(200, mock.upload_response)
                    media_id = mock._next_id("media-")
                    return self._send(
                        200,
                        {
                            "id": media_id,
                            "name": "clip.mp4",
                            "path": f"https://uploads.example/{media_id}.mp4",
                            "status": "ready",
                        },
                    )
                if path == f"{API}/posts":
                    if mock.fail_next is not None:
                        status, payload = mock.fail_next
                        mock.fail_next = None
                        return self._send(status, payload)
                    posts = (body or {}).get("posts") or []
                    if not posts:
                        return self._send(
                            400, {"message": ["posts must contain at least 1 elements"]}
                        )
                    out = []
                    for child in posts:
                        integration = (child.get("integration") or {}).get("id") or ""
                        post_id = mock._next_id("post-")
                        mock.posts[post_id] = {
                            "id": post_id,
                            "content": ((child.get("value") or [{}])[0] or {}).get("content", ""),
                            "settings": child.get("settings") or {},
                            "publishDate": (body or {}).get("date") or "2030-01-01T00:00:00.000Z",
                            "releaseURL": "",
                            "state": "QUEUE" if (body or {}).get("type") != "draft" else "DRAFT",
                            "error": None,
                            "integration": {"id": integration, "providerIdentifier": ""},
                        }
                        out.append({"postId": post_id, "integration": integration})
                    return self._send(200, out)
                return self._send(404, {"message": "Not found"})

            def do_DELETE(self):
                path = urlparse(self.path).path
                self._record("DELETE", path)
                if not self._authorised():
                    return self._send(401, {"message": "Unauthorized"})
                post_id = path.rsplit("/", 1)[-1]
                if post_id in mock.posts:
                    del mock.posts[post_id]
                    return self._send(200, {"deleted": True})
                return self._send(404, {"message": "Not found"})

        return Handler
