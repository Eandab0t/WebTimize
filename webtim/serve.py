"""Stdlib static server for small panels: serves .br/.gz sidecars and sets cache headers.

    webtim-serve OUTPUT_DIR [--port 8000]          # or: python -m webtim.serve

Meant for local/small deployments. For production traffic prefer nginx or Caddy (see serve_config.py).
"""
import os
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

import click

from webtim import __version__
from webtim.branding import BrandedCommand, show_banner
from webtim.serve_config import LONG
from webtim.transforms import HASHED_RE, asset_type

SIDECARS = (("br", ".br"), ("gzip", ".gz"))


def parse_accept_encoding(header: str) -> dict:
    """Map encoding -> q from an Accept-Encoding header. `q=0` means "must not be used"."""
    weights = {}
    for part in (header or "").split(","):
        token, _, rest = part.partition(";")
        name = token.strip().lower()
        if not name:
            continue
        q = 1.0
        for param in rest.split(";"):
            key, _, value = param.partition("=")
            if key.strip().lower() == "q":
                try:
                    q = float(value.strip())
                except ValueError:
                    q = 0.0
        weights[name] = max(weights.get(name, 0.0), min(max(q, 0.0), 1.0))
    return weights


def accepts_identity(header: str) -> bool:
    """Whether the response may use no content coding, per the explicit identity/wildcard q-values."""
    weights = parse_accept_encoding(header)
    if not weights:
        return True
    if "identity" in weights:
        return weights["identity"] > 0
    if "*" in weights:
        return weights["*"] > 0
    return True


def choose_encoding(header: str, available) -> str | None:
    """Pick the acceptable encoding with the highest q; `br` wins a tie. None when nothing qualifies.

    `*` covers every encoding the client did not name. An explicit `q=0` (or a header that names
    only encodings we do not have) always wins over the wildcard, per RFC 9110.
    """
    weights = parse_accept_encoding(header)
    if not weights:
        return None
    star = weights.get("*", 0.0)
    best, best_q = None, 0.0
    for enc, _ in SIDECARS:
        if enc not in available:
            continue
        q = weights.get(enc, star)
        if q <= 0:
            continue
        if q > best_q or (q == best_q and enc == "br"):
            best, best_q = enc, q
    return best


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".otf": "font/otf",
    }

    def guess_type(self, path):
        """Answer with the manifest's type so the served asset and its entry cannot disagree.

        Windows' stdlib mimetypes has no `.webp`, so a converted image was served as
        `application/octet-stream` while the manifest promised `image/webp`, and Inspector's verify
        called the correctly deployed file a type mismatch. `asset_type` is the manifest's own table,
        so this also keeps the font entries above from drifting from it.
        """
        return asset_type(PurePosixPath(path))

    def _inside_directory(self, path) -> bool:
        root = Path(self.directory).resolve()
        try:
            Path(path).resolve(strict=False).relative_to(root)
        except (OSError, ValueError):
            return False
        return True

    def translate_path(self, path):
        """Resolve the stdlib path, refusing links that leave the served directory.

        `SimpleHTTPRequestHandler` normally follows a symlink inside its directory to any readable
        file on disk. Build output contains regular files, but `webtim-serve` also accepts a
        user-supplied directory, so keep a static outside link from becoming a local-file endpoint.
        A missing path is returned for a refusal so the inherited 404 behavior remains unchanged.
        """
        candidate = Path(super().translate_path(path))
        root = Path(self.directory).resolve()
        if not self._inside_directory(candidate):
            return str(root / ".webtim-refused-path")
        return str(candidate)

    def _etag(self, path: str, encoding: str | None) -> str:
        """Entity tag for a representation; each content coding is a different entity."""
        stat = os.stat(path)
        return f'"{stat.st_size:x}-{stat.st_mtime_ns:x}-{encoding or "identity"}"'

    def _not_modified(self, path: str, encoding: str | None) -> tuple[str, bool]:
        """Return (etag, True) when a conditional GET or HEAD still matches the file.

        `If-None-Match` wins over `If-Modified-Since` per RFC 9110. The timestamp comes from the
        original file, so both identity and sidecar responses revalidate against the same file.
        """
        etag = self._etag(path, encoding)
        none_match = self.headers.get("If-None-Match")
        if none_match is not None:
            for candidate in none_match.split(","):
                candidate = candidate.strip()
                if candidate == "*" or candidate.removeprefix("W/") == etag:
                    return etag, True
            return etag, False
        modified_since = self.headers.get("If-Modified-Since")
        if modified_since is not None:
            try:
                since = parsedate_to_datetime(modified_since)
            except (TypeError, IndexError, OverflowError, ValueError):
                return etag, False
            if since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
            last_modified = datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc).replace(microsecond=0)
            if last_modified <= since.astimezone(timezone.utc):
                return etag, True
        return etag, False

    def _send_not_modified(self, etag: str) -> None:
        self._response_etag = etag
        self.send_response(304)
        self.end_headers()

    def send_head(self):
        self._response_etag = None
        path = self.translate_path(self.path)
        if os.path.isdir(path) and self.path.split("?")[0].endswith("/"):
            path = os.path.join(path, "index.html")
        accepts = self.headers.get("Accept-Encoding", "")
        available = {
            enc for enc, ext in SIDECARS
            if os.path.isfile(path) and os.path.isfile(path + ext)
            and self._inside_directory(path + ext)
        }
        encoding = choose_encoding(accepts, available)
        if encoding is not None:
            ext = next(ext for enc, ext in SIDECARS if enc == encoding)
            etag, not_modified = self._not_modified(path, encoding)
            if not_modified:
                self._send_not_modified(etag)
                return None
            modified = os.stat(path).st_mtime
            f = open(path + ext, "rb")
            self.send_response(200)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
            self.send_header("Content-Encoding", encoding)
            self.send_header("Last-Modified", self.date_time_string(modified))
            self._response_etag = etag
            self.end_headers()
            return f
        if not accepts_identity(accepts):
            self.send_error(406, "No acceptable content coding")
            return None
        if os.path.isfile(path):
            etag, not_modified = self._not_modified(path, None)
            if not_modified:
                self._send_not_modified(etag)
                return None
            self._response_etag = etag
        return super().send_head()

    def end_headers(self):
        self.send_header("Vary", "Accept-Encoding")
        hashed = re.search(HASHED_RE, self.path.split("?")[0])
        self.send_header("Cache-Control", LONG if hashed else "no-cache")
        if getattr(self, "_response_etag", None):
            self.send_header("ETag", self._response_etag)
        super().end_headers()


@click.command(cls=BrandedCommand)
@click.version_option(__version__, prog_name="webtim-serve")
@click.argument("directory", type=click.Path(exists=True, file_okay=False))
@click.option("--port", default=8000, show_default=True)
@click.option("--host", default="127.0.0.1", show_default=True)
def main(directory, port, host):
    show_banner()
    click.echo(f"Serving {directory} on http://{host}:{port}")
    ThreadingHTTPServer((host, port), partial(Handler, directory=directory)).serve_forever()


if __name__ == "__main__":
    main()
