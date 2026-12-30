from http import HTTPStatus
from ipaddress import ip_address

from grpclib.const import Status

from PasarGuardNodeBridge.common.service_pb2 import (
    AnyTLS,
    CoreLimits,
    Hysteria,
    Masque,
    Mtproto,
    Naive,
    Proxy,
    Shadowsocks,
    Trojan,
    Tuic,
    User,
    UserLimits,
    Vless,
    Vmess,
    Vpn,
    Wireguard,
)


def create_user(email: str, proxies: Proxy, inbounds: list[str], limits: UserLimits | None = None) -> User:
    return User(email=email, proxies=proxies, inbounds=inbounds, limits=limits)


def create_limits(
    devices: int | None = None,
    ips: int | None = None,
    speed: int | None = None,
    disconnect: int | None = None,
    xray: CoreLimits | None = None,
    singbox: CoreLimits | None = None,
    vpn: CoreLimits | None = None,
) -> UserLimits:
    """What a user may use at the same time on a node.

    ``None`` leaves the core's default and ``0`` is unlimited. ``speed`` is in kbit/s, for each direction.
    ``xray``, ``singbox`` and ``vpn`` hold what differs on that kind of core. A new number in ``disconnect``
    closes the user's open connections once.
    """
    return UserLimits(
        devices=devices, ips=ips, speed=speed, disconnect=disconnect or 0, xray=xray, singbox=singbox, vpn=vpn
    )


def create_proxy(
    vmess_id: str | None = None,
    vless_id: str | None = None,
    vless_flow: str | None = None,
    trojan_password: str | None = None,
    shadowsocks_password: str | None = None,
    wireguard_public_key: str | None = None,
    wireguard_peer_ips: list[str] | None = None,
    hysteria_auth: str | None = None,
    masque_pass: str | None = None,
    mtproto_secret: str | None = None,
    mtproto_user_ad_tag: str | None = None,
    mtproto_max_tcp_conns: int | None = None,
    mtproto_max_unique_ips: int | None = None,
    tuic_uuid: str | None = None,
    tuic_password: str | None = None,
    anytls_password: str | None = None,
    naive_username: str | None = None,
    naive_password: str | None = None,
    vpn_password: str | None = None,
) -> Proxy:
    if wireguard_peer_ips is None:
        wireguard_peer_ips = []

    # Only users with a non-blank secret get proxies.mtproto: the node skips an MTProto user without a valid one,
    # and every other user keeps the exact wire bytes it had before this field existed.
    mtproto = None
    if mtproto_secret and mtproto_secret.strip():
        mtproto = Mtproto(
            secret=mtproto_secret,
            user_ad_tag=mtproto_user_ad_tag,
            max_tcp_conns=mtproto_max_tcp_conns or 0,
            max_unique_ips=mtproto_max_unique_ips or 0,
        )

    return Proxy(
        vmess=Vmess(id=vmess_id),
        vless=Vless(id=vless_id, flow=vless_flow),
        trojan=Trojan(password=trojan_password),
        shadowsocks=Shadowsocks(password=shadowsocks_password),
        wireguard=Wireguard(public_key=wireguard_public_key, peer_ips=wireguard_peer_ips),
        hysteria=Hysteria(auth=hysteria_auth),
        masque=Masque(**{"pass": masque_pass}),
        mtproto=mtproto,
        # Like MTProto, these are left out of users that do not have them.
        tuic=Tuic(uuid=tuic_uuid, password=tuic_password) if tuic_uuid and tuic_password else None,
        anytls=AnyTLS(password=anytls_password) if anytls_password else None,
        naive=Naive(username=naive_username, password=naive_password) if naive_username and naive_password else None,
        vpn=Vpn(password=vpn_password) if vpn_password else None,
    )


def grpc_to_http_status(grpc_status: Status) -> int:
    """Map gRPC status codes to HTTP status codes."""
    mapping = {
        Status.OK: HTTPStatus.OK.value,
        Status.CANCELLED: 499,
        Status.UNKNOWN: HTTPStatus.INTERNAL_SERVER_ERROR.value,
        Status.INVALID_ARGUMENT: HTTPStatus.BAD_REQUEST.value,
        Status.DEADLINE_EXCEEDED: HTTPStatus.GATEWAY_TIMEOUT.value,
        Status.NOT_FOUND: HTTPStatus.NOT_FOUND.value,
        Status.ALREADY_EXISTS: HTTPStatus.CONFLICT.value,
        Status.PERMISSION_DENIED: HTTPStatus.FORBIDDEN.value,
        Status.UNAUTHENTICATED: HTTPStatus.UNAUTHORIZED.value,
        Status.RESOURCE_EXHAUSTED: HTTPStatus.TOO_MANY_REQUESTS.value,
        Status.FAILED_PRECONDITION: HTTPStatus.PRECONDITION_FAILED.value,
        Status.ABORTED: HTTPStatus.CONFLICT.value,
        Status.OUT_OF_RANGE: HTTPStatus.BAD_REQUEST.value,
        Status.UNIMPLEMENTED: HTTPStatus.NOT_IMPLEMENTED.value,
        Status.INTERNAL: HTTPStatus.INTERNAL_SERVER_ERROR.value,
        Status.UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE.value,
        Status.DATA_LOSS: HTTPStatus.INTERNAL_SERVER_ERROR.value,
    }
    return mapping.get(grpc_status, HTTPStatus.INTERNAL_SERVER_ERROR.value)


def normalize_host(address: str) -> str:
    """
    Normalize a host/address string for socket connections by stripping
    whitespace, schemes, paths, surrounding brackets, and ports.
    """
    raw = address.strip()
    if not raw:
        return ""

    # Drop scheme if provided
    if "://" in raw:
        raw = raw.split("://", 1)[1]

    # Normalize slashes and remove path/query/fragment
    raw = raw.lstrip("/")
    for sep in ("#", "?"):
        if sep in raw:
            raw = raw.split(sep, 1)[0]
    if "/" in raw:
        raw = raw.split("/", 1)[0]

    # Drop optional credentials (user:pass@host)
    if "@" in raw:
        raw = raw.rsplit("@", 1)[1]

    host = raw

    # Bracketed IPv6 literal
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            host = host[1:end]
        else:
            host = host[1:]

    # Pure IP literal
    try:
        parsed_ip = ip_address(host)
        return parsed_ip.compressed
    except ValueError:
        pass

    # IPv6 literal with inline port but without brackets
    if host.count(":") >= 2:
        maybe_host, maybe_port = host.rsplit(":", 1)
        if maybe_port.isdigit():
            try:
                parsed_ip = ip_address(maybe_host)
                return parsed_ip.compressed
            except ValueError:
                pass
        # Looks IPv6-like; return as-is without trying to strip further
        return host

    # Hostname/IPv4 with port (single colon)
    if ":" in host:
        maybe_host, maybe_port = host.rsplit(":", 1)
        if maybe_port.isdigit():
            host = maybe_host

    return host


def format_host_for_url(address: str) -> str:
    """
    Format a host/address for inclusion in an HTTP URL.

    - IPv6 addresses are wrapped in brackets.
    - Hosts with multiple colons (IPv6-like) are bracketed to avoid port confusion.
    - IPv4/hostnames are returned unchanged (after normalization).
    """
    host = normalize_host(address)
    if not host:
        return ""
    try:
        parsed = ip_address(host)
        if parsed.version == 6:
            return f"[{parsed.compressed}]"
        return parsed.compressed
    except ValueError:
        # If it looks like an IPv6 literal (multiple colons) but ipaddress failed,
        # still bracket it so URL parsing won't treat parts as a port.
        if host.count(":") >= 2:
            return f"[{host}]"
        return host
