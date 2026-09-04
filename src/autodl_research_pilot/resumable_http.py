#!/usr/bin/env python3
"""Download one HTTP object with validated, resumable range chunks.

Completed chunks are reusable after an interrupted run.  The final object has
one writer: chunks are assembled in order into a temporary file and published
with an atomic rename.  No checksum is computed or stored unless the caller
provides an expected SHA-256 value.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen


DEFAULT_CHUNK_SIZE = 32 * 1024 * 1024
DEFAULT_WORKERS = 4
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF = 0.5
DEFAULT_TIMEOUT = 30.0
READ_SIZE = 1024 * 1024

_CONTENT_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$", re.IGNORECASE)
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")


class DownloadError(RuntimeError):
    """A credential-safe probe, range, assembly, or integrity failure."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        self.retryable = retryable
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class RemoteObject:
    length: int
    range_supported: bool
    probe: str
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    start: int
    end: int
    total: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


def sanitize_url(url: str) -> str:
    """Remove query, fragment, and user-info from a URL used in JSON output."""

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL is invalid") from exc
    if parsed.scheme not in {"http", "https"} or not hostname:
        raise ValueError("URL must be absolute HTTP or HTTPS")
    safe_host = f"[{hostname}]" if ":" in hostname else hostname
    safe_netloc = safe_host if port is None else f"{safe_host}:{port}"
    return urlunsplit((parsed.scheme, safe_netloc, parsed.path, "", ""))


def _open(request: Request, timeout: float) -> Any:
    try:
        return urlopen(request, timeout=timeout)  # nosec B310 - URL is explicit caller input
    except HTTPError as exc:
        try:
            status = int(exc.code)
        finally:
            exc.close()
        raise DownloadError(
            f"HTTP request failed with status {status}",
            retryable=status in {408, 429, 500, 502, 503, 504},
        ) from None
    except (URLError, TimeoutError, OSError) as exc:
        raise DownloadError(
            f"HTTP transport failed ({type(getattr(exc, 'reason', exc)).__name__})",
            retryable=True,
        ) from None


def _nonnegative_length(value: str | None, label: str) -> int:
    if value is None:
        raise DownloadError(f"{label} is missing")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise DownloadError(f"{label} is invalid") from None
    if result < 0:
        raise DownloadError(f"{label} is invalid")
    return result


def _parse_content_range(value: str | None) -> tuple[int, int, int]:
    match = _CONTENT_RANGE.fullmatch((value or "").strip())
    if match is None:
        raise DownloadError("Content-Range is missing or invalid")
    start, end, total = (int(item) for item in match.groups())
    if start > end or end >= total:
        raise DownloadError("Content-Range bounds are invalid")
    return start, end, total


def _identity_headers(headers: Any) -> tuple[str | None, str | None]:
    etag = headers.get("ETag")
    if isinstance(etag, str) and etag.strip().startswith("W/"):
        etag = None
    etag = etag.strip() if isinstance(etag, str) and etag.strip() else None
    modified = headers.get("Last-Modified")
    modified = (
        modified.strip()
        if isinstance(modified, str) and modified.strip()
        else None
    )
    return etag, modified


def probe_remote(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> RemoteObject:
    """Read object length and prove byte-range behavior before downloading."""

    sanitize_url(url)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and > 0")

    head_length: int | None = None
    try:
        response = _open(
            Request(
                url,
                method="HEAD",
                headers={"Accept-Encoding": "identity", "User-Agent": "autodl-resumable-http/1"},
            ),
            timeout,
        )
        try:
            status = int(getattr(response, "status", response.getcode()))
            if 200 <= status < 300:
                etag, modified = _identity_headers(response.headers)
                try:
                    head_length = _nonnegative_length(
                        response.headers.get("Content-Length"), "HEAD Content-Length"
                    )
                except DownloadError:
                    head_length = None
                accepts_ranges = "bytes" in (
                    response.headers.get("Accept-Ranges", "").casefold()
                )
                if head_length == 0:
                    return RemoteObject(
                        length=0,
                        range_supported=True,
                        probe="HEAD",
                        etag=etag,
                        last_modified=modified,
                    )
                if head_length is not None and accepts_ranges:
                    return RemoteObject(
                        length=head_length,
                        range_supported=True,
                        probe="HEAD",
                        etag=etag,
                        last_modified=modified,
                    )
        finally:
            response.close()
    except DownloadError:
        # HEAD is optional in HTTP deployments.  The exact 0-0 request below is
        # the authoritative fallback and also proves range support.
        pass

    response = _open(
        Request(
            url,
            method="GET",
            headers={
                "Range": "bytes=0-0",
                "Accept-Encoding": "identity",
                "User-Agent": "autodl-resumable-http/1",
            },
        ),
        timeout,
    )
    try:
        status = int(getattr(response, "status", response.getcode()))
        if status != 206:
            raise DownloadError("range probe did not return HTTP 206")
        start, end, total = _parse_content_range(response.headers.get("Content-Range"))
        if (start, end) != (0, 0):
            raise DownloadError("range probe returned the wrong byte interval")
        if head_length is not None and head_length != total:
            raise DownloadError("HEAD and range probe lengths disagree")
        try:
            body = response.read()
        except Exception:
            raise DownloadError("range probe body could not be read") from None
        if len(body) != 1:
            raise DownloadError("range probe returned the wrong body length")
        etag, modified = _identity_headers(response.headers)
        return RemoteObject(
            length=total,
            range_supported=True,
            probe="GET bytes=0-0",
            etag=etag,
            last_modified=modified,
        )
    finally:
        response.close()


def _chunks(total: int, chunk_size: int) -> list[Chunk]:
    return [
        Chunk(
            index=index,
            start=start,
            end=min(total - 1, start + chunk_size - 1),
            total=total,
        )
        for index, start in enumerate(range(0, total, chunk_size))
    ]


def _chunk_path(parts: Path, chunk: Chunk) -> Path:
    return parts / (
        f"{chunk.index:08d}-{chunk.start:020d}-{chunk.end:020d}"
        f"-of-{chunk.total:020d}.chunk"
    )


def _valid_chunk(path: Path, chunk: Chunk) -> bool:
    try:
        return path.is_file() and path.stat().st_size == chunk.length
    except OSError:
        return False


def _download_chunk_once(
    url: str,
    chunk: Chunk,
    destination: Path,
    *,
    total: int,
    timeout: float,
    if_range: str | None,
) -> None:
    temporary = destination.with_name(destination.name + ".partial")
    temporary.unlink(missing_ok=True)
    headers = {
        "Range": f"bytes={chunk.start}-{chunk.end}",
        "Accept-Encoding": "identity",
        "User-Agent": "autodl-resumable-http/1",
    }
    if if_range is not None:
        headers["If-Range"] = if_range
    response = _open(
        Request(
            url,
            method="GET",
            headers=headers,
        ),
        timeout,
    )
    try:
        status = int(getattr(response, "status", response.getcode()))
        if status != 206:
            raise DownloadError("chunk request did not return HTTP 206")
        observed = _parse_content_range(response.headers.get("Content-Range"))
        if observed != (chunk.start, chunk.end, total):
            raise DownloadError("chunk response returned the wrong Content-Range")
        content_length = response.headers.get("Content-Length")
        if content_length is not None and _nonnegative_length(
            content_length, "chunk Content-Length"
        ) != chunk.length:
            raise DownloadError("chunk Content-Length does not match its range")

        written = 0
        try:
            with temporary.open("wb") as handle:
                while True:
                    block = response.read(READ_SIZE)
                    if not block:
                        break
                    written += len(block)
                    if written > chunk.length:
                        raise DownloadError("chunk body is longer than its range")
                    handle.write(block)
                handle.flush()
                os.fsync(handle.fileno())
        except DownloadError:
            raise
        except Exception:
            raise DownloadError("chunk response body could not be written") from None
        if written != chunk.length:
            raise DownloadError("chunk body length does not match its range")
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    finally:
        response.close()


def _download_chunk(
    url: str,
    chunk: Chunk,
    destination: Path,
    *,
    total: int,
    timeout: float,
    retries: int,
    backoff: float,
    if_range: str | None,
) -> None:
    last_error: DownloadError | None = None
    for attempt in range(retries + 1):
        try:
            _download_chunk_once(
                url,
                chunk,
                destination,
                total=total,
                timeout=timeout,
                if_range=if_range,
            )
            return
        except DownloadError as exc:
            last_error = exc
            if not exc.retryable:
                break
            if attempt < retries and backoff:
                time.sleep(backoff * (2**attempt))
    assert last_error is not None
    raise last_error


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(READ_SIZE), b""):
            digest.update(block)
    return digest.hexdigest()


def _bind_parts_identity(parts: Path, identity: dict[str, Any]) -> None:
    manifest = parts / "object-identity.json"
    if manifest.exists():
        try:
            existing = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise DownloadError("existing chunk identity manifest is unreadable") from None
        if existing != identity:
            raise DownloadError(
                "remote object identity changed; use a new output path or remove the old .parts directory"
            )
        return
    if any(parts.glob("*.chunk")):
        raise DownloadError("existing chunks have no object identity manifest")
    temporary = manifest.with_name(manifest.name + ".partial")
    temporary.write_text(
        json.dumps(identity, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    os.replace(temporary, manifest)


def _cleanup_parts(parts: Path, chunks: list[Chunk]) -> None:
    for chunk in chunks:
        try:
            _chunk_path(parts, chunk).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        (parts / "object-identity.json").unlink(missing_ok=True)
    except OSError:
        pass
    try:
        parts.rmdir()
    except OSError:
        pass


def download(
    url: str,
    output: str | Path,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    workers: int = DEFAULT_WORKERS,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    timeout: float = DEFAULT_TIMEOUT,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Download *url* to *output*, retaining valid chunks after failure."""

    safe_source = sanitize_url(url)
    for value, label, minimum in (
        (chunk_size, "chunk_size", 1),
        (workers, "workers", 1),
        (retries, "retries", 0),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{label} must be an integer >= {minimum}")
    if not isinstance(backoff, (int, float)) or isinstance(backoff, bool):
        raise ValueError("backoff must be a number >= 0")
    if not math.isfinite(float(backoff)) or backoff < 0:
        raise ValueError("backoff must be finite and >= 0")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
        raise ValueError("timeout must be a number > 0")
    if not math.isfinite(float(timeout)) or timeout <= 0:
        raise ValueError("timeout must be finite and > 0")
    expected = None
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(
            expected_sha256.strip()
        ):
            raise ValueError("expected_sha256 must contain 64 hexadecimal characters")
        expected = expected_sha256.strip().lower()

    remote = probe_remote(url, timeout=float(timeout))
    destination = Path(output).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    parts = destination.with_name(destination.name + ".parts")
    chunks = _chunks(remote.length, chunk_size)
    if remote.length > 0 and expected is None and not (remote.etag or remote.last_modified):
        raise DownloadError(
            "remote object has no strong ETag or Last-Modified; supply an authoritative --sha256"
        )
    identity = {
        "source": safe_source,
        "length": remote.length,
        "etag": remote.etag,
        "last_modified": remote.last_modified,
        "expected_sha256": expected,
    }
    if_range = remote.etag or remote.last_modified

    if destination.is_file() and destination.stat().st_size == remote.length:
        if expected is not None and _sha256_file(destination) == expected:
            result: dict[str, Any] = {
                "ok": True,
                "source": safe_source,
                "output": str(destination),
                "bytes": remote.length,
                "chunks": len(chunks),
                "downloaded_chunks": 0,
                "resumed_chunks": len(chunks),
                "probe": remote.probe,
                "existing_output": True,
            }
            if expected is not None:
                result["sha256"] = expected
                result["sha256_verified"] = True
            return result

    if not chunks:
        temporary = destination.with_name(destination.name + ".assembling.partial")
        with temporary.open("wb") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        empty_sha256 = hashlib.sha256(b"").hexdigest() if expected is not None else None
        if expected is not None and empty_sha256 != expected:
            temporary.unlink(missing_ok=True)
            raise DownloadError("assembled file SHA-256 does not match the expected value")
        os.replace(temporary, destination)
        return {
            "ok": True,
            "source": safe_source,
            "output": str(destination),
            "bytes": 0,
            "chunks": 0,
            "downloaded_chunks": 0,
            "resumed_chunks": 0,
            "probe": remote.probe,
            "existing_output": False,
            **(
                {"sha256": expected, "sha256_verified": True}
                if expected is not None
                else {}
            ),
        }

    parts.mkdir(parents=True, exist_ok=True)
    _bind_parts_identity(parts, identity)
    resumed = [chunk for chunk in chunks if _valid_chunk(_chunk_path(parts, chunk), chunk)]
    missing = [chunk for chunk in chunks if chunk not in resumed]
    failures: list[tuple[int, DownloadError]] = []
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(missing)))) as executor:
        futures = {
            executor.submit(
                _download_chunk,
                url,
                chunk,
                _chunk_path(parts, chunk),
                total=remote.length,
                timeout=float(timeout),
                retries=retries,
                backoff=float(backoff),
                if_range=if_range,
            ): chunk
            for chunk in missing
        }
        for future in as_completed(futures):
            chunk = futures[future]
            try:
                future.result()
            except CancelledError:
                continue
            except DownloadError as exc:
                failures.append((chunk.index, exc))
                for pending in futures:
                    if not pending.done():
                        pending.cancel()
    if failures:
        index, error = min(failures, key=lambda item: item[0])
        raise DownloadError(f"chunk {index} failed: {error}")

    assembly = destination.with_name(destination.name + ".assembling.partial")
    assembly.unlink(missing_ok=True)
    digest = hashlib.sha256() if expected is not None else None
    assembled = 0
    try:
        with assembly.open("wb") as target:
            for chunk in chunks:
                path = _chunk_path(parts, chunk)
                if not _valid_chunk(path, chunk):
                    raise DownloadError(f"chunk {chunk.index} is missing or has the wrong length")
                with path.open("rb") as source:
                    while True:
                        block = source.read(READ_SIZE)
                        if not block:
                            break
                        target.write(block)
                        assembled += len(block)
                        if digest is not None:
                            digest.update(block)
            target.flush()
            os.fsync(target.fileno())
        if assembled != remote.length:
            raise DownloadError("assembled file length does not match the remote object")
        observed_sha256 = digest.hexdigest() if digest is not None else None
        if expected is not None and observed_sha256 != expected:
            # The expected object identity proves that this complete set is not
            # reusable, even though every HTTP range was structurally valid.
            _cleanup_parts(parts, chunks)
            raise DownloadError("assembled file SHA-256 does not match the expected value")
        os.replace(assembly, destination)
    except Exception:
        assembly.unlink(missing_ok=True)
        raise

    _cleanup_parts(parts, chunks)
    result = {
        "ok": True,
        "source": safe_source,
        "output": str(destination),
        "bytes": remote.length,
        "chunks": len(chunks),
        "downloaded_chunks": len(missing),
        "resumed_chunks": len(resumed),
        "probe": remote.probe,
        "existing_output": False,
    }
    if expected is not None:
        result["sha256"] = expected
        result["sha256_verified"] = True
    return result


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(
        description="Validated resumable HTTP range downloader"
    )
    parser.add_argument("url")
    parser.add_argument("output")
    parser.add_argument("--chunk-size-mib", type=float, default=32.0)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES)
    parser.add_argument("--backoff", type=float, default=DEFAULT_BACKOFF)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--sha256", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        if not math.isfinite(args.chunk_size_mib) or args.chunk_size_mib <= 0:
            raise ValueError("chunk-size-mib must be finite and > 0")
        chunk_size = math.ceil(args.chunk_size_mib * 1024 * 1024)
        result = download(
            args.url,
            args.output,
            chunk_size=chunk_size,
            workers=args.workers,
            retries=args.retries,
            backoff=args.backoff,
            timeout=args.timeout,
            expected_sha256=args.sha256,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (DownloadError, OSError, ValueError) as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
