"""A tiny fake OpenPost, for tests that must not need a 490 MB download.

Implements just enough of the real API to exercise the client and the routes:
readiness, workspaces, accounts, the three-step media upload, publications with
renditions, publish-now, cancel and the public error shapes (RFC 7807 problem
documents, revision conflicts, "no destinations to authorize").

Everything it says is deterministic, so a test can assert on it: one YouTube
account and one TikTok account are connected, and a rendition moves from
draft to published the first time the publication is read after publish-now.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeOpenPost:
    def __init__(self, *, accounts: list[dict] | None = None, token: str = "op_cli_test"):
        self.token = token
        self.accounts = (
            accounts
            if accounts is not None
            else [
                {
                    "id": "acc-youtube",
                    "platform": "youtube",
                    "account_username": "@clips",
                    "alias": "Clips",
                    "account_avatar_url": "",
                    "account_kind": "creator",
                    "is_active": True,
                },
                {
                    "id": "acc-tiktok",
                    "platform": "tiktok",
                    "account_username": "@clips",
                    "alias": "",
                    "account_avatar_url": "",
                    "account_kind": "creator",
                    "is_active": True,
                },
            ]
        )
        self.workspaces = [{"id": "ws-1", "name": "Clips Kitty"}]
        self.publications: dict[str, dict] = {}
        self.uploads: dict[str, dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.fail_publish = False
        self.fail_next: int | None = None
        self.publish_delay_reads = 1  # reads before a rendition shows published
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._counter = 0

    # ---- lifecycle -------------------------------------------------------

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "FakeOpenPost":
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep pytest output clean
                return

            def _body(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if not raw:
                    return {}
                try:
                    return json.loads(raw)
                except ValueError:
                    return {}

            def _send(self, status: int, payload=None):
                body = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _problem(self, status: int, detail: str, title: str = "Error"):
                self._send(
                    status,
                    {"title": title, "status": status, "detail": detail},
                )

            def _authorised(self) -> bool:
                header = self.headers.get("Authorization") or ""
                return header == f"Bearer {outer.token}"

            def do_GET(self):
                path = self.path.split("?")[0]
                outer.requests.append(("GET", self.path))
                if path == "/api/v1/ready":
                    return self._send(200, {"status": "ready", "database": "ok"})
                if not self._authorised():
                    return self._problem(401, "token is missing or invalid", "Unauthorized")
                if path == "/api/v1/workspaces":
                    return self._send(200, outer.workspaces)
                if path == "/api/v1/accounts":
                    return self._send(200, outer.accounts)
                if path == "/api/v1/accounts/providers":
                    return self._send(200, [{"platform": "youtube", "display_name": "YouTube"}])
                if path.startswith("/api/v1/publications/"):
                    publication_id = path.rsplit("/", 1)[-1]
                    row = outer.publications.get(publication_id)
                    if row is None:
                        return self._problem(404, "publication not found", "Not Found")
                    outer._tick(publication_id)
                    return self._send(200, row)
                if path == "/api/v1/publications":
                    return self._send(200, list(outer.publications.values()))
                if path == "/api/v1/jobs/fake":
                    return self._send(200, {"id": "fake", "status": "completed"})
                return self._problem(404, "no such route", "Not Found")

            def do_POST(self):
                path = self.path.split("?")[0]
                outer.requests.append(("POST", self.path))
                body = self._body()
                if not self._authorised():
                    return self._problem(401, "token is missing or invalid", "Unauthorized")

                if path == "/api/v1/media/upload-session":
                    if not body.get("workspace_id"):
                        return self._send(
                            422,
                            {
                                "title": "Unprocessable Entity",
                                "status": 422,
                                "detail": "validation failed",
                                "errors": [
                                    {
                                        "message": "expected required property workspace_id",
                                        "location": "body",
                                    }
                                ],
                            },
                        )
                    outer._counter += 1
                    media_id = f"media-{outer._counter}"
                    outer.uploads[media_id] = {"size": body.get("size", 0), "bytes": 0}
                    return self._send(
                        200,
                        {
                            "media_id": media_id,
                            "upload": {
                                "method": "PUT",
                                "url": f"/api/v1/media/upload-session/{media_id}/content",
                                "headers": {"Content-Type": "video/mp4"},
                            },
                        },
                    )

                if path.startswith("/api/v1/media/upload-session/") and path.endswith("/complete"):
                    media_id = path.split("/")[-2]
                    row = outer.uploads.get(media_id, {})
                    return self._send(
                        200,
                        {
                            "id": media_id,
                            "url": f"/media/{media_id}",
                            "mime_type": "video/mp4",
                            "size": row.get("size", 0),
                        },
                    )

                if path == "/api/v1/publications":
                    required = ("workspace_id", "title", "content_profile", "source_text")
                    missing = [key for key in required if not body.get(key)]
                    if missing:
                        return self._send(
                            422,
                            {
                                "title": "Unprocessable Entity",
                                "status": 422,
                                "detail": "validation failed",
                                "errors": [
                                    {"message": f"{key} is required", "location": "body"}
                                    for key in missing
                                ],
                            },
                        )
                    outer._counter += 1
                    publication_id = f"pub-{outer._counter}"
                    renditions = [
                        {
                            "id": f"rend-{publication_id}-{account_id}",
                            "platform": outer._platform_of(account_id),
                            "social_account_id": account_id,
                            "status": "draft",
                            "body": body.get("source_text", ""),
                            "title": body.get("title", ""),
                            "external_id": "",
                            "external_url": "",
                            "error_message": "",
                        }
                        for account_id in body.get("social_account_ids") or []
                    ]
                    outer.publications[publication_id] = {
                        "id": publication_id,
                        "workspace_id": body["workspace_id"],
                        "title": body.get("title", ""),
                        "source_text": body.get("source_text", ""),
                        "status": "draft",
                        "revision": 1,
                        "scheduled_at": body.get("scheduled_at", ""),
                        "renditions": renditions,
                    }
                    return self._send(200, outer.publications[publication_id])

                if path.startswith("/api/v1/publications/"):
                    tail = path.rsplit("/", 1)[-1]
                    publication_id = path.split("/")[4]
                    row = outer.publications.get(publication_id)
                    if row is None:
                        return self._problem(404, "publication not found", "Not Found")
                    if tail == "publish-now" or tail == "schedule":
                        if body.get("expected_revision") != row["revision"]:
                            return self._problem(
                                409, "revision conflict", "Conflict"
                            )
                        if outer.fail_publish:
                            return self._problem(
                                503, "failed to enqueue publication", "Service Unavailable"
                            )
                        if not row["renditions"]:
                            return self._problem(
                                503,
                                "failed to enqueue publication: publication has no "
                                "destinations to authorize",
                                "Service Unavailable",
                            )
                        row["status"] = "scheduled" if tail == "schedule" else "publishing"
                        for rendition in row["renditions"]:
                            rendition["status"] = (
                                "scheduled" if tail == "schedule" else "publishing"
                            )
                        outer._remaining = outer.publish_delay_reads
                        return self._send(200, {"job_id": "fake"})
                    if tail == "cancel":
                        row["status"] = "failed"
                        for rendition in row["renditions"]:
                            rendition["status"] = "failed"
                        return self._send(200, {"ok": True})
                    if tail == "retry-failed":
                        for rendition in row["renditions"]:
                            if rendition["status"] == "failed":
                                rendition["status"] = "publishing"
                        return self._send(200, {"ok": True})
                return self._problem(404, "no such route", "Not Found")

            def do_PUT(self):
                path = self.path.split("?")[0]
                outer.requests.append(("PUT", self.path))
                if not self._authorised():
                    return self._problem(401, "token is missing or invalid", "Unauthorized")
                if "/media/upload-session/" in path and path.endswith("/content"):
                    media_id = path.split("/")[-2]
                    length = int(self.headers.get("Content-Length") or 0)
                    chunk = self.rfile.read(length) if length else b""
                    if media_id in outer.uploads:
                        outer.uploads[media_id]["bytes"] = len(chunk)
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._problem(404, "no such route", "Not Found")

            def do_DELETE(self):
                path = self.path.split("?")[0]
                outer.requests.append(("DELETE", self.path))
                if not self._authorised():
                    return self._problem(401, "token is missing or invalid", "Unauthorized")
                publication_id = path.rsplit("/", 1)[-1]
                outer.publications.pop(publication_id, None)
                return self._send(204, None)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # ---- helpers ---------------------------------------------------------

    def _platform_of(self, account_id: str) -> str:
        for row in self.accounts:
            if row["id"] == account_id:
                return row["platform"]
        return ""

    def _tick(self, publication_id: str) -> None:
        """Deliver on the next read, the way a worker would."""
        row = self.publications.get(publication_id)
        if not row:
            return
        remaining = getattr(self, "_remaining", 0)
        if row["status"] not in ("publishing", "scheduled"):
            return
        if remaining > 0:
            self._remaining = remaining - 1
            return
        row["status"] = "published"
        for rendition in row["renditions"]:
            rendition["status"] = "published"
            rendition["external_id"] = f"ext-{rendition['id']}"
            rendition["external_url"] = f"https://example.test/{rendition['id']}"
