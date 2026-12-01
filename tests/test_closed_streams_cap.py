"""h2 closed-stream history retention tests (#1254).

A long-lived gRPC connection whose streams keep closing retains a bounded
per-connection history of closed streams. h2's default cap (MAX_CLOSED_STREAMS
= 65536) is far above what a panel<->node bridge ever needs to hold, so the
bridge must lower the per-channel retention without touching stream lifecycle
itself.

The test drives a real local plaintext gRPC server through the bridge's own
`ProxiedChannel` with a pass-through proxy dialer, then asserts the h2
connection's `_closed_streams` stays at the configured cap.
"""

import asyncio
import logging
import ssl
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from grpclib.const import Cardinality, Handler
from grpclib.server import Server
from h2.connection import ConnectionState, H2Connection
from h2.exceptions import StreamIDTooLowError

import PasarGuardNodeBridge.grpclib as bridge_grpclib
from PasarGuardNodeBridge.common import service_grpc
from PasarGuardNodeBridge.common import service_pb2 as service
from PasarGuardNodeBridge.controller import NodeAPIError
from PasarGuardNodeBridge.grpclib import Node as GrpcNode
from PasarGuardNodeBridge.grpclib import ProxiedChannel, VerifiedProxiedChannel
from PasarGuardNodeBridge.storage import InMemoryUserSyncStore
from PasarGuardNodeBridge.tls import TLSPolicy, TLSStatus


class _DirectProxy:
    """Pass-through stand-in for python-socks Proxy: dials the destination directly."""

    def __init__(self, *args, **kwargs):
        pass

    @classmethod
    def from_url(cls, url: str, rdns=None, **kwargs):
        return cls()

    async def connect(self, dest_host, dest_port, timeout=None, **kwargs):
        import socket

        sock = socket.create_connection((dest_host, dest_port))
        sock.setblocking(False)
        return sock


class _SyncUsersReceiver:
    async def sync_users(self, stream):
        await stream.recv_message()
        await stream.send_message(service.Empty())

    def __mapping__(self):
        return {
            "/service.NodeService/SyncUsers": Handler(
                self.sync_users, Cardinality.UNARY_UNARY, service.Users, service.Empty
            ),
        }


def tls_server_context():
    """Self-signed h2 server context for 127.0.0.1, plus the PEM the client trusts."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    directory = Path(tempfile.mkdtemp())
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    ctx.set_alpn_protocols(["h2", "http/1.1"])
    return ctx, cert.public_bytes(serialization.Encoding.PEM).decode()


class _StubTransport:
    """Just enough transport for _CappedH2Protocol.connection_made."""

    def __init__(self):
        self.written = b""

    def get_extra_info(self, name, default=None):
        return default

    def write(self, data):
        self.written += bytes(data)

    def close(self):
        pass


def late_frame(encoder, stream_id):
    """A HEADERS frame the client never asked for: the server answers after the client moved on."""
    block = encoder.encode([(":status", "200"), ("grpc-status", "0")])
    return len(block).to_bytes(3, "big") + b"\x01\x05" + stream_id.to_bytes(4, "big") + block


def late_data_frame(stream_id, payload=b"late"):
    """A DATA frame for a stream the peer already closed."""
    return len(payload).to_bytes(3, "big") + b"\x00\x00" + stream_id.to_bytes(4, "big") + payload


def peer_reset_frame(stream_id, error_code=8):
    """A RST_STREAM the peer sends for a stream it no longer knows."""
    return (4).to_bytes(3, "big") + b"\x03\x00" + stream_id.to_bytes(4, "big") + error_code.to_bytes(4, "big")


class ClosedStreamsCapTests(unittest.IsolatedAsyncioTestCase):
    def make_node(self, port, **kwargs):
        with patch("ssl.SSLContext.load_verify_locations"):
            return GrpcNode(
                address="127.0.0.1",
                port=port,
                api_port=1,
                server_ca="test",
                api_key="00000000-0000-0000-0000-000000000000",
                node_id="closed-streams-cap",
                user_sync_store=InMemoryUserSyncStore(),
                sync_poll_interval=0.01,
                logger=logging.getLogger("closed-streams-test"),
                **kwargs,
            )

    async def test_lowered_cap_bounds_closed_stream_history(self):
        """With max_closed_streams set (>= the safe floor), the retained closed-stream history stays at the cap."""

        class Receiver:
            async def sync_users(inner, stream):
                await stream.recv_message()
                await stream.send_message(service.Empty())

            def __mapping__(inner):
                return {
                    "/service.NodeService/SyncUsers": Handler(
                        inner.sync_users, Cardinality.UNARY_UNARY, service.Users, service.Empty
                    ),
                }

        server = Server([Receiver()])
        await server.start("127.0.0.1", 0)
        port = server._server.sockets[0].getsockname()[1]

        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS
        node = self.make_node(port, max_closed_streams=cap)
        node._close_chan()
        with patch.object(bridge_grpclib, "Proxy", _DirectProxy):
            node.channel = ProxiedChannel(
                "127.0.0.1",
                port,
                ssl=False,
                proxy_url="socks5://127.0.0.1:1",
                max_closed_streams=cap,
            )
            node._client = service_grpc.NodeServiceStub(node.channel)
            try:
                for _ in range(cap * 4):
                    await node._client.SyncUsers(
                        service.Users(users=[service.User(email="u0@x")]),
                        metadata=node._metadata,
                    )
                h2_conn = node.channel._protocol.connection._connection
                self.assertLessEqual(len(h2_conn._closed_streams), cap)
            finally:
                node._close_chan()
        server.close()
        await server.wait_closed()

    async def test_default_keeps_h2_behavior(self):
        """Without the kwarg the cap is the bridge default (4096), not h2's 65536."""
        node = self.make_node(1)
        node._close_chan()
        node.channel = ProxiedChannel("127.0.0.1", 1, ssl=False, proxy_url="socks5://127.0.0.1:1")
        self.assertEqual(node.channel._max_closed_streams, bridge_grpclib.DEFAULT_MAX_CLOSED_STREAMS)
        node._close_chan()

    async def test_low_cap_clamped_to_floor(self):
        """A cap below the safe floor is silently clamped (with a warning), not honored.

        Below the floor, ordinary client cancels evict their own history entries
        fast enough that a late HEADERS/DATA for an evicted stream surfaces as a
        connection-level PROTOCOL_ERROR and kills every unrelated RPC on the
        connection. None (uncapped) must stay untouched.
        """
        node = self.make_node(1)
        node._close_chan()
        with self.assertLogs("PasarGuardNodeBridge.grpclib", level="WARNING") as captured:
            node.channel = ProxiedChannel(
                "127.0.0.1",
                1,
                ssl=False,
                proxy_url="socks5://127.0.0.1:1",
                max_closed_streams=1,
            )
        self.assertEqual(node.channel._max_closed_streams, bridge_grpclib.MIN_MAX_CLOSED_STREAMS)
        self.assertIn(str(bridge_grpclib.MIN_MAX_CLOSED_STREAMS), "\n".join(captured.output))
        node._close_chan()

        node.channel = ProxiedChannel(
            "127.0.0.1",
            1,
            ssl=False,
            proxy_url="socks5://127.0.0.1:1",
            max_closed_streams=None,
        )
        self.assertIsNone(node.channel._max_closed_streams)
        node._close_chan()

        node.channel = ProxiedChannel(
            "127.0.0.1",
            1,
            ssl=False,
            proxy_url="socks5://127.0.0.1:1",
            max_closed_streams=bridge_grpclib.MIN_MAX_CLOSED_STREAMS,
        )
        self.assertEqual(node.channel._max_closed_streams, bridge_grpclib.MIN_MAX_CLOSED_STREAMS)
        node._close_chan()

    async def test_low_cap_node_without_logger_clamps(self):
        """Node(max_closed_streams=1) with logger omitted must clamp, not raise.

        The low-cap warning used the `logger` parameter, which is None when
        omitted, so construction raised AttributeError (wrapped as NodeAPIError)
        instead of clamping to the safe floor.
        """
        with patch("ssl.SSLContext.load_verify_locations"), self.assertLogs(level="WARNING") as captured:
            node = GrpcNode(
                address="127.0.0.1",
                port=1,
                api_port=1,
                server_ca="test",
                api_key="00000000-0000-0000-0000-000000000000",
                node_id="cap-floor-no-logger",
                user_sync_store=InMemoryUserSyncStore(),
                sync_poll_interval=0.01,
                max_closed_streams=1,
            )
        try:
            self.assertEqual(node.channel._max_closed_streams, bridge_grpclib.MIN_MAX_CLOSED_STREAMS)
            self.assertIn("below the safe floor", "\n".join(captured.output))
        finally:
            node._close_chan()

    async def test_verified_proxied_channel_keeps_the_cap(self):
        """A proxied TLS channel keeps the caller's cap and wraps the protocol once.

        The protocol factory used to wrap an already capped protocol a second time,
        which made the capped class its own base (TypeError: inconsistent MRO) and
        failed every connection on the TLS + proxy path.
        """
        policy = TLSPolicy.resolve(None, None)
        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS
        channel = VerifiedProxiedChannel(
            host="127.0.0.1",
            port=1,
            ssl=policy.context("h2"),
            tls_policy=policy,
            tls_status=TLSStatus(),
            proxy_url="socks5://127.0.0.1:1",
            max_closed_streams=cap,
        )
        try:
            protocol = channel._protocol_factory()
            self.assertIsInstance(protocol, bridge_grpclib._CappedH2Protocol)
            self.assertEqual(type(protocol).max_closed_streams, cap)
            self.assertIs(type(protocol).__mro__[1], bridge_grpclib._CappedH2Protocol)
            self.assertEqual(channel._max_closed_streams, cap)
        finally:
            channel.close()

    async def test_verified_proxied_channel_caps_real_tls_history(self):
        """A real TLS gRPC connection through the proxy path stays capped and usable."""
        ctx, pem = tls_server_context()
        policy = TLSPolicy.resolve(pem, None)
        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS

        server = Server([_SyncUsersReceiver()])
        await server.start("127.0.0.1", 0, ssl=ctx)
        port = server._server.sockets[0].getsockname()[1]

        channel = VerifiedProxiedChannel(
            host="127.0.0.1",
            port=port,
            ssl=policy.context("h2"),
            tls_policy=policy,
            tls_status=TLSStatus(),
            proxy_url="socks5://127.0.0.1:1",
            max_closed_streams=cap,
        )
        try:
            with patch.object(bridge_grpclib, "Proxy", _DirectProxy):
                stub = service_grpc.NodeServiceStub(channel)
                for _ in range(cap * 4):
                    await stub.SyncUsers(service.Users(users=[service.User(email="u0@x")]))
                h2_conn = channel._protocol.connection._connection
                self.assertEqual(h2_conn._closed_streams._size_limit, cap)
                self.assertLessEqual(len(h2_conn._closed_streams), cap)
                # The cap trims history without breaking the connection: unrelated RPCs keep working.
                await stub.SyncUsers(service.Users(users=[service.User(email="u1@x")]))
        finally:
            channel.close()
            server.close()
            await server.wait_closed()

    async def test_reconnect_keeps_the_cap_on_the_new_connection(self):
        """A dropped transport makes the channel dial again; the fresh h2 connection is capped too."""
        server = Server([_SyncUsersReceiver()])
        await server.start("127.0.0.1", 0)
        port = server._server.sockets[0].getsockname()[1]

        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS
        with patch.object(bridge_grpclib, "Proxy", _DirectProxy):
            channel = ProxiedChannel(
                "127.0.0.1", port, ssl=False, proxy_url="socks5://127.0.0.1:1", max_closed_streams=cap
            )
            try:
                stub = service_grpc.NodeServiceStub(channel)
                await stub.SyncUsers(service.Users())
                first = channel._protocol.connection._connection
                self.assertEqual(first._closed_streams._size_limit, cap)

                channel._protocol.connection._transport.close()
                for _ in range(50):
                    if not channel._connected:
                        break
                    await asyncio.sleep(0.02)
                self.assertFalse(channel._connected)

                await stub.SyncUsers(service.Users())
                second = channel._protocol.connection._connection
                self.assertIsNot(second, first)
                self.assertEqual(second._closed_streams._size_limit, cap)
            finally:
                channel.close()
        server.close()
        await server.wait_closed()

    async def test_floor_keeps_a_reset_stream_recognisable(self):
        """At the floor a late frame on a reset stream is a stream error, not a connection kill.

        h2 answers a frame for a locally reset stream with RST_STREAM only while the
        stream is still in the closed-stream history. Once the cap evicts it, the very
        same frame becomes a connection-level error that takes every unrelated RPC
        with it. The floor therefore protects a reset stream for exactly
        MIN_MAX_CLOSED_STREAMS more closures, and no longer.
        """
        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS
        channel = ProxiedChannel(host="127.0.0.1", port=1, proxy_url="socks5://127.0.0.1:1", max_closed_streams=cap)
        try:
            protocol = channel._protocol_factory()
            protocol.connection_made(_StubTransport())
            h2_conn = protocol.connection._connection
            encoder = H2Connection().encoder
            self.assertEqual(h2_conn._closed_streams._size_limit, cap)

            h2_conn.send_headers(3, [(":method", "POST"), (":path", "/x")], end_stream=False)
            h2_conn.reset_stream(3)
            stream_id = 5
            for _ in range(cap - 2):
                h2_conn.send_headers(stream_id, [(":method", "POST"), (":path", "/x")], end_stream=True)
                h2_conn.receive_data(late_frame(encoder, stream_id))
                stream_id += 2

            self.assertIn(3, h2_conn._closed_streams)
            h2_conn.receive_data(late_frame(encoder, 3))
            h2_conn.send_headers(stream_id, [(":method", "POST"), (":path", "/x")], end_stream=True)
            h2_conn.receive_data(late_frame(encoder, stream_id))

            while 3 in h2_conn._closed_streams:
                stream_id += 2
                h2_conn.send_headers(stream_id, [(":method", "POST"), (":path", "/x")], end_stream=True)
                h2_conn.receive_data(late_frame(encoder, stream_id))
            with self.assertRaises(StreamIDTooLowError):
                h2_conn.receive_data(late_frame(encoder, 3))
        finally:
            channel.close()

    async def test_peer_reset_and_late_data_on_evicted_stream_keep_other_rpcs_alive(self):
        """Frames for a stream the cap evicted must not cost the connection its other RPCs.

        After the cap drops a stream from `_closed_streams`, h2 no longer knows it:
        a peer RST_STREAM and a late DATA are ignored, a late HEADERS is the
        connection-level StreamIDTooLowError documented above. Either way the same
        connection keeps serving new RPCs.
        """
        server = Server([_SyncUsersReceiver()])
        await server.start("127.0.0.1", 0)
        port = server._server.sockets[0].getsockname()[1]

        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS
        node = self.make_node(port, max_closed_streams=cap)
        node._close_chan()
        with patch.object(bridge_grpclib, "Proxy", _DirectProxy):
            node.channel = ProxiedChannel(
                "127.0.0.1", port, ssl=False, proxy_url="socks5://127.0.0.1:1", max_closed_streams=cap
            )
            node._client = service_grpc.NodeServiceStub(node.channel)
            try:
                for _ in range(cap * 4):
                    await node._client.SyncUsers(service.Users(), metadata=node._metadata)

                h2_conn = node.channel._protocol.connection._connection
                self.assertEqual(h2_conn._closed_streams._size_limit, cap)
                self.assertNotIn(1, h2_conn._closed_streams)

                # The peer's frames for a stream the cap evicted are ignored, not fatal.
                self.assertEqual(h2_conn.receive_data(peer_reset_frame(1)), [])
                self.assertEqual(h2_conn.receive_data(late_data_frame(1)), [])
                self.assertNotEqual(h2_conn.state_machine.state, ConnectionState.CLOSED)

                await node._client.SyncUsers(service.Users(), metadata=node._metadata)
                self.assertLessEqual(len(h2_conn._closed_streams), cap)
            finally:
                node._close_chan()
        server.close()
        await server.wait_closed()

    async def test_timed_out_request_leaves_capped_history_and_channel_usable(self):
        """A request timeout cancels its stream; the cap still bounds history and later RPCs work."""
        release = asyncio.Event()

        class Receiver(_SyncUsersReceiver):
            async def get_base_info(self, stream):
                await stream.recv_message()
                await release.wait()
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

        server = Server([Receiver()])
        await server.start("127.0.0.1", 0)
        port = server._server.sockets[0].getsockname()[1]

        cap = bridge_grpclib.MIN_MAX_CLOSED_STREAMS
        node = self.make_node(port, max_closed_streams=cap)
        node._close_chan()
        with patch.object(bridge_grpclib, "Proxy", _DirectProxy):
            node.channel = ProxiedChannel(
                "127.0.0.1", port, ssl=False, proxy_url="socks5://127.0.0.1:1", max_closed_streams=cap
            )
            node._client = service_grpc.NodeServiceStub(node.channel)
            try:
                with self.assertRaises(NodeAPIError) as raised:
                    await node._handle_grpc_request(node._client.GetBaseInfo, service.Empty(), timeout=0.2)
                self.assertEqual(raised.exception.detail, "Request timed out")

                h2_conn = node.channel._protocol.connection._connection
                self.assertEqual(h2_conn._closed_streams._size_limit, cap)
                self.assertLessEqual(len(h2_conn._closed_streams), cap)

                for _ in range(cap * 4):
                    await node._client.SyncUsers(service.Users(), metadata=node._metadata)
                self.assertLessEqual(len(h2_conn._closed_streams), cap)

                release.set()
                info = await node._handle_grpc_request(node._client.GetBaseInfo, service.Empty(), timeout=5)
                self.assertIsInstance(info, service.BaseInfoResponse)
            finally:
                node._close_chan()
                release.set()
        server.close()
        await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
