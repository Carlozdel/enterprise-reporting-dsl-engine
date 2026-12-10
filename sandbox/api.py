"""The fake vendor API.

GET /v1/vendors?page=1&page_size=100
    {"data": [...], "page": 1, "total": 1000, "next": "/v1/vendors?page=2&page_size=100"}
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

DATA_FILE = "vendors.json"


class _Handler(BaseHTTPRequestHandler):
    root: Path

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            self._reply(200, {"root": str(self.root), "pid": os.getpid()})
        elif url.path == "/v1/vendors":
            self._vendors(parse_qs(url.query))
        else:
            self._reply(404, {"error": "not found"})

    def _vendors(self, query: dict[str, list[str]]) -> None:
        try:
            page = int(query.get("page", ["1"])[0])
            size = int(query.get("page_size", ["100"])[0])
        except ValueError:
            page = size = 0
        if page < 1 or not 1 <= size <= 500:
            self._reply(400, {"error": "page must be 1 or more, page_size 1 to 500"})
            return
        # Read on every request, so reseeding needs no restart.
        vendors = json.loads((self.root / DATA_FILE).read_text(encoding="utf-8"))
        end = page * size
        following = f"/v1/vendors?page={page + 1}&page_size={size}" if end < len(vendors) else None
        self._reply(
            200,
            {
                "data": vendors[end - size : end],
                "page": page,
                "total": len(vendors),
                "next": following,
            },
        )

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def serve(root: Path, port: int) -> None:
    handler = type("Handler", (_Handler,), {"root": root})
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), int(sys.argv[2]))
