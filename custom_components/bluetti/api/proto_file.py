"""Helpers for the vendor-provided BLE decoder file."""

from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit, urlunsplit


def resolve_proto_file_url(gateway: str, prefix: str, value: str | None) -> str:
    """Resolve a decoder URL without sending credentials to another origin."""
    if not value or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("missing or invalid decoder file URL")
    base = urlsplit(gateway)
    url = urlsplit(value)
    if url.fragment or "\\" in value or not url.path or url.path.endswith("/"):
        raise ValueError("invalid decoder file URL")
    if url.scheme or url.netloc:
        if url.scheme != base.scheme or url.netloc != base.netloc:
            raise ValueError("decoder file URL is not on the configured gateway")
        return value

    path = "/" + url.path.lstrip("/")
    if not path.startswith("/api/"):
        path = prefix.rstrip("/") + path
    return urlunsplit((base.scheme, base.netloc, path, url.query, ""))


def has_cached_proto(path: str) -> bool:
    """An empty file left by an older version is not a cache hit."""
    candidate = Path(path)
    try:
        return candidate.is_file() and candidate.stat().st_size > 0
    except OSError:
        return False


def write_proto_file(path: str, chunks: list[bytes]) -> None:
    """Publish only a complete, non-empty file to the cache."""
    if not any(chunks):
        raise ValueError("empty decoder file")
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.writelines(chunks)
        tmp.replace(dest)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
