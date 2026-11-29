"""Safe, streaming and atomic file downloads."""

import contextlib
import http.client
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

from curl_cffi import CurlOpt
from curl_cffi.requests.exceptions import RequestException
from webaiprovider.transport.downloader import DownloadSource

from downloads import Downloads
from settings import Settings
from tests.async_support import run_sync
from tests.tui_support import terminal


class _CaseInsensitiveHeaders(dict):
    def __init__(self, values=None):
        items = values.items() if isinstance(values, dict) else (values or ())
        super().__init__({str(k).lower(): v for k, v in items})

    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


def _fake_response(status_code=200, *, headers=None, content=b"", text=None, stream=None):
    payload = text.encode("utf-8") if text is not None else content
    return SimpleNamespace(
        status_code=status_code,
        headers=_CaseInsensitiveHeaders(headers),
        iter_bytes=lambda _chunk_size=65536: (
            iter(stream) if stream is not None else iter((payload,))
        ),
    )


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.settings = Settings(self.root / "config.json")
        self.accounts = Mock()
        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = lambda key, url, *args: DownloadSource(url)

    def service(self, respond):
        class _Client:
            def __init__(self, **_kw):
                self.cookies = {}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            @contextlib.contextmanager
            def stream(self, method, url, headers=None, **_kw):
                normalized = _CaseInsensitiveHeaders(headers)
                yield respond(SimpleNamespace(method=method, url=url, headers=normalized))

        return Downloads(
            self.settings,
            self.root,
            self.accounts,
            _Client,
            resolver=lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))],
        )

    def test_explicit_file_card_downloads_a_resource_without_content_type(self):
        service = self.service(lambda _: _fake_response(200, content=b"artifact"))
        result = run_sync(
            service.fetch("account", "https://example.com/result", force_download=True)
        )
        self.assertEqual(result["kind"], "file")
        self.assertEqual(Path(result["path"]).read_bytes(), b"artifact")

    def test_generated_export_uses_download_folder_history_and_atomic_size_limit(self):
        self.settings.update(
            "application", {"download_directory": "exports", "download_max_bytes": 64}
        )
        self.accounts.archive.return_value = None
        service = Downloads(self.settings, self.root, self.accounts)

        saved = service.save_export(
            "chatgpt/default",
            "@chatgpt/default/chat",
            "Chat",
            "Chat.json",
            ['{"messages":[', "{}", "]}"],
        )

        export = Path(saved["path"])
        self.assertEqual(export.parent.resolve(), (self.root / "exports").resolve())
        self.assertEqual(export.read_text(), '{"messages":[{}]}')
        self.assertEqual(service.snapshot()[0]["state"], "completed")
        self.assertEqual(service.snapshot()[0]["path"], str(export))

        self.settings.update("application", {"download_max_bytes": 3})
        with self.assertRaisesRegex(ValueError, "boyutu"):
            service.save_export(
                "chatgpt/default",
                "@chatgpt/default/chat",
                "Chat",
                "Too large.txt",
                ["four"],
            )
        self.assertEqual(sorted(path.name for path in export.parent.iterdir()), ["Chat.json"])
        self.assertEqual({row["state"] for row in service.snapshot()}, {"completed", "failed"})

    def test_private_targets_and_https_downgrade_are_rejected(self):
        for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1"):
            service = self.service(lambda _: self.fail("private target must not be requested"))
            service.resolver = lambda host, port, **kw: [(2, 1, 6, "", (address, port))]
            with self.assertRaises(ValueError):
                run_sync(service.fetch("account", "https://example.com/file"))
        service = self.service(
            lambda _: _fake_response(302, headers={"location": "http://example.com/file"})
        )
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            run_sync(service.fetch("account", "https://example.com/file"))

    def test_download_limit_cleans_reserved_and_partial_files(self):
        self.settings.update("application", {"download_max_bytes": 3})

        class Body:
            def __iter__(self):
                yield b"12"
                yield b"34"

        for headers in ({"content-length": "4"}, {}):
            service = self.service(
                lambda _: _fake_response(
                    200,
                    headers=dict(headers, **{"content-type": "application/pdf"}),
                    stream=Body(),
                )
            )
            with self.assertRaisesRegex(ValueError, "boyutu"):
                run_sync(service.fetch("account", "https://example.com/file"))
            self.assertEqual(list((self.root / "downloads").iterdir()), [])

    def test_validated_ip_is_pinned_while_host_and_tls_name_are_preserved(self):
        fake_session = Mock()
        fake_session.curl_options = {}
        fake_session.cookies = {}
        fake_session.stream.return_value.__enter__ = lambda _s: SimpleNamespace(
            status_code=200,
            headers={"content-type": "application/pdf"},
            iter_content=lambda chunk_size=65536: iter((b"ok",)),
        )
        fake_session.stream.return_value.__exit__ = lambda _s, *args: None
        service = Downloads(self.settings, self.root, self.accounts)
        with (
            patch("curl_cffi.requests.Session", return_value=fake_session),
            patch(
                "webaiprovider.transport.downloader.resolve_network_addresses",
                return_value=("93.184.216.34",),
            ),
        ):
            result = run_sync(service.fetch("account", "https://example.com/file"))
        self.assertEqual(Path(result["path"]).read_bytes(), b"ok")
        self.assertEqual(
            fake_session.curl_options[CurlOpt.RESOLVE], ["example.com:443:93.184.216.34"]
        )
        self.assertEqual(
            fake_session.stream.call_args.args[:2], ("GET", "https://example.com/file")
        )

    def test_streaming_atomic_filename_collision_and_custom_directory(self):
        data = b"abc" * 100000
        service = self.service(
            lambda _: _fake_response(
                200,
                headers={
                    "content-type": "application/octet-stream",
                    "content-disposition": 'attachment; filename="hello.py"',
                },
                content=data,
            )
        )
        events = []
        first = run_sync(
            service.fetch(
                "account", "https://example.com/file", progress=lambda *a: events.append(a)
            )
        )
        self.assertEqual(
            Path(first["path"]).resolve(), (self.root / "downloads/hello.py").resolve()
        )
        self.assertEqual(Path(first["path"]).read_bytes(), data)
        second = run_sync(service.fetch("account", "https://example.com/file"))
        self.assertNotEqual(second["path"], first["path"])
        self.assertTrue(events)
        self.assertEqual(list((self.root / "downloads").glob("*.part")), [])
        self.settings.update("application", {"download_directory": "my-files"})
        third = run_sync(service.fetch("account", "https://example.com/file"))
        self.assertTrue(os.path.samefile(Path(third["path"]).parent, self.root / "my-files"))

    def test_named_binary_rejects_html_but_html_attachment_is_downloadable(self):
        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = lambda key, url, *_: DownloadSource(
            url, filename="report.pdf"
        )
        page = self.service(
            lambda _: _fake_response(
                200, headers={"content-type": "text/html"}, content=b"<html>sign in</html>"
            )
        )
        with self.assertRaisesRegex(ValueError, "HTML"):
            run_sync(page.fetch("account", "https://example.com/report"))
        self.assertEqual(list((self.root / "downloads").glob("*")), [])

        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = lambda key, url, *_: DownloadSource(
            url, filename="report.html"
        )
        attachment = self.service(
            lambda _: _fake_response(
                200,
                headers={
                    "content-type": "text/html",
                    "content-disposition": 'attachment; filename="report.html"',
                },
                content=b"<html>report</html>",
            )
        )
        result = run_sync(attachment.fetch("account", "https://example.com/report"))
        self.assertEqual(Path(result["path"]).name, "report.html")
        self.assertEqual(Path(result["path"]).read_bytes(), b"<html>report</html>")

    def test_pinned_https_connection_validates_the_original_hostname(self):
        import shutil
        import ssl
        import subprocess
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        if not shutil.which("openssl"):
            self.skipTest("openssl certificate fixture")
        certificate, key = self.root / "cert.pem", self.root / "key.pem"
        config = self.root / "openssl.cnf"
        config.write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=extensions\nprompt=no\n"
            "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=DNS:localhost\n"
            "basicConstraints=critical,CA:TRUE\n"
            "keyUsage=critical,keyCertSign,digitalSignature,keyEncipherment\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
            "extendedKeyUsage=serverAuth\n"
        )
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(certificate),
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-config",
                str(config),
            ],
            check=True,
            capture_output=True,
        )

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"verified TLS"
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            from curl_cffi.requests import Session as CurlSession

            self.settings.update("application", {"download_allow_private": True})
            service = Downloads(self.settings, self.root, self.accounts)
            with (
                patch(
                    "curl_cffi.requests.Session",
                    side_effect=lambda **opts: CurlSession(**dict(opts, verify=str(certificate))),
                ),
                patch(
                    "webaiprovider.transport.downloader.resolve_network_addresses",
                    return_value=("127.0.0.1",),
                ),
            ):
                result = run_sync(
                    service.fetch("account", f"https://localhost:{server.server_port}/file")
                )
            self.assertEqual(Path(result["path"]).read_bytes(), b"verified TLS")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_real_http_stream_downloads_without_buffering_the_entire_response(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        payload = b"streamed-file" * 40000

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", 'attachment; filename="stream.bin"')
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                for start in range(0, len(payload), 16384):
                    self.wfile.write(payload[start : start + 16384])

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.settings.update("application", {"download_allow_private": True})
            service = Downloads(self.settings, self.root, self.accounts)

            def native_session(**_kwargs):
                @contextlib.contextmanager
                def stream_from_http(_method, url, headers=None, **_opts):
                    parsed = urlsplit(url)
                    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
                    try:
                        conn.request("GET", parsed.path or "/", headers=headers or {})
                        resp = conn.getresponse()

                        def iter_content(chunk_size=65536):
                            while True:
                                chunk = resp.read(chunk_size)
                                if not chunk:
                                    break
                                yield chunk

                        yield SimpleNamespace(
                            status_code=resp.status,
                            headers=_CaseInsensitiveHeaders(resp.getheaders()),
                            iter_content=iter_content,
                        )
                    finally:
                        conn.close()

                return SimpleNamespace(
                    cookies={}, curl_options={}, stream=stream_from_http, close=lambda: None
                )

            with patch("curl_cffi.requests.Session", side_effect=native_session):
                native = run_sync(
                    service.fetch("account", f"https://127.0.0.1:{server.server_port}/file")
                )
            self.assertEqual(Path(native["path"]).read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_download_directory_defaults_changes_and_rejects_invalid_paths(self):
        from bootstrap import create_application

        api = create_application(self.root)
        try:
            service = api.get("downloads")
            self.assertEqual(service.directory().resolve(), (self.root / "downloads").resolve())
            with patch.dict(os.environ, {"SIOPECHAT_DOWNLOADS_DIR": "env-downloads"}):
                self.assertEqual(service.directory(), (self.root / "env-downloads").resolve())
            for invalid in ("", "   ", "bad\0path"):
                with self.assertRaises(ValueError):
                    api.settings.update("application", {"download_directory": invalid})
            api.settings.update("application", {"download_directory": str(self.root / "other")})
            self.assertEqual(service.directory().resolve(), (self.root / "other").resolve())
        finally:
            run_sync(api.runtime.aclose)

    def test_media_still_generating_is_not_saved_as_a_completed_file(self):
        service = self.service(lambda _: _fake_response(206, content=b"not ready"))
        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = lambda key, url, *args: DownloadSource(
            url, force_download=True
        )
        with self.assertRaisesRegex(ValueError, "hazır değil"):
            run_sync(service.fetch("account", "https://example.com/media"))
        self.assertFalse((self.root / "downloads").exists())

    def test_web_pages_and_failed_requests_do_not_create_files(self):
        service = self.service(
            lambda _: _fake_response(
                200, headers={"content-type": "text/html"}, text="<html>Page</html>"
            )
        )
        self.assertEqual(run_sync(service.fetch("account", "https://example.com"))["kind"], "page")
        self.assertFalse((self.root / "downloads").exists())
        service = self.service(lambda _: _fake_response(404))
        with self.assertRaisesRegex(ValueError, "HTTP 404"):
            run_sync(service.fetch("account", "https://example.com/missing"))
        self.assertFalse((self.root / "downloads").exists())

    def test_browser_challenge_is_not_misreported_as_a_file_failure(self):
        service = self.service(
            lambda _: _fake_response(403, headers={"content-type": "text/html"}, text="challenge")
        )
        self.assertEqual(
            run_sync(service.fetch("account", "https://example.com/page")),
            {"kind": "page", "url": "https://example.com/page"},
        )
        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = None
        self.accounts.resolve_download.return_value = DownloadSource(
            "https://example.com/private-file", force_download=True
        )
        with self.assertRaisesRegex(ValueError, "HTTP 403"):
            run_sync(service.fetch("account", "https://example.com/private-file"))

    def test_redirect_does_not_forward_credentials_to_another_host(self):
        seen = []

        def respond(request):
            seen.append(request)
            if len(seen) == 1:
                return _fake_response(302, headers={"location": "https://cdn.example.com/file"})
            return _fake_response(200, headers={"content-type": "application/pdf"}, content=b"file")

        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = None
        self.accounts.resolve_download.return_value = DownloadSource(
            "https://example.com/file", headers={"Authorization": "secret"}
        )
        run_sync(self.service(respond).fetch("account", "https://example.com/file"))
        self.assertEqual(seen[0].headers["authorization"], "secret")
        self.assertNotIn("authorization", seen[1].headers)

    def test_google_media_redirect_preserves_cookie_scope(self):
        seen = []

        def respond(request):
            seen.append(request)
            if len(seen) == 1:
                return _fake_response(
                    302, headers={"location": "https://lh3.googleusercontent.com/rd-gg/img"}
                )
            return _fake_response(200, headers={"content-type": "image/jpeg"}, content=b"jpeg")

        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = None
        self.accounts.resolve_download.return_value = DownloadSource(
            "https://lh3.google.com/rd-gg/img", headers={"Cookie": "SID=abc"}
        )
        result = run_sync(
            self.service(respond).fetch("account", "https://lh3.google.com/rd-gg/img")
        )
        self.assertEqual(result["kind"], "file")
        self.assertEqual(seen[0].headers["cookie"], "SID=abc")
        self.assertEqual(seen[1].headers["cookie"], "SID=abc")

    def test_cancelled_transfer_removes_partial_and_reserved_files(self):
        class Broken:
            def __iter__(self):
                yield b"partial"
                raise RequestException("network interruption")

        service = self.service(
            lambda _: _fake_response(
                200, headers={"content-type": "application/pdf"}, stream=Broken()
            )
        )
        with self.assertRaisesRegex(ValueError, "aktarımı kesildi"):
            run_sync(service.fetch("account", "https://example.com/file"))
        self.assertEqual(list((self.root / "downloads").iterdir()), [])

    def test_duplicates_and_concurrency_are_bounded(self):
        entered, release = threading.Event(), threading.Event()
        service = self.service(
            lambda _: _fake_response(
                200, headers={"content-type": "application/pdf"}, content=b"file"
            )
        )

        def slow(*args):
            entered.set()
            release.wait(2)
            return DownloadSource("https://example.com/file")

        self.accounts.resolve_download = AsyncMock()
        self.accounts.resolve_download.side_effect = slow
        errors = []

        def work():
            try:
                run_sync(service.fetch("account", "https://example.com/file"))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=work)
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            with self.assertRaisesRegex(ValueError, "zaten"):
                run_sync(service.fetch("account", "https://example.com/file"))
        finally:
            release.set()
            thread.join(2)
        self.assertEqual(errors, [])

    def test_link_work_keeps_its_original_account_and_chat_after_tab_switch(self):
        from tests.account_fixture import configured_application

        app = configured_application(self.root)
        try:
            accounts = app.get("accounts")
            accounts.download = Mock(
                return_value={"kind": "file", "path": str(self.root / "saved.py")}
            )
            with terminal(
                account_service=accounts,
                conversation_id="@chatgpt/default/owner",
                initial_messages=[
                    {
                        "role": "assistant",
                        "id": "server-message",
                        "text": "[File](sandbox:/mnt/data/game.py)",
                    }
                ],
            ) as (view, _):
                pending = []
                view._read_in_background = lambda read, success, failure, **kwargs: pending.append(
                    (read, success, failure)
                )
                view.refresh_sidebar = Mock()
                view.refresh_provider_catalog = Mock()
                view.open_message_link("sandbox:/mnt/data/game.py", 0)
                operation = pending[0]
                view.new_tab()
                operation[1](operation[0]())
                args = accounts.download.call_args.args
                self.assertEqual(
                    args[:4],
                    (
                        "chatgpt/default",
                        "sandbox:/mnt/data/game.py",
                        "@chatgpt/default/owner",
                        "server-message",
                    ),
                )
                self.assertIsNone(view.conversation_id)
        finally:
            run_sync(app.runtime.aclose)

    def test_remove_with_delete_file_never_unlinks_outside_download_directory(self):
        service = self.service(lambda _: _fake_response(200, content=b"ok"))
        service.directory().mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside.txt"
        outside.write_text("outside file")
        inside = service.directory() / "inside.txt"
        inside.write_text("inside file")
        service._records["out"] = {"state": "completed", "path": str(outside)}
        service.remove("out", delete_file=True)
        self.assertTrue(outside.exists())
        service._records["in"] = {"state": "completed", "path": str(inside)}
        service.remove("in", delete_file=True)
        self.assertFalse(inside.exists())

    def test_remove_with_delete_file_unlinks_symlink_without_deleting_target(self):
        service = self.service(lambda _: _fake_response(200, content=b"ok"))
        directory = service.directory()
        directory.mkdir(parents=True, exist_ok=True)
        inside_target = directory / "target.txt"
        inside_target.write_text("keep target")
        inside_link = directory / "inside-link.txt"
        outside_target = self.root / "outside-target.txt"
        outside_target.write_text("keep outside target")
        outside_link = directory / "outside-link.txt"
        try:
            inside_link.symlink_to(inside_target)
            outside_link.symlink_to(outside_target)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"symbolic links are unavailable: {error}")

        service._records["inside-link"] = {"state": "completed", "path": str(inside_link)}
        service.remove("inside-link", delete_file=True)
        service._records["outside-link"] = {"state": "completed", "path": str(outside_link)}
        service.remove("outside-link", delete_file=True)

        self.assertTrue(inside_target.exists())
        self.assertTrue(outside_target.exists())
        self.assertFalse(inside_link.exists())
        self.assertFalse(outside_link.exists())
