# PasarGuard Node Bridge (Python)

Async Python client for connecting to a [PasarGuard node](https://github.com/PasarGuard/node) over `gRPC` or `REST`.

This package provides:
- Strongly typed protobuf models (`service_pb2`)
- Unified node API for both transport types
- User sync helpers (single, batch, and chunked streaming)
- Health/version helpers
- On-demand log streaming
- Node maintenance endpoints (update core/node/geofiles and hard reset)

## Installation

```bash
pip install pasarguard-node-bridge
```

## Requirements

- Python `>=3.12`
- A reachable PasarGuard node
- Node service port (`port`) for gRPC or protobuf-REST
- Node JSON API port (`api_port`) for maintenance endpoints
- Optional PEM trust certificates or a SHA-256 leaf certificate fingerprint
- API key (UUID string)

## Import

```python
import PasarGuardNodeBridge as Bridge
from PasarGuardNodeBridge.common import service_pb2 as service
```

## Create A Node Client

```python
node = Bridge.create_node(
    connection=Bridge.NodeType.grpc,  # Bridge.NodeType.grpc or Bridge.NodeType.rest
    address="127.0.0.1",
    port=2096,  # gRPC or protobuf-REST port (based on connection)
    api_port=2097,  # REST JSON API port (used internally for maintenance)
    server_ca=server_ca_pem_string,
    api_key="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
    name="node-1",  # optional
    extra={"region": "eu-1"},  # optional
    default_timeout=10,  # optional
    internal_timeout=15,  # optional
    proxy="socks5://user:pass@127.0.0.1:1080",  # optional
)
```

### `create_node(...)` Parameters

- `connection`: `Bridge.NodeType.grpc` or `Bridge.NodeType.rest`
- `address`: node host/IP
- `port`: node service port
- `api_port`: node REST JSON API port
- `server_ca`: optional PEM certificate content, defaulting to `None` for system trust
- `certificate_sha256`: optional keyword-only SHA-256 leaf certificate fingerprint; takes precedence over PEM
- `api_key`: UUID string
- `name`: optional logger name
- `extra`: optional metadata dictionary
- `logger`: optional custom logger
- `default_timeout`: default timeout for public API methods
- `internal_timeout`: timeout used for internal sync/log operations
- `proxy`: optional upstream proxy URL for node traffic
- `max_message_size`: gRPC only, HTTP/2 window/message sizing

### TLS verification

Every node and maintenance connection uses TLS and API-key authentication. Verification is selected
from the saved fields, with no fallback after a failure:

| Configuration | Verification |
| --- | --- |
| Nonempty `certificate_sha256` | Exact leaf certificate pin, validity dates, and domain/IP SAN |
| Otherwise, nonempty `server_ca` | Existing PEM trust store and hostname verification |
| Both absent/empty | Runtime system trust store and standard identity verification |

`api_key` is required. Both `server_ca=None` and `certificate_sha256=None` are keyword-only. Existing keyword-based
PEM configurations continue working. For a publicly trusted certificate, omit `server_ca` and
`certificate_sha256` (or pass `server_ca=None`/`""`). For self-signed certificates, pass
`certificate_sha256="ab..."` using the SHA-256 of the complete leaf certificate DER encoding.
Contiguous hexadecimal and colon-separated byte pairs are accepted case-insensitively and normalized.
Nonempty PEM is validated even when a pin takes precedence. Pinned verification requires a matching
SAN; the Common Name is never used as a fallback.

The main service and maintenance endpoints must present the same leaf certificate when pinned,
including behind a TLS-terminating proxy. The address and both ports identify the TLS frontend;
the bridge has no plaintext backend option. HTTP redirects are disabled. Established streams and pooled
connections remain usable after certificate expiry. Fresh connections repeat date, identity, and
trust/pin verification before sending credentials; a matching pin never bypasses date checks.
Health-check reconnection attempts use exponential backoff with jitter from one second up to one minute.
Direct requests and interrupted mutations are not automatically replayed.

`node.get_tls_status()` returns separate `service` and `maintenance` observations in memory. Each
contains `fingerprint`, `not_valid_before`, `not_valid_after`, `observed_at` (UTC datetimes),
`connection_error`, `error_at`, `unknown`, and `stale`. Only a fresh verified handshake refreshes
the certificate observation and clears a connection error. Errors retain the last verified certificate;
unknown or expired observations are stale. Treat an expired observation as “last observed certificate
expired”: an established connection may still work while fresh connections fail. Applications can
apply additional age limits using `observed_at`. Creating a new client for an endpoint change or
calling `configure_tls(...)` clears both observations. Pins and PEM are never automatically replaced.

`NodeConfig` and registry helpers preserve the optional fingerprint through serialization. To change
verification on a live client, use `await node.configure_tls(server_ca=pem, certificate_sha256=pin)`.
This replaces both verification fields and retires existing connections and pools. Omitted fields
are cleared: `await node.configure_tls()` selects system trust, and
`await node.configure_tls(server_ca=pem)` restores PEM verification. Invalid replacement fields leave
the current connections intact. Panel applications may instead dispose of the old client and create
a new one whenever either verification field changes.

### Proxy Formats

- `socks5://127.0.0.1:1080`
- `socks5://user:pass@127.0.0.1:1080`
- `socks4://127.0.0.1:1080`
- `http://127.0.0.1:3128`
- `http://user:pass@127.0.0.1:3128`
- `https://user:pass@proxy.example.com:443`

REST and maintenance requests support HTTPS proxies with certificate pinning. The proxy certificate
is verified against the runtime system trust store, including its hostname, before proxy credentials
are sent. The node certificate is verified separately against `certificate_sha256` inside the tunnel.
For a private proxy CA, configure the runtime trust store (for example, `SSL_CERT_FILE`);
`server_ca` and `certificate_sha256` describe the node. gRPC does not support HTTPS proxies.

### Connection Types

- `Bridge.NodeType.grpc`: gRPC transport via `grpclib`
- `Bridge.NodeType.rest`: protobuf-over-HTTP transport

## User/Proxy Builders

Use helpers for creating protobuf user/proxy payloads. For Shadowsocks, supply the user password here and set the encryption method in each inbound’s settings.

```python
user = Bridge.create_user(
    email="alice@example.com",
    proxies=Bridge.create_proxy(
        vmess_id="0d59268a-9847-4218-ae09-65308eb52e08",
        vless_id="0d59268a-9847-4218-ae09-65308eb52e08",
        vless_flow="",
        trojan_password="",
        shadowsocks_password="",
        wireguard_public_key="",
        wireguard_peer_ips=["10.10.0.2/32"],
    ),
    inbounds=["inbound-tag-1"],
)
```

For an MTProto node, pass the user's secret (32 hex characters). `proxies.mtproto` is set only when the secret is not
blank. A limit of `None` or `0` means no per-user limit.

```python
proxies = Bridge.create_proxy(
    mtproto_secret="0123456789abcdef0123456789abcdef",
    mtproto_user_ad_tag=None,  # optional, 32 hex characters
    mtproto_max_tcp_conns=None,  # optional
    mtproto_max_unique_ips=None,  # optional
)
```

`create_proxy` also takes the logins of sing-box and VPN cores: `tuic_uuid` and `tuic_password`, `anytls_password`,
`naive_username` and `naive_password`, and `vpn_password`. A login that is missing or incomplete is not sent.

### User limits

Pro nodes limit what one user may use at the same time. `None` leaves the core's default and `0` is unlimited. Speeds
are in kbit/s for each direction. `xray`, `singbox` and `vpn` replace a value on that kind of core only:

```python
from PasarGuardNodeBridge.common.service_pb2 import CoreLimits

user = Bridge.create_user(
    email="42",
    proxies=proxies,
    inbounds=["inbound-tag-1"],
    limits=Bridge.create_limits(ips=2, speed=20_000, singbox=CoreLimits(speed=10_000)),
)
```

`(await node.info()).features` lists what the running core enforces. Other nodes ignore the limits.

## Start/Stop Lifecycle

You should `start()` before calling stats/sync/log methods.

```python
await node.start(
    config=config_json_string,
    backend_type=service.BackendType.XRAY,  # or service.BackendType.WIREGUARD / service.BackendType.MTPROTO
    users=[user],  # optional initial user set
    keep_alive=30,  # optional
    exclude_inbounds=[],  # optional
    timeout=20,
)

info = await node.info()
print(info.node_version, info.core_version)

await node.stop()
```

## Method Examples

### 1. Queue-Based User Updates (recommended for frequent updates)

`update_user` and `update_users` enqueue users and a background worker handles retries and batching.

The worker claims at most `sync_batch_size` users per delivery (default: 100). Nodes
supporting chunked sync (`>=0.2.0`) use that transport even for small updates;
older nodes retain the per-user transport. `sync_chunk_size` controls the number
of users per stream message (default: 100). Both options are positive integers
accepted by `create_node(...)` and `create_node_from_config(..., **runtime_overrides)`.

`sync_lease_seconds` (default: 30) bounds the entire queued delivery, including
storage reads, an optional resolver, waiting for the transport lock, and sending
all chunks. Delivery is cancelled before the lease expires. Failed deliveries
and storage errors retry with exponential backoff up to 30 seconds.

A node fails the whole batch when it cannot apply one user in it. Such a rejected
batch is split until the rejected users are alone, so everyone else is still
delivered. A round makes at most 16 sends for this and starts none that could
outlast the round; users not tested by then go back to the queue at once (to be
sent one by one if the round found as many rejected users as accepted ones).
Users the node rejected before are retried as one batch, then one by one if it
is rejected again. The rejected users leave the queue and are queued again after a
backoff, so they never hold back later updates: 2 seconds doubling to 60
seconds; after about 10 minutes an add is retried every 5 minutes (a removal
stays at 60 seconds) and one error is logged for that user. Nothing is dropped.
A retry goes back through the store and is claimed with a lease like any other
update, so a newer update for the same user always wins: the controller calls
the store's `request_refresh(node_id, emails)` when it has one, otherwise
`enqueue_users_if_absent(node_id, users)` (the default store has it), otherwise
`enqueue_users` with the held payload, which could replace a newer update
written by another producer. A newer update through this controller forgets the
user's backoff, and a successful `start(...)`, `sync_users(...)` or
`flush_pending_users()` clears all of them. The backoff state lives in this
controller's memory, one entry per user; with several workers on one store each
keeps its own, and a clear on one does not reach the others (their next retry
re-queues the user, which is harmless when the store re-derives current state or
a `user_sync_resolver` is set). With several controllers on one store, set a
`user_sync_resolver` (or use a store with `request_refresh`) so every delivery
reads the current state: without one, an older held payload can still be
delivered after a newer one that the node also rejected and that is waiting in
another controller's backoff. `sync_users_chunked` sets `rejected=True` on its
returned failed list for such node rejections; transport errors are retried as
a whole.

`disconnect()` stops this controller's worker and preserves shared queued work.
`connect()` wakes the worker to recover it. An external producer that writes
directly to the store should also notify a healthy controller with
`await node.wake_sync_worker()`; an idle controller is not a permanent queue poller.

```python
await node.update_user(user)

more_users = [user1, user2, user3]
await node.update_users(more_users)
```

#### Shared Storage For Multiple Workers

By default, queued user updates are kept in a process-local in-memory store shared by node instances. This coordinates controllers in a single worker process when they use the same `node_id` (or the same service URL when `node_id` is omitted). For multi-process or multi-host deployments, pass a shared `user_sync_store` implementation so all workers claim from the same pending-user queue. The package only defines the async protocol; Redis, NATS KV, SQL, or any other backend can be implemented by your application.

```python
store = MyRedisUserSyncStore(redis_client)  # implements Bridge.UserSyncStoreProtocol

node = Bridge.create_node(
    connection=Bridge.NodeType.grpc,
    address="127.0.0.1",
    port=2096,
    api_port=2097,
    server_ca=server_ca_pem_string,
    api_key="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
    node_id="node-1",
    worker_id="worker-a",
    user_sync_store=store,
)
```

A `UserSyncStoreProtocol` implementation must provide these async methods:

- `enqueue_users(node_id, users)` stores latest user payloads by email.
- `claim_users(node_id, worker_id, limit, lease_seconds)` atomically leases work and returns `ClaimedUser` items.
- `ack_users(node_id, tokens)` removes successfully synced claims.
- `requeue_users(node_id, claimed_users)` makes failed claims available again.
- `clear(node_id)` clears pending and claimed updates for a node.

Delivery is at-least-once. A crashed worker may cause the same latest user payload to be synced again after its lease expires, so external adapters should use atomic claim/lease operations such as Redis Lua/transactions or NATS KV revision compare-and-set.

Claims must exclude concurrent delivery of the same email until release or lease
expiry. Acknowledging an older revision must preserve a newer queued update;
requeuing an expired, cleared or already acknowledged token must not recreate
its old payload. The default store implements these rules and copies protobuf
messages so caller mutations cannot change queued work. An optional
`has_pending(node_id) -> bool` should include leased work, allowing the worker to
keep polling until it can recover an abandoned lease. Without this optional
method, the worker polls through a lease recovery window after reconnect or a
storage failure.

Adapters that track uncertain acknowledgements may return the affected emails
from `ack_users`; such adapters must also provide `request_refresh(node_id,
emails)` to durably request delivery of current application state. An optional
`refresh_claimed(node_id, claimed_users)` can similarly replace work delivered
across a full-sync fence with refresh markers. Without that hook, the worker
requeues those claims using the store's normal revision checks.

Cancellation limits how long this client sends a leased batch. It cannot undo a
request that a remote server has already accepted, or provide exactly-once
delivery. Process-local storage does not survive process termination; use a
durable shared store when that is required.

#### Resolve queued users from current application state

Applications can pass `user_sync_resolver=resolve_users` when constructing a
node. This optional async callback receives `(node_id, emails)` and returns one
current protobuf `User` for each requested email immediately before delivery.
The library does not access an application database. Return an explicit removal
payload, as appropriate for the node backend, for a deleted user. A missing email
or callback failure retries the batch without sending stale fallback data.

#### Coordinate full snapshots with background updates

Use a deferred loader when a full snapshot must coexist with queued updates:

```python
async def load_users():
    return await application.load_current_node_users(node.node_id)


await node.sync_users_from_source(load_users, timeout=30)
```

This acquires a shared full-sync fence, waits for already claimed deliveries to
finish, captures queued revisions, then calls the loader and sends the snapshot.
Only a successful snapshot retires captured revisions. Updates queued during
the snapshot remain available for subsequent delta delivery. Failures retain
queued work, and loss of the renewable fence aborts the operation. A competing
full sync receives `NodeAPIError(409)`.

The default in-memory store supports this operation across controllers in one
process. External stores must implement `SnapshotUserSyncStoreProtocol` with
atomic `begin_full_sync`, `renew_full_sync`, `end_full_sync`, `fence_state`,
`capture_queued` and `retire_captured` methods. A fence has an owner token, an
expiry and a monotonically increasing generation. Claims must be blocked while
it is active. Captures return pending revisions and the number of live claims;
retirement removes only matching revisions. Stale owners cannot renew or release
a replacement fence. All controllers sharing a store must honor this contract.
Stores implementing only `UserSyncStoreProtocol` retain the queue API, but the
new snapshot helper rejects them instead of silently using a local lock.

For custom orchestration, `full_sync_fence()`, `capture_queued_work()` and
`retire_queued_work(captured)` expose the same steps. Keep capture, the authoritative
read, transmission and retirement inside the fence; call the yielded hold's
`check()` before transmission and retirement. Prefer `sync_users_from_source()`
unless custom orchestration is necessary.

Existing direct `sync_users(...)` and `sync_users_chunked(...)` retain their
behavior. Their explicit `flush_pending=True` option clears queued work before
sending; use `sync_users_from_source()` when pending updates must survive a failed
full sync. `flush_pending_users()` remains an explicit queue discard operation.

Lifecycle operations are coordinated through the same model. The default process-local coordinator prevents concurrent `start()`, `stop()`, `update_node()`, `update_core()`, `update_geofiles()`, and `hard_reset()` calls from controllers for the same node in one process. Pass a shared `lifecycle_coordinator` in multi-process or multi-host deployments so only one worker can perform a lifecycle operation at a time. Read-only status cron jobs can call stats/info normally; if they write shared observed status, use the current lifecycle epoch so stale cron results cannot overwrite a newer reconnect result.

While an operation runs, the controller renews its lease by calling the coordinator's `heartbeat(lease)` every third of `lifecycle_lease_seconds`. Return `True` when the lease was renewed and `False` when this lease is no longer held (released, or expired and taken by another worker); the controller then stops renewing. An exception from `heartbeat` is logged and the next renewal is tried as usual.

```python
lifecycle = MyRedisLifecycleCoordinator(redis_client)

node = Bridge.create_node(
    connection=Bridge.NodeType.grpc,
    address="127.0.0.1",
    port=2096,
    api_port=2097,
    server_ca=server_ca_pem_string,
    api_key="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
    node_id="node-1",
    worker_id="worker-a",
    user_sync_store=store,
    lifecycle_coordinator=lifecycle,
)

state = await node.get_lifecycle_state()
health = await node.get_health()
if state is not None:
    await node.update_observed_lifecycle(
        Bridge.LifecycleStatus.HEALTHY if health is Bridge.Health.HEALTHY else Bridge.LifecycleStatus.BROKEN,
        expected_epoch=state.epoch,
    )
```

A lifecycle adapter must atomically acquire/release leases and fence writes with the returned epoch. This prevents a cron status job or another worker from overwriting the result of a newer `start()`, `stop()`, or reconnect flow.

Node connection configs can also be stored through a registry protocol:

```python
registry = MyNodeRegistry(...)
config = Bridge.NodeConfig(
    connection="grpc",
    address="127.0.0.1",
    port=2096,
    api_port=2097,
    server_ca=server_ca_pem_string,
    api_key="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
)

await Bridge.save_node_config(registry, "node-1", config)
node = await Bridge.create_node_from_registry(
    registry,
    "node-1",
    user_sync_store=store,
    worker_id="worker-a",
)
```

### 2. Direct User Sync

Use direct sync when you want explicit control in your flow.

```python
await node.sync_users([user1, user2], timeout=15)
```

### 3. Chunked Sync For Large Batches

```python
failed_users = await node.sync_users_chunked(
    users=large_user_list,
    chunk_size=500,
    timeout=30,
)

if failed_users:
    print(f"Failed users: {len(failed_users)}")
```

### 4. Stats APIs

```python
system_stats = await node.get_system_stats()
backend_stats = await node.get_backend_stats()
latencies = await node.get_outbounds_latency()

all_outbounds = await node.get_stats(
    stat_type=service.StatType.Outbounds,
    reset=False,
)

single_user_online = await node.get_user_online_stats("alice@example.com")
single_user_ips = await node.get_user_online_ip_list("alice@example.com")
```

### 5. Health And Version Helpers

```python
health = await node.get_health()  # Bridge.Health enum
node_ver = await node.node_version()
core_ver = await node.core_version()
node_ver2, core_ver2 = await node.get_versions()
meta = await node.get_extra()
```

### 6. On-Demand Log Streaming

`stream_logs()` yields an `asyncio.Queue` that contains log lines (`str`) or `Bridge.NodeAPIError`.

```python
import asyncio

async with node.stream_logs(max_queue_size=200) as log_queue:
    for _ in range(20):
        item = await asyncio.wait_for(log_queue.get(), timeout=2)
        if isinstance(item, Bridge.NodeAPIError):
            raise item
        print(item)
```

### 7. Connections And Online Users

Reading the connections from the log costs the node and you a lot more than these two calls. Nodes that have
them list `connections.stream` and `users.online.bulk` in `(await node.info()).features`.

```python
from contextlib import aclosing

online = await node.get_online_users()  # everybody at once: online.users[0].email, .ips

async with aclosing(node.stream_connections()) as batches:
    async for batch in batches:  # raises Bridge.NodeAPIError when the stream ends
        for event in batch.events:
            print(event.email, event.src_ip, event.dst_host, event.dst_port)
        if batch.dropped:
            print(f"{batch.dropped} left out")
```

The node collects events for up to 250 ms per batch. If you read too slowly it drops events and counts them
in `dropped`, and `max_events_per_sec` sets a limit of your own.
With `summarize=True` it drops nothing: `batch.summaries` then has how many further connections each user had from
each address, about every 10 seconds.

### 8. Maintenance Endpoints

These methods use the node-serviced REST JSON API (`api_port`) for both gRPC and
REST clients. Requests include the configured `x-api-key` and return a buffered
response; read the response body with `response.json()`.

```python
reachable = await node.check_connectivity()
await node.update_node()
await node.update_core({"core_version": "latest"})
await node.update_core({"core_version": "v26.10.17"})
await node.update_geofiles({"region": "iran"})
await node.hard_reset()
```

Core versions accept `latest`, `vX.Y.Z`, or `X.Y.Z`. Geofile regions accept `iran`,
`russia`, or `china` (case-insensitive).

`hard_reset()` runs `pg-node restart` on the server and disconnects the local
client after success. Call `start(...)` again to initialize the backend.
Maintenance calls use dedicated timeouts (330 seconds for updates, 90 seconds
for hard reset), independent of `default_timeout`. Errors raise `NodeAPIError`
with the server's status code and detail; an unreachable management API raises
code `503`, and a conflicting lifecycle operation raises code `409`.

### 9. Routing APIs

Routing operations work over both gRPC and REST. They are xray-only: on a non-xray
(e.g. WireGuard) node the call fails with `Bridge.NodeAPIError` code `501`.

```python
rules = await node.list_routing_rules()
balancer = await node.get_balancer_info("balancer-tag")

route = await node.test_route(
    inbound_tag="inbound-1",
    network="tcp",
    target_domain="example.com",
    target_port=443,
)

# `rule` is one xray routing rule as JSON (same shape as a routing.rules[] entry).
# Appended by default (keeps existing rules); pass should_reset=True to clear all
# rules + balancers before adding.
await node.add_routing_rule('{"type":"field","outboundTag":"direct","domain":["example.com"],"ruleTag":"r1"}')
await node.remove_routing_rule("r1")
await node.override_balancer_target("balancer-tag", "outbound-tag")
```

### 10. Live Outbound Tests

`test_outbounds()` makes the node test outbounds in a temporary core. They do not have to be part
of the running config, so you can test changes before you save them. Like the routing calls, this is
xray-only and fails with `Bridge.NodeAPIError` code `501` on other backends. A node that is too old
for it answers `501` over gRPC and `404` over REST.

```python
import json

outbounds = [
    {"tag": "direct", "protocol": "freedom"},
    {"tag": "proxy", "protocol": "socks", "settings": {"address": "192.0.2.1", "port": 1080}},
]
response = await node.test_outbounds(json.dumps(outbounds), ["direct", "proxy"], mode="http")

for result in response.results:
    print(result.tag, f"{result.delay} ms" if result.success else result.error)
```

One call tests up to 16 tags, and `mode` is one of these:

- `tcp` connects to the server of the outbound. An outbound without a TCP port to dial gets the `http` test.
- `http` times a request over a connection that is already open, and looks up the exit IP and country.
- `real` times the first request, including the time it takes to connect.

The node does not test a WireGuard tunnel that its running core uses, because a second session would
stop the traffic of that tunnel for about 15 seconds. The result then has the mode `background` and
holds what the observatory of the core measured last.

## API Reference

### Lifecycle

- `start(config, backend_type, users, keep_alive=0, exclude_inbounds=[], timeout=None)`
- `stop(timeout=None)`
- `info(timeout=None)`

### Health/Version

- `get_health()`
- `node_version()`
- `core_version()`
- `get_versions()`
- `get_extra()`

### Stats

- `get_system_stats(timeout=None)`
- `get_backend_stats(timeout=None)`
- `get_stats(stat_type, reset=True, name="", timeout=None)`
- `get_outbounds_latency(name="", timeout=None)`
- `test_outbounds(outbounds, tags, mode="http", url="https://www.google.com/generate_204", dns="", test_timeout=10, timeout=None)` (Xray-only)
- `get_user_online_stats(email, timeout=None)`
- `get_user_online_ip_list(email, timeout=None)`
- `get_online_users(timeout=None)`

### User Sync

- `update_user(user)` (queued/background)
- `update_users(users)` (queued/background)
- `sync_users(users, flush_pending=False, timeout=None)` (direct)
- `sync_users_chunked(users, chunk_size=100, flush_pending=False, timeout=None)` (direct streaming)

### Routing

Xray-only (gRPC and REST); on a non-xray backend these raise `NodeAPIError(501)`.

- `list_routing_rules(timeout=None)`
- `get_balancer_info(tag, timeout=None)`
- `test_route(inbound_tag="", network="", target_ip="", target_domain="", target_port=0, protocol="", user="", attributes=None, field_selectors=None, publish_result=False, timeout=None)`
- `add_routing_rule(rule, should_reset=False, timeout=None)`
- `remove_routing_rule(rule_tag, timeout=None)`
- `override_balancer_target(balancer_tag, target, timeout=None)`

### Logging

- `stream_logs(max_queue_size=1000)` async context manager returning an `asyncio.Queue`
- `stream_connections(max_events_per_sec=0, summarize=False)` async generator of `ConnectionBatch`

### Maintenance

- `check_connectivity()` → `bool`
- `update_node()`
- `update_core(json)`
- `update_geofiles(json)`
- `hard_reset()`

## Error Handling

All transport and API errors are surfaced as `Bridge.NodeAPIError`:

```python
try:
    await node.get_backend_stats(timeout=5)
except Bridge.NodeAPIError as e:
    print(e.code, e.detail)
```

## Protobuf Access

For direct protobuf usage:

```python
from PasarGuardNodeBridge.common import service_pb2 as service
```

## Complete Minimal Example

```python
import asyncio
import PasarGuardNodeBridge as Bridge
from PasarGuardNodeBridge.common import service_pb2 as service


async def main():
    with open("certs/ssl_cert.pem", "r", encoding="utf-8") as f:
        server_ca = f.read()
    with open("config/xray.json", "r", encoding="utf-8") as f:
        config = f.read()

    node = Bridge.create_node(
        connection=Bridge.NodeType.grpc,
        address="127.0.0.1",
        port=2096,
        api_port=2097,
        server_ca=server_ca,
        api_key="d04d8680-942d-4365-992f-9f482275691d",
        name="example-node",
    )

    await node.start(config=config, backend_type=service.BackendType.XRAY, users=[])
    print(await node.get_system_stats())
    await node.stop()


asyncio.run(main())
```
