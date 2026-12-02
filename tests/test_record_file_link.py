"""Exercise the public record-file downloader with synthetic DNS and transport."""

import http.client
import socket
import ssl
import time
import unittest
from io import BytesIO
from threading import Event
from unittest.mock import Mock, patch

from yunzai import record_file_link as links


def dns(*addresses):
    return [
        (
            socket.AF_INET6 if ":" in ip else socket.AF_INET,
            socket.SOCK_STREAM,
            0,
            "",
            (ip, 0),
        )
        for ip in addresses
    ]


class Response(BytesIO):
    def __init__(self, raw=b"", *, status=200, headers=None):
        super().__init__(raw)
        self.status = status
        self.headers = headers or {}

    def getheader(self, key, default=None):
        return self.headers.get(key, default)


class FileLinkTests(unittest.TestCase):
    def test_upstream_extraction_and_safe_filename_priority(self):
        self.assertEqual(
            links.extract_file_link("链接 HTTPS://example.test/u?key=1）」！ 其他"),
            "HTTPS://example.test/u?key=1）",
        )
        self.assertEqual(links.extract_file_link("没有文件"), "")
        self.assertEqual(
            links.import_filename(
                "https://example.test/a.json?fileName=prefer.json&name=last.json",
                "12345",
                filename="C:\\fake\\抽卡\x1b.json",
            ),
            "抽卡.json",
        )
        self.assertEqual(
            links.import_filename(
                "https://example.test/blob?filename=..%2Fabc", "12345"
            ),
            "abc.json",
        )
        self.assertEqual(
            links.import_filename("https://example.test/", "12345"), "12345.json"
        )
        self.assertEqual(links.import_filename("", "bad\n"), "records.json")
        long = links.import_filename("", "12345", filename="a" * 240 + ".json")
        self.assertEqual((len(long), long[-5:]), (120, ".json"))

    def test_reads_only_pinned_public_socket_and_keeps_tls_server_name(self):
        first = "https://example.test:8443/导出.json?token=abc%2Fdef"
        transport = Mock()
        transport.getpeername.return_value = ("1.1.1.1", 8443)
        response = Response(b'{"list":[]}', headers={"Content-Length": "11"})
        context = Mock(wrap_socket=Mock(return_value=transport))
        with (
            patch.object(socket, "getaddrinfo", return_value=dns("1.1.1.1")) as resolve,
            patch.object(socket, "socket", return_value=transport),
            patch.object(ssl, "_create_default_https_context", return_value=context),
            patch.object(
                http.client.HTTPSConnection, "getresponse", return_value=response
            ),
        ):
            self.assertEqual(links.read_file_link(first), b'{"list":[]}')
        resolve.assert_called_once_with("example.test", 8443, type=socket.SOCK_STREAM)
        transport.connect.assert_called_once_with(("1.1.1.1", 8443))
        context.wrap_socket.assert_called_once_with(
            transport, server_hostname="example.test"
        )
        sent = transport.sendall.call_args.args[0]
        self.assertIn(b"Host: example.test:8443", sent)
        self.assertIn(b"GET /%E5%AF%BC%E5%87%BA.json?token=abc%2Fdef HTTP/1.1", sent)
        self.assertNotIn(b"Cookie", sent)

    def test_rejects_credentials_private_literal_and_mixed_dns_before_connection(self):
        for url, answers in (
            ("http://user:secret@example.test/a", dns("1.1.1.1")),
            ("http://127.0.0.1/file", ()),
            ("http://[::ffff:127.0.0.1]/file", ()),
            ("http://[64:ff9b::7f00:1]/file", ()),
            ("http://local.example.test/file", dns("1.1.1.1", "10.0.0.1")),
            ("http://local.example.test/file", dns("224.0.0.1")),
        ):
            with (
                self.subTest(url=url),
                patch.object(socket, "getaddrinfo", return_value=answers),
                patch.object(socket, "socket") as connection,
            ):
                with self.assertRaisesRegex(ValueError, "^下载json文件错误$"):
                    links.read_file_link(url)
            connection.assert_not_called()

    def test_redirect_rechecks_dns_and_does_not_contact_private_peer(self):
        raw = "http://example.test/file?token=private-value"
        redirect = Response(
            status=302, headers={"Location": "/second?signature=private-value"}
        )
        transport = Mock()
        transport.getpeername.return_value = ("1.1.1.1", 80)
        with (
            patch.object(
                socket, "getaddrinfo", side_effect=[dns("1.1.1.1"), dns("127.0.0.1")]
            ) as resolve,
            patch.object(socket, "socket", return_value=transport),
            patch.object(
                http.client.HTTPConnection, "getresponse", return_value=redirect
            ),
        ):
            with self.assertRaises(ValueError) as failure:
                links.read_file_link(raw)
        self.assertEqual(resolve.call_count, 2)
        transport.connect.assert_called_once_with(("1.1.1.1", 80))
        self.assertNotIn("private-value", str(failure.exception))

    def test_http_redirect_can_upgrade_to_verified_https(self):
        plain, secure = Mock(), Mock()
        plain.getpeername.return_value = ("1.1.1.1", 80)
        secure.getpeername.return_value = ("8.8.8.8", 443)
        context = Mock(wrap_socket=Mock(return_value=secure))
        redirect = Response(
            status=302, headers={"Location": "https://target.example.test/download"}
        )
        with (
            patch.object(socket, "socket", side_effect=[plain, secure]),
            patch.object(
                socket, "getaddrinfo", side_effect=[dns("1.1.1.1"), dns("8.8.8.8")]
            ),
            patch.object(ssl, "_create_default_https_context", return_value=context),
            patch.object(
                http.client.HTTPConnection,
                "getresponse",
                side_effect=[redirect, Response(b"{}")],
            ),
        ):
            self.assertEqual(links.read_file_link("http://example.test/source"), b"{}")
        plain.connect.assert_called_once_with(("1.1.1.1", 80))
        secure.connect.assert_called_once_with(("8.8.8.8", 443))
        context.wrap_socket.assert_called_once_with(
            secure, server_hostname="target.example.test"
        )

    def test_redirect_count_and_streamed_file_limit(self):
        transport = Mock()
        transport.getpeername.return_value = ("1.1.1.1", 80)
        cases = (
            lambda: Response(status=302, headers={"Location": "/next"}),
            lambda: Response(b"1234567"),
            lambda: Response(b"{}", headers={"Content-Length": "9999999999"}),
        )
        for create in cases:
            with (
                patch.object(socket, "socket", return_value=transport),
                patch.object(
                    http.client.HTTPConnection, "getresponse", side_effect=create
                ) as fetch,
                patch.object(links, "LIMIT", 6),
            ):
                with self.assertRaisesRegex(ValueError, "下载json文件错误"):
                    links.read_file_link("http://1.1.1.1/first")
            self.assertLessEqual(fetch.call_count, links.MAX_REDIRECTS + 1)

    def test_dns_deadline_does_not_wait_for_stalled_resolution(self):
        release = Event()

        def slow(*args, **kwargs):
            release.wait(2)
            return dns("1.1.1.1")

        started = time.monotonic()
        try:
            with (
                patch.object(socket, "getaddrinfo", side_effect=slow),
                patch.object(links, "TOTAL_WAIT", 0.1),
            ):
                with self.assertRaisesRegex(ValueError, "下载json文件错误"):
                    links.read_file_link("http://slow.example.test/file")
            self.assertLess(time.monotonic() - started, 1)
        finally:
            release.set()
