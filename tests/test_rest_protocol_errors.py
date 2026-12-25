"""A REST node behind something that does not answer with HTTP/1.1 gets a readable error, not aiohttp's parser text."""

import asyncio
import logging
import unittest
from unittest.mock import patch

from aiohttp import http_parser

from PasarGuardNodeBridge import NodeAPIError
from PasarGuardNodeBridge.aiohttp_compat import LazyClientSession, make_timeout
from PasarGuardNodeBridge.common import service_pb2 as service
from PasarGuardNodeBridge.rest import NOT_HTTP1
from PasarGuardNodeBridge.rest import Node as RestNode
from PasarGuardNodeBridge.storage import InMemoryUserSyncStore

# What a server sends first on an HTTP/2-only port: a SETTINGS frame, here followed by GOAWAY
HTTP2_FRAMES = bytes.fromhex("000006040000000000000300000064") + bytes.fromhex("000008070000000000000000000000000001")
# The start of a TLS record (a handshake, as a TLS-only port would send), received over plain HTTP
TLS_RECORD = bytes.fromhex("160303007a020000760303")
# aiohttp's C parser rejects such bytes at once; the pure-Python one waits for a header block and sees a closed connection
C_PARSER = http_parser.HttpResponseParser.__module__ == "aiohttp._http_parser"


class RestProtocolErrorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.answer = b""
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        with patch("ssl.SSLContext.load_verify_locations"):
            self.node = RestNode(
                address="127.0.0.1",
                port=port,
                api_port=1,
                server_ca="test",
                api_key="00000000-0000-0000-0000-000000000000",
                node_id="protocol",
                user_sync_store=InMemoryUserSyncStore(),
                logger=logging.getLogger("rest-protocol-test"),
            )
        await self.node._client.close()
        self.node._client = LazyClientSession(
            ssl_context=None,
            headers={"Content-Type": "application/x-protobuf"},
            base_url=f"http://127.0.0.1:{port}/",
            timeout=make_timeout(None),
        )

    async def asyncTearDown(self):
        await self.node._client.close()
        await self.node._json_client.close()
        self.server.close()
        await self.server.wait_closed()

    async def handle(self, reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        if self.answer:
            writer.write(self.answer)
            await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def request_error(self) -> NodeAPIError:
        with self.assertRaises(NodeAPIError) as caught:
            await self.node.info(timeout=5)
        return caught.exception

    async def test_an_answer_that_is_not_http1_is_reported_as_such(self):
        answers = [
            b"HTTP/2 200\r\ncontent-length: 0\r\n\r\n",
            b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n",
            b"SSH-2.0-OpenSSH\r\n\r\n",
        ]
        if C_PARSER:
            answers += [HTTP2_FRAMES, TLS_RECORD]
        for answer in answers:
            with self.subTest(answer=answer):
                self.answer = answer
                error = await self.request_error()
                self.assertEqual((error.code, error.detail), (-2, NOT_HTTP1))

    async def test_empty_close_is_still_reported_as_closed_connection(self):
        error = await self.request_error()
        self.assertEqual(error.code, 500)
        self.assertIn("Server closed connection", error.detail)

    async def test_http_error_status_is_unchanged(self):
        self.answer = b"HTTP/1.1 400 Bad Request\r\ncontent-length: 8\r\nconnection: close\r\n\r\nbad body"
        error = await self.request_error()
        self.assertEqual(error.code, 400)
        self.assertEqual(error.detail, "HTTP error: bad body")

    async def test_malformed_http1_status_keeps_parser_error(self):
        self.answer = b"HTTP/1.1 abc OK\r\n\r\n"
        error = await self.request_error()
        self.assertEqual(error.code, 400)
        self.assertIn("abc OK", error.detail)

    async def test_chunked_sync_keeps_malformed_http1_detail(self):
        self.answer = b"HTTP/1.1 abc OK\r\n\r\n"
        users = [service.User(email="user")]
        failed = await self.node.sync_users_chunked(users, chunk_size=1, timeout=5)
        self.assertEqual(list(failed), users)
        self.assertIn("abc OK", failed.detail)

    async def test_chunked_sync_reports_protocol_error(self):
        self.answer = b"HTTP/2 200\r\ncontent-length: 0\r\n\r\n"
        users = [service.User(email=f"user-{index}") for index in range(3)]
        failed = await self.node.sync_users_chunked(users, chunk_size=2, timeout=5)
        self.assertEqual(list(failed), users)
        self.assertFalse(failed.rejected)
        self.assertEqual(failed.detail, NOT_HTTP1)

    async def test_log_stream_open_reports_protocol_error(self):
        self.answer = b"HTTP/2 200\r\ncontent-type: text/plain\r\n\r\n"
        with self.assertRaises(NodeAPIError) as caught:
            async with self.node.stream_logs():
                pass
        self.assertEqual(caught.exception.code, -2)
        self.assertEqual(caught.exception.detail, NOT_HTTP1)


if __name__ == "__main__":
    unittest.main()
