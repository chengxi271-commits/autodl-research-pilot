from __future__ import annotations

import hashlib
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from autodl_research_pilot.resumable_http import DownloadError, download, main


class RangeFixture:
    def __init__(
        self,
        data: bytes,
        *,
        head_supported: bool = True,
        wrong_range: bool = False,
        short_range: bool = False,
        ignore_range: bool = False,
        fail_once_start: int | None = None,
        etag: str | None = None,
    ) -> None:
        self.data = data
        self.head_supported = head_supported
        self.wrong_range = wrong_range
        self.short_range = short_range
        self.ignore_range = ignore_range
        self.fail_once_start = fail_once_start
        self.etag = etag or f'"{hashlib.sha256(data).hexdigest()}"'
        self.failed_once = False
        self.ranges: list[tuple[int, int]] = []
        self.lock = threading.Lock()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format, *args):
                return

            def do_HEAD(self):
                if not fixture.head_supported:
                    self.send_response(405)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(fixture.data)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", fixture.etag)
                self.end_headers()

            def do_GET(self):
                header = self.headers.get("Range", "")
                if not header.startswith("bytes=") or "-" not in header:
                    self.send_response(400)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start_text, end_text = header.removeprefix("bytes=").split("-", 1)
                start, end = int(start_text), int(end_text)
                with fixture.lock:
                    fixture.ranges.append((start, end))
                    should_fail = (
                        fixture.fail_once_start == start and not fixture.failed_once
                    )
                    if should_fail:
                        fixture.failed_once = True
                if should_fail:
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if fixture.ignore_range:
                    body = fixture.data
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("ETag", fixture.etag)
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = fixture.data[start : end + 1]
                content_start = start + 1 if fixture.wrong_range else start
                if fixture.short_range and len(body) > 1:
                    body = body[:-1]
                self.send_response(206)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", fixture.etag)
                self.send_header(
                    "Content-Range",
                    f"bytes {content_start}-{end}/{len(fixture.data)}",
                )
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def url(self, query: str = "") -> str:
        host, port = self.server.server_address
        suffix = f"?{query}" if query else ""
        return f"http://{host}:{port}/artifact.bin{suffix}"


class ResumableHttpTests(unittest.TestCase):
    def test_parallel_success_uses_validated_ranges_and_atomic_output(self):
        data = bytes(range(251)) * 1000
        with tempfile.TemporaryDirectory() as directory, RangeFixture(data) as fixture:
            output = Path(directory) / "artifact.bin"
            result = download(
                fixture.url(),
                output,
                chunk_size=32 * 1024,
                workers=3,
                retries=0,
            )

            self.assertEqual(output.read_bytes(), data)
            self.assertTrue(result["ok"])
            self.assertEqual(result["bytes"], len(data))
            self.assertEqual(result["downloaded_chunks"], result["chunks"])
            self.assertTrue(all(end >= start for start, end in fixture.ranges))
            self.assertFalse(output.with_name("artifact.bin.assembling.partial").exists())
            self.assertFalse(output.with_name("artifact.bin.parts").exists())

    def test_completed_chunks_resume_after_one_range_fails(self):
        chunk_size = 16 * 1024
        data = b"resumable-data-" * 20_000
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, fail_once_start=chunk_size
        ) as fixture:
            output = Path(directory) / "resume.bin"
            with self.assertRaisesRegex(DownloadError, "chunk 1 failed"):
                download(
                    fixture.url(),
                    output,
                    chunk_size=chunk_size,
                    workers=4,
                    retries=0,
                )

            parts = output.with_name("resume.bin.parts")
            completed = list(parts.glob("*.chunk"))
            self.assertTrue(completed)
            completed_starts = {
                int(path.name.split("-")[1]) for path in completed
            }
            counts_before = {
                start: sum(request_start == start for request_start, _ in fixture.ranges)
                for start in completed_starts
            }

            result = download(
                fixture.url(),
                output,
                chunk_size=chunk_size,
                workers=4,
                retries=0,
            )

            self.assertEqual(output.read_bytes(), data)
            self.assertGreater(result["resumed_chunks"], 0)
            for start, count in counts_before.items():
                self.assertEqual(
                    sum(request_start == start for request_start, _ in fixture.ranges),
                    count,
                )

    def test_changed_object_identity_never_reuses_old_chunks(self):
        first = b"A" * 64
        second = b"B" * 64
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "changed.bin"
            with RangeFixture(first, fail_once_start=32) as fixture:
                with self.assertRaises(DownloadError):
                    download(
                        fixture.url(),
                        output,
                        chunk_size=32,
                        workers=1,
                        retries=0,
                    )
            with RangeFixture(second) as fixture:
                with self.assertRaisesRegex(DownloadError, "identity changed"):
                    download(fixture.url(), output, chunk_size=32, workers=1)

    def test_same_length_existing_output_is_not_trusted_without_expected_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "artifact.bin"
            output.write_bytes(b"AAAA")
            with RangeFixture(b"BBBB") as fixture:
                result = download(fixture.url(), output, chunk_size=2, workers=1)

            self.assertFalse(result["existing_output"])
            self.assertEqual(output.read_bytes(), b"BBBB")

    def test_wrong_content_range_is_rejected(self):
        data = b"wrong-range" * 500
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, wrong_range=True
        ) as fixture:
            output = Path(directory) / "bad.bin"
            with self.assertRaisesRegex(DownloadError, "wrong Content-Range"):
                download(fixture.url(), output, chunk_size=1024, workers=1, retries=3)
            self.assertFalse(output.exists())
            self.assertEqual(fixture.ranges.count((0, 1023)), 1)

    def test_transient_range_failure_uses_bounded_retry(self):
        data = b"retry-me" * 1000
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, fail_once_start=0
        ) as fixture:
            output = Path(directory) / "retry.bin"
            result = download(
                fixture.url(),
                output,
                chunk_size=1024,
                workers=1,
                retries=1,
                backoff=0,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(fixture.ranges.count((0, 1023)), 2)
            self.assertEqual(output.read_bytes(), data)

    def test_wrong_chunk_length_is_rejected(self):
        data = b"wrong-length" * 500
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, short_range=True
        ) as fixture:
            output = Path(directory) / "short.bin"
            with self.assertRaisesRegex(DownloadError, "Content-Length"):
                download(fixture.url(), output, chunk_size=1024, workers=1, retries=0)
            self.assertFalse(output.exists())

    def test_head_fallback_proves_range_support(self):
        data = b"head-fallback" * 1000
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, head_supported=False
        ) as fixture:
            output = Path(directory) / "fallback.bin"
            result = download(
                fixture.url(), output, chunk_size=4096, workers=2, retries=0
            )
            self.assertEqual(result["probe"], "GET bytes=0-0")
            self.assertIn((0, 0), fixture.ranges)
            self.assertEqual(output.read_bytes(), data)

    def test_server_ignoring_range_is_rejected(self):
        data = b"no-range" * 1000
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, head_supported=False, ignore_range=True
        ) as fixture:
            with self.assertRaisesRegex(DownloadError, "HTTP 206"):
                download(fixture.url(), Path(directory) / "ignored.bin", retries=0)

    def test_optional_sha256_is_verified_without_checksum_sidecar(self):
        data = b"hash-me" * 5000
        expected = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory, RangeFixture(data) as fixture:
            output = Path(directory) / "hashed.bin"
            result = download(
                fixture.url(),
                output,
                chunk_size=4096,
                workers=2,
                retries=0,
                expected_sha256=expected,
            )
            self.assertTrue(result["sha256_verified"])
            self.assertEqual(result["sha256"], expected)
            self.assertFalse(Path(str(output) + ".sha256").exists())

    def test_wrong_optional_sha256_does_not_publish_output(self):
        data = b"hash-mismatch" * 1000
        with tempfile.TemporaryDirectory() as directory, RangeFixture(data) as fixture:
            output = Path(directory) / "mismatch.bin"
            with self.assertRaisesRegex(DownloadError, "SHA-256"):
                download(
                    fixture.url(),
                    output,
                    chunk_size=4096,
                    workers=2,
                    retries=0,
                    expected_sha256="0" * 64,
                )
            self.assertFalse(output.exists())

    def test_cli_json_strips_query_credentials(self):
        data = b"secret-url" * 1000
        secret = "TOKEN_SHOULD_NOT_APPEAR"
        with tempfile.TemporaryDirectory() as directory, RangeFixture(data) as fixture:
            output = Path(directory) / "secret.bin"
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main(
                    [
                        fixture.url(f"token={secret}&signature=private"),
                        str(output),
                        "--chunk-size-mib",
                        "0.004",
                        "--workers",
                        "2",
                        "--retries",
                        "0",
                    ]
                )
            rendered = stdout.getvalue()
            payload = json.loads(rendered)
            self.assertEqual(exit_code, 0)
            self.assertTrue(payload["ok"])
            self.assertNotIn(secret, rendered)
            self.assertNotIn("signature", payload["source"])
            self.assertNotIn("?", payload["source"])

    def test_cli_error_json_does_not_echo_signed_query(self):
        data = b"error-secret" * 100
        secret = "ERROR_QUERY_SECRET"
        with tempfile.TemporaryDirectory() as directory, RangeFixture(
            data, head_supported=False, ignore_range=True
        ) as fixture:
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                exit_code = main(
                    [
                        fixture.url(f"token={secret}"),
                        str(Path(directory) / "failure.bin"),
                        "--retries",
                        "0",
                    ]
                )
            rendered = stderr.getvalue()
            payload = json.loads(rendered)
            self.assertEqual(exit_code, 1)
            self.assertFalse(payload["ok"])
            self.assertNotIn(secret, rendered)
            self.assertNotIn("token=", rendered)


if __name__ == "__main__":
    unittest.main()
