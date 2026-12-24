"""Exercise per-connection h2 retention on the bridge's real gRPC paths."""

import asyncio
import inspect
import logging
import socket
import tempfile
import unittest
from unittest.mock import patch

from grpclib.const import Cardinality, Handler
from grpclib.protocol import H2Protocol
from grpclib.server import Server
from h2.connection import H2Connection
from h2.stream import StreamClosedBy
from hyperframe.frame import DataFrame, HeadersFrame, RstStreamFrame
from python_socks.async_.asyncio import Proxy

import PasarGuardNodeBridge as Bridge
from PasarGuardNodeBridge.common import service_grpc
from PasarGuardNodeBridge.common import service_pb2 as service
from PasarGuardNodeBridge.grpclib import Node as GrpcNode
from PasarGuardNodeBridge.grpclib import ProxiedChannel
from tests.test_tls import KEY, certificate

HOST = "127.0.0.1"
PROXY = "socks5://127.0.0.1:1"
FLOOR = 128
LOG = logging.getLogger(__name__)


async def _connect_locally(self, dest_host, dest_port):
    """Substitute only the proxy dial, keeping the socket, TLS and RPCs real."""
    sock = socket.socket()
    sock.setblocking(False)
    try:
        await asyncio.get_running_loop().sock_connect(sock, (dest_host, dest_port))
    except BaseException:
        sock.close()
        raise
    return sock


class _Receiver:
    def __init__(self):
        self.release = asyncio.Event()

    async def sync_users(self, stream):
        await stream.recv_message()
        await stream.send_message(service.Empty())

    async def get_base_info(self, stream):
        await stream.recv_message()
        await self.release.wait()
        await stream.send_message(service.BaseInfoResponse())

    def __mapping__(self):
        return {
            "/service.NodeService/SyncUsers": Handler(
                self.sync_users, Cardinality.UNARY_UNARY, service.Users, service.Empty
            ),
            "/service.NodeService/GetBaseInfo": Handler(
                self.get_base_info, Cardinality.UNARY_UNARY, service.Empty, service.BaseInfoResponse
            ),
        }


def _h2(channel):
    return channel._protocol.connection._connection


class ClosedStreamsCapTests(unittest.IsolatedAsyncioTestCase):
    async def _serve(self, *, tls=True):
        context = pem = None
        if tls:
            context, pem, _ = certificate(self.enterContext(tempfile.TemporaryDirectory()))
        self.receiver = _Receiver()
        server = Server([self.receiver])
        await server.start(HOST, 0, ssl=context)
        await self.enterAsyncContext(server)
        self.enterContext(patch.object(Proxy, "connect", _connect_locally))
        return server._server.sockets[0].getsockname()[1], pem

    def _node(self, port, pem, **kwargs):
        node = GrpcNode(HOST, port, 1, KEY, server_ca=pem, logger=LOG, **kwargs)
        self.addCleanup(node.channel.close)
        return node

    async def test_default_applies_to_the_protocol_returned_by_grpclib(self):
        class CustomProtocol(H2Protocol):
            pass

        node = self._node(*await self._serve())
        with patch("grpclib.client.H2Protocol", CustomProtocol):
            await node._client.SyncUsers(service.Users())
        self.assertIsInstance(node.channel._protocol, CustomProtocol)
        self.assertEqual(_h2(node.channel)._closed_streams._size_limit, 4096)

    async def test_unknown_history_layout_warns_and_keeps_connection_usable(self):
        node = self._node(*await self._serve())
        with (
            patch("h2.connection.SizeLimitDict", side_effect=lambda **kwargs: {}),
            self.assertLogs("PasarGuardNodeBridge.grpclib", "WARNING"),
        ):
            await node._client.SyncUsers(service.Users())
        original = _h2(node.channel)
        await node._client.SyncUsers(service.Users())
        self.assertIs(_h2(node.channel), original)

    async def test_limit_is_keyword_only_and_rejects_non_integers(self):
        param = inspect.signature(GrpcNode).parameters["max_closed_streams"]
        self.assertIs(param.kind, inspect.Parameter.KEYWORD_ONLY)
        for value in (True, False, 128.5, "256"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(TypeError, "max_closed_streams"):
                    self._node(1, None, max_closed_streams=value)
                with self.assertRaisesRegex(TypeError, "max_closed_streams"):
                    ProxiedChannel(HOST, 1, proxy_url=PROXY, max_closed_streams=value)

    async def test_low_limit_warns_once_without_explicit_logger(self):
        port, pem = await self._serve()
        with self.assertLogs("cap-floor", "WARNING") as captured:
            node = GrpcNode(HOST, port, 1, KEY, name="cap-floor", server_ca=pem, max_closed_streams=1)
            self.addCleanup(node.channel.close)
        self.assertEqual(len(captured.records), 1)
        await node._client.SyncUsers(service.Users())
        self.assertEqual(_h2(node.channel)._closed_streams._size_limit, FLOOR)

    async def test_runtime_override_is_grpc_only(self):
        port, pem = await self._serve()
        for transport in ("rest", "grpc"):
            config = Bridge.NodeConfig(transport, HOST, port, 1, KEY, server_ca=pem)
            node = Bridge.create_node_from_config(config, max_closed_streams=256, logger=LOG)
            if transport == "rest":
                self.assertIsInstance(node, Bridge.RestNode)
            else:
                self.addCleanup(node.channel.close)
                await node._client.SyncUsers(service.Users())
                self.assertEqual(_h2(node.channel)._closed_streams._size_limit, 256)

    async def test_direct_and_proxied_tls_bound_history_per_connection(self):
        port, pem = await self._serve()
        default_limit = H2Connection.MAX_CLOSED_STREAMS
        original = self._node(port, pem, proxy=PROXY, max_closed_streams=None)
        await original._client.SyncUsers(service.Users())
        for proxy in (None, PROXY):
            with self.subTest(proxy=proxy):
                node = self._node(port, pem, proxy=proxy, max_closed_streams=FLOOR)
                for _ in range(FLOOR + 4):
                    await node._client.SyncUsers(service.Users())
                history = _h2(node.channel)._closed_streams
                self.assertEqual(history._size_limit, FLOOR)
                self.assertEqual(len(history), FLOOR)
                self.assertNotIn(1, history)
        self.assertEqual(_h2(original.channel)._closed_streams._size_limit, default_limit)
        self.assertEqual(H2Connection.MAX_CLOSED_STREAMS, default_limit)

    async def test_reconnect_reapplies_limit_to_new_connection(self):
        port, _ = await self._serve(tls=False)
        with self.assertLogs("PasarGuardNodeBridge.grpclib", "WARNING"):
            channel = ProxiedChannel(HOST, port, ssl=False, proxy_url=PROXY, max_closed_streams=1)
        self.addCleanup(channel.close)
        client = service_grpc.NodeServiceStub(channel)
        await client.SyncUsers(service.Users())
        first = _h2(channel)
        self.assertEqual(first._closed_streams._size_limit, FLOOR)

        channel._protocol.connection._transport.close()
        async with asyncio.timeout(5):
            while channel._connected:
                await asyncio.sleep(0.01)
        await client.SyncUsers(service.Users())
        self.assertIsNot(_h2(channel), first)
        self.assertEqual(_h2(channel)._closed_streams._size_limit, FLOOR)

    async def test_timeout_and_late_data_and_reset_after_eviction_keep_same_connection(self):
        node = self._node(*await self._serve(), max_closed_streams=FLOOR)
        h2 = (await node.channel.__connect__()).connection._connection
        with self.assertRaises(Bridge.NodeAPIError) as raised:
            await node._handle_grpc_request(node._client.GetBaseInfo, service.Empty(), timeout=0.2)
        self.assertEqual(raised.exception.detail, "Request timed out")
        await node._client.SyncUsers(service.Users())
        self.assertEqual(h2._closed_streams[1], StreamClosedBy.SEND_RST_STREAM)

        for _ in range(FLOOR + 1):
            await node._client.SyncUsers(service.Users())
        self.assertNotIn(1, h2._closed_streams)
        self.assertEqual(len(h2._closed_streams), FLOOR)
        node.channel._protocol.data_received(RstStreamFrame(1, error_code=8).serialize())
        node.channel._protocol.data_received(DataFrame(1, data=b"late").serialize())

        self.receiver.release.set()
        info = await node._handle_grpc_request(node._client.GetBaseInfo, service.Empty(), timeout=5)
        self.assertIsInstance(info, service.BaseInfoResponse)
        self.assertIs(_h2(node.channel), h2)

    async def test_late_headers_on_a_reset_stream_before_and_after_eviction(self):
        node = self._node(*await self._serve(), max_closed_streams=FLOOR)
        async with node._client.GetBaseInfo.open() as stream:
            await stream.send_message(service.Empty(), end=True)
            await stream.cancel()
        h2 = _h2(node.channel)
        # HPACK static table index 8 encodes :status 200 without changing the dynamic table.
        headers = HeadersFrame(1, data=b"\x88", flags=["END_HEADERS", "END_STREAM"]).serialize()
        for _ in range(FLOOR - 1):
            await node._client.SyncUsers(service.Users())
        # Counting open streams moves the most recently closed RPC into h2's history.
        self.assertEqual(h2.open_outbound_streams, 0)
        self.assertEqual(len(h2._closed_streams), FLOOR)
        self.assertIn(1, h2._closed_streams)
        node.channel._protocol.data_received(headers)
        await node._client.SyncUsers(service.Users())
        self.assertIs(_h2(node.channel), h2)
        self.assertEqual(h2.open_outbound_streams, 0)
        self.assertNotIn(1, h2._closed_streams)
        # After eviction, grpclib closes the connection on h2's protocol error.
        node.channel._protocol.data_received(headers)
        self.assertFalse(node.channel._connected)
        await node._client.SyncUsers(service.Users())
        self.assertIsNot(_h2(node.channel), h2)
