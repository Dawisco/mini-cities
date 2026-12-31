"""Local HTTP test server for Mini Cities static web app and rendered map tiles."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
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

from live_feeds import CITIES, handle_api_request  # noqa: E402

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self' https://unpkg.com https://static.cloudflareinsights.com; "
    "style-src 'self' https://unpkg.com 'unsafe-inline'; "
    "img-src 'self' https://tiles.minicities.net data: blob:; "
    "connect-src 'self' https://tiles.minicities.net https://cloudflareinsights.com; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _allowed_origins(port: int) -> set[str]:
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    extra = os.environ.get("MINICITIES_ALLOWED_ORIGIN", "").strip()
    if extra:
        origins.add(extra)
    return origins


class MiniCitiesHandler(SimpleHTTPRequestHandler):
    """Serve static frontend assets from web/ and rendered tiles from output/tiles/."""

    allowed_origins: set[str] = set()

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".json": "application/json; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
        ".pmtiles": "application/vnd.pmtiles",
    }

    def list_directory(self, path: str):
        self.send_error(HTTPStatus.FORBIDDEN, "Directory listing disabled")
        return None

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", CSP_HEADER)
        split_url = urlsplit(self.path)
        req_path = split_url.path
        req_query = split_url.query
        if req_path.startswith("/api/"):
            origin = (self.headers.get("Origin") or "").strip()
            if origin and origin in self.allowed_origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Cache-Control", "no-store")
        elif req_path.startswith("/tiles/"):
            parts = [p for p in req_path.split("/") if p]
            is_pmtiles = req_path.endswith(".pmtiles")
            is_versioned_asset = is_pmtiles or (
                "v=" in req_query
                and (
                    any(seg in {"ligne_claire", "_depth", "traffic", "places"} for seg in parts[2:])
                    or (len(parts) >= 3 and parts[-1] == "minimap.png")
                )
            )
            if is_versioned_asset:
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            else:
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
        ext = Path(path).suffix.lower()
        if ext in self.extensions_map:
            return self.extensions_map[ext]
        mime, _ = mimetypes.guess_type(path)
        return mime or "application/octet-stream"

    def _parse_single_range(self, range_header: str, file_size: int) -> tuple[int, int] | None:
        if not range_header or not range_header.startswith("bytes="):
            return None
        spec = range_header[6:].strip()
        if "," in spec or "-" not in spec:
            return None
        start_s, end_s = spec.split("-", 1)
        start_s = start_s.strip()
        end_s = end_s.strip()
        try:
            if start_s == "":
                # Suffix byte range: bytes=-N
                suffix_len = int(end_s)
                if suffix_len <= 0:
                    return None
                start = max(0, file_size - suffix_len)
                end = file_size - 1
            else:
                start = int(start_s)
                end = file_size - 1 if end_s == "" else min(int(end_s), file_size - 1)
        except ValueError:
            return None
        if start < 0 or start >= file_size or end < start:
            return None
        return start, end

    def _serve_file_with_range(self, target: Path, send_body: bool) -> None:
        if not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        file_size = target.stat().st_size
        ctype = self.guess_type(str(target))
        range_hdr = self.headers.get("Range")
        byte_range = self._parse_single_range(range_hdr, file_size) if range_hdr else None

        if range_hdr and byte_range is None:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if byte_range is not None:
            start, end = byte_range
            length = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Content-Length", str(length))
            self.end_headers()
            if send_body:
                with target.open("rb") as fh:
                    fh.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(file_size))
        self.end_headers()
        if send_body:
            with target.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    def _handle_clean_city_route(self, send_body: bool) -> bool:
        split = urlsplit(self.path)
        raw_path = split.path
        if not raw_path.startswith("/") or raw_path == "/":
            return False
        stripped = raw_path.strip("/")
        if "/" in stripped or stripped.lower() not in CITIES:
            return False
        city_slug = stripped.lower()
        if raw_path.endswith("/"):
            location = f"/{city_slug}" + (f"?{split.query}" if split.query else "")
            self.send_response(HTTPStatus.MOVED_PERMANENTLY)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        self._serve_file_with_range(WEB_ROOT / "index.html", send_body=send_body)
        return True

    def do_HEAD(self) -> None:
        split = urlsplit(self.path)
        if split.path == "/api" or split.path.startswith("/api/"):
            self.send_error(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed")
            return
        if self._handle_clean_city_route(send_body=False):
            return
        target = Path(self.translate_path(self.path))
        if target.name == "__forbidden__":
            self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
            return
        if target.is_dir():
            self.send_error(HTTPStatus.FORBIDDEN, "Directory listing disabled")
            return
        self._serve_file_with_range(target, send_body=False)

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
        if self._handle_clean_city_route(send_body=True):
            return

        target = Path(self.translate_path(self.path))
        if target.name == "__forbidden__":
            self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
            return
        if target.is_dir():
            self.send_error(HTTPStatus.FORBIDDEN, "Directory listing disabled")
            return
        self._serve_file_with_range(target, send_body=True)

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

    MiniCitiesHandler.allowed_origins = _allowed_origins(args.port)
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
