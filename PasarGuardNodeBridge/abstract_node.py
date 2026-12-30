from abc import ABC, abstractmethod
from asyncio import Queue
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager

from PasarGuardNodeBridge.common import service_pb2 as service
from PasarGuardNodeBridge.controller import Controller, NodeAPIError


class PasarGuardNode(Controller, ABC):
    @abstractmethod
    async def start(
        self,
        config: str,
        backend_type: service.BackendType,
        users: list[service.User],
        keep_alive: int = 0,
        exclude_inbounds: list[str] | None = None,
        timeout: int | None = None,
    ) -> service.BaseInfoResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def stop(self, timeout: int | None = None) -> None:
        raise NotImplementedError

    @abstractmethod
    async def info(self, timeout: int | None = None) -> service.BaseInfoResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_system_stats(self, timeout: int | None = None) -> service.SystemStatsResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_backend_stats(self, timeout: int | None = None) -> service.BackendStatsResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_stats(
        self, stat_type: service.StatType, reset: bool = True, name: str = "", timeout: int | None = None
    ) -> service.StatResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_outbounds_latency(self, name: str = "", timeout: int | None = None) -> service.LatencyResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def test_outbounds(
        self,
        outbounds: str,
        tags: list[str],
        mode: str = "http",
        url: str = "https://www.google.com/generate_204",
        dns: str = "",
        test_timeout: int = 10,
        timeout: int | None = None,
    ) -> service.OutboundTestResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_user_online_stats(self, email: str, timeout: int | None = None) -> service.OnlineStatResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_user_online_ip_list(
        self, email: str, timeout: int | None = None
    ) -> service.StatsOnlineIpListResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_online_users(self, timeout: int | None = None) -> service.OnlineUsersResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def sync_users(
        self, users: list[service.User], flush_pending: bool = False, timeout: int | None = None
    ) -> service.Empty | None:
        raise NotImplementedError

    @abstractmethod
    async def sync_users_chunked(
        self, users: list[service.User], chunk_size: int = 100, flush_pending: bool = False, timeout: int | None = None
    ) -> list[service.User]:
        raise NotImplementedError

    @abstractmethod
    async def list_routing_rules(self, timeout: int | None = None) -> service.RoutingRulesResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def get_balancer_info(self, tag: str, timeout: int | None = None) -> service.BalancerInfoResponse | None:
        raise NotImplementedError

    @abstractmethod
    async def test_route(
        self,
        inbound_tag: str = "",
        network: str = "",
        target_ip: str = "",
        target_domain: str = "",
        target_port: int = 0,
        protocol: str = "",
        user: str = "",
        attributes: dict[str, str] | None = None,
        field_selectors: list[str] | None = None,
        publish_result: bool = False,
        timeout: int | None = None,
    ) -> service.RouteResult | None:
        raise NotImplementedError

    @abstractmethod
    async def add_routing_rule(
        self, rule: str, should_reset: bool = False, timeout: int | None = None
    ) -> service.Empty | None:
        raise NotImplementedError

    @abstractmethod
    async def remove_routing_rule(self, rule_tag: str, timeout: int | None = None) -> service.Empty | None:
        raise NotImplementedError

    @abstractmethod
    async def override_balancer_target(
        self, balancer_tag: str, target: str, timeout: int | None = None
    ) -> service.Empty | None:
        raise NotImplementedError

    @abstractmethod
    async def _check_node_health(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def _sync_batch_users(self, users: list[service.User]) -> list[service.User]:
        """Sync a batch of users individually. Returns list of failed users to requeue."""
        raise NotImplementedError

    @abstractmethod
    def stream_logs(self, max_queue_size: int = 1000) -> AbstractAsyncContextManager[Queue[str | NodeAPIError]]:
        raise NotImplementedError

    @abstractmethod
    def stream_connections(
        self, max_events_per_sec: int = 0, summarize: bool = False
    ) -> AsyncGenerator[service.ConnectionBatch, None]:
        """Yield the connections of all users in batches, for nodes with the feature ``connections.stream``.

        ``max_events_per_sec`` limits how many connections are sent one by one. The node drops the others,
        or with ``summarize`` counts them per user and address in ``batch.summaries``.

        It only ends by raising NodeAPIError, also when the node closes the stream because its core restarted.
        Wrap it in ``contextlib.aclosing`` to close the stream as soon as you stop reading.
        """
        raise NotImplementedError
