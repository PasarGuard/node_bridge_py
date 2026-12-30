import asyncio
import contextlib
import logging
import unittest
from unittest.mock import patch

from aiohttp import web
from grpclib.client import Channel
from grpclib.const import Cardinality, Handler, Status
from grpclib.exceptions import GRPCError
from grpclib.server import Server

from PasarGuardNodeBridge import NodeAPIError
from PasarGuardNodeBridge.aiohttp_compat import LazyClientSession, make_timeout
from PasarGuardNodeBridge.common import service_grpc
from PasarGuardNodeBridge.common import service_pb2 as service
from PasarGuardNodeBridge.grpclib import Node as GrpcNode
from PasarGuardNodeBridge.rest import Node as RestNode
from PasarGuardNodeBridge.storage import InMemoryUserSyncStore

ONLINE = service.OnlineUsersResponse(users=[service.OnlineUser(email="7", ips=["203.0.113.5", "2001:db8::1"])])
# The second one needs two bytes for its size.
BATCHES = [
    service.ConnectionBatch(events=[service.ConnectionEvent(email="7", src_ip="203.0.113.5", dst_port=443)]),
    service.ConnectionBatch(events=[service.ConnectionEvent(email="8", detail="x" * 300)], dropped=3),
]


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.limit = None
        self.hold = asyncio.Event()
        self.left = asyncio.Event()
        self.ending = "close"

    def make_node(self, node_class, port):
        with patch("ssl.SSLContext.load_verify_locations"):
            return node_class(
                address="127.0.0.1",
                port=port,
                api_port=port,
                server_ca="test",
                api_key="00000000-0000-0000-0000-000000000000",
                name="connections",
                node_id="connections",
                user_sync_store=InMemoryUserSyncStore(),
                logger=logging.getLogger("connections"),
            )

    @contextlib.asynccontextmanager
    async def grpc_node(self):
        async def connections(stream):
            self.limit = await stream.recv_message()
            if self.ending == "refuse":
                raise GRPCError(Status.UNIMPLEMENTED, "no such call")
            for batch in BATCHES:
                await stream.send_message(batch)
            if self.ending == "hold":
                try:
                    await self.hold.wait()
                finally:
                    self.left.set()

        async def online(stream):
            await stream.recv_message()
            await stream.send_message(ONLINE)

        class Service:
            def __mapping__(self):
                path = "/service.NodeService/"
                return {
                    f"{path}StreamConnections": Handler(
                        connections, Cardinality.UNARY_STREAM, service.ConnectionsRequest, service.ConnectionBatch
                    ),
                    f"{path}GetOnlineUsers": Handler(
                        online, Cardinality.UNARY_UNARY, service.Empty, service.OnlineUsersResponse
                    ),
                }

        server = Server([Service()])
        await server.start("127.0.0.1", 0)
        port = server._server.sockets[0].getsockname()[1]
        node = self.make_node(GrpcNode, port)
        node.channel.close()
        node.channel = Channel(host="127.0.0.1", port=port)
        node._client = service_grpc.NodeServiceStub(node.channel)
        try:
            yield node
        finally:
            self.hold.set()
            node._close_chan()
            await node._json_client.close()
            server.close()
            await asyncio.wait_for(server.wait_closed(), 5)

    @contextlib.asynccontextmanager
    async def rest_node(self):
        async def connections(request):
            self.limit = service.ConnectionsRequest.FromString(await request.read())
            if self.ending == "refuse":
                return web.Response(status=501, text="no such call")
            response = web.StreamResponse()
            await response.prepare(request)
            for batch in BATCHES:
                data = batch.SerializeToString()
                size = len(data)
                prefix = bytes([size]) if size < 128 else bytes([size & 127 | 128, size >> 7])
                await response.write(prefix + data)
            if self.ending == "hold":
                while request.transport is not None:
                    await asyncio.sleep(0.01)
                self.left.set()
            return response

        async def online(_request):
            return web.Response(body=ONLINE.SerializeToString())

        app = web.Application()
        app.router.add_get("/connections", connections)
        app.router.add_get("/stats/users/online", online)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        node = self.make_node(RestNode, port)
        await node._client.close()
        node._client = LazyClientSession(
            ssl_context=None, headers={}, base_url=f"http://127.0.0.1:{port}/", timeout=make_timeout(None)
        )
        try:
            yield node
        finally:
            await node._client.close()
            await node._json_client.close()
            await runner.cleanup()

    def each_transport(self):
        for make in (self.grpc_node, self.rest_node):
            with self.subTest(transport=make.__name__):
                self.setUp()
                yield make

    async def test_online_users(self):
        for make in self.each_transport():
            async with make() as node:
                self.assertEqual(await node.get_online_users(), ONLINE)

    async def test_batches_arrive_and_the_end_is_an_error(self):
        for make in self.each_transport():
            async with make() as node:
                got = []
                with self.assertRaises(NodeAPIError) as raised:
                    async for batch in node.stream_connections(max_events_per_sec=50, summarize=True):
                        got.append(batch)
                self.assertEqual(got, BATCHES)
                self.assertEqual((self.limit.max_events_per_sec, self.limit.summarize), (50, True))
                self.assertIn("ended by the node", raised.exception.detail)

    async def test_a_node_without_the_call(self):
        for make in self.each_transport():
            self.ending = "refuse"
            async with make() as node:
                with self.assertRaises(NodeAPIError) as raised:
                    await anext(node.stream_connections())
                self.assertEqual(raised.exception.code, 501)

    async def test_leaving_closes_the_stream_on_the_node(self):
        for make in self.each_transport():
            self.ending = "hold"
            async with make() as node:
                async with contextlib.aclosing(node.stream_connections()) as batches:
                    self.assertEqual(await anext(batches), BATCHES[0])
                await asyncio.wait_for(self.left.wait(), 5)

    async def test_a_cancelled_reader_closes_the_stream_on_the_node(self):
        for make in self.each_transport():
            self.ending = "hold"
            async with make() as node:
                started = asyncio.Event()

                async def read(node=node, started=started):
                    async with contextlib.aclosing(node.stream_connections()) as batches:
                        async for _ in batches:
                            started.set()

                task = asyncio.create_task(read())
                await asyncio.wait_for(started.wait(), 5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await asyncio.wait_for(self.left.wait(), 5)


if __name__ == "__main__":
    unittest.main()
