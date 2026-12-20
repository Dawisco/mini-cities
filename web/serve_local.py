"""Local HTTP test server for Mini Cities static web app and rendered map tiles."""

from __future__ import annotations

import argparse
import json
import mimetypes
import posixpath
import sys
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = (PROJECT_ROOT / "web").resolve()
TILES_ROOT = (PROJECT_ROOT / "output" / "tiles").resolve()

if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from live_feeds import handle_api_request  # noqa: E402


class MiniCitiesHandler(SimpleHTTPRequestHandler):
    """Serve static frontend assets from web/ and rendered tiles from output/tiles/."""

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".json": "application/json; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
    }

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        req_path = urlsplit(self.path).path
        if req_path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        elif req_path.startswith("/tiles/"):
            self.send_header("Cache-Control", "public, max-age=300")
        else:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def translate_path(self, path: str) -> str:
        """Map /tiles/* safely to output/tiles/* and all other paths to web/*."""
        raw_path = urlsplit(path).path
        clean_path = posixpath.normpath(unquote(raw_path))
        parts = [p for p in clean_path.split("/") if p and p != "."]

        if parts and parts[0] == "tiles":
            base_dir = TILES_ROOT
            rel_parts = parts[1:]
        else:
            base_dir = WEB_ROOT
            rel_parts = parts

        candidate = base_dir.joinpath(*rel_parts).resolve()
        try:
            candidate.relative_to(base_dir)
        except ValueError:
            return str(base_dir / "__forbidden__")

        if candidate.is_dir():
            index_file = candidate / "index.html"
            if index_file.exists():
                return str(index_file)
        return str(candidate)

    def guess_type(self, path: str) -> str:
        mime, _ = mimetypes.guess_type(path)
        return mime or "application/octet-stream"

    def do_GET(self) -> None:
        split = urlsplit(self.path)
        if split.path == "/api" or split.path.startswith("/api/"):
            status_code, payload = handle_api_request(split.path, split.query)
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        target = Path(self.translate_path(self.path))
        if target.name == "__forbidden__":
            self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
            return
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:
        # Suppress normal noise while keeping non-200 issues visible in daemon log.
        if len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            super().log_message(format, *args)


def main() -> None:
    parser = argparse.ArgumentParser(description="Mini Cities local test server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Port to listen on (default: 8080)")
    args = parser.parse_args()

    if not WEB_ROOT.is_dir():
        raise FileNotFoundError(f"Missing web directory: {WEB_ROOT}")
    if not TILES_ROOT.is_dir():
        raise FileNotFoundError(f"Missing tiles directory: {TILES_ROOT}")

    server = ThreadingHTTPServer((args.host, args.port), MiniCitiesHandler)
    print(f"Mini Cities local server running at http://{args.host}:{args.port}/", flush=True)
    print(f"  web root : {WEB_ROOT}", flush=True)
    print(f"  tiles    : {TILES_ROOT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
