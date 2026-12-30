"""AW LAN transport. No desktop routes, cookies, proxy, redirects or key-bearing URLs."""

import base64
from collections import OrderedDict
import ctypes
import errno
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import json
import os
import re
import secrets
import select
import socket
from socketserver import TCPServer
import struct
import threading
import time
import urllib.error
import urllib.request

import desk_access
import model_router


_RANGES = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
    )
)
MAX_PACKET = 14 * 1024 * 1024
HEADER = struct.Struct("!4sQ16s")
PAIR = "/peer/pair"
PUSH = "/peer/push"
POLL = re.compile(r"/peer/poll\?after=(0|[1-9][0-9]{0,14})&wait=([0-9]|1[0-9]|20)")
MEMBER = re.compile(r"M-[a-f0-9]{32}")
ROOM = re.compile(r"R-[a-f0-9]{32}")
KEY_FILE = "collab_keys.dpapi"
KEY_LIMIT = 256 * 1024
_KEYRING_ERROR = "本机协同密钥库无法读取，已暂停联网协同。请核对 Windows 账号、恢复备份或清理损坏的密钥库后重新配对。"
INVALID = "协同报文无效、重复或已过期，请核对配对关系和两台电脑的时钟。"
UNAVAILABLE = "暂时无法连接协同主机，请检查内网地址、端口和防火墙。"


def require(ok, reason=INVALID):
    if not ok:
        raise ValueError(reason)


def private_ipv4(value, *, allow_loopback=False):
    message = "只允许本机私有内网 IPv4 或链路本地地址。"
    require(type(value) is str, message)
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        raise ValueError(message) from None
    require(
        str(ip) == value
        and (
            any(
                ip in network and ip not in (network.network_address, network.broadcast_address)
                for network in _RANGES
            )
            or (allow_loopback is True and value == "127.0.0.1")
        ),
        message,
    )
    return value


def _adapters():
    """Enumerate the Windows IPv4 table locally, including secondary interfaces, without DNS."""
    if os.name != "nt":
        return [
            item[4][0]
            for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
        ]
    table = ctypes.WinDLL("iphlpapi").GetIpAddrTable
    table.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int)
    table.restype = ctypes.c_uint32
    size = ctypes.c_uint32()
    if table(None, ctypes.byref(size), 0) != 122 or not 4 <= size.value <= 1024 * 1024:
        return []
    buf = ctypes.create_string_buffer(size.value)
    if table(buf, ctypes.byref(size), 0):
        return []
    (count,) = struct.unpack_from("=I", buf)
    row = struct.Struct("=4sIIIIHH")  # MIB_IPADDRROW
    addresses = []
    for i in range(min(count, (len(buf) - 4) // row.size)):
        address, *_, flags = row.unpack_from(buf, 4 + i * row.size)
        if not flags & 0x48:  # disconnected / deleted
            addresses.append(socket.inet_ntoa(address))
    return addresses


if os.name == "nt":
    # Prefixes of IP_ADAPTER_UNICAST_ADDRESS and IP_ADAPTER_ADDRESSES.
    class _Unicast(ctypes.Structure):
        pass

    class _Adapter(ctypes.Structure):
        pass

    _Unicast._fields_ = [
        ("alignment", ctypes.c_uint64), ("next", ctypes.POINTER(_Unicast)),
        ("address", ctypes.c_void_p), ("length", ctypes.c_int),
    ]
    _Adapter._fields_ = [
        ("alignment", ctypes.c_uint64), ("next", ctypes.POINTER(_Adapter)),
        ("name", ctypes.c_void_p), ("unicast", ctypes.POINTER(_Unicast)),
        ("anycast", ctypes.c_void_p), ("multicast", ctypes.c_void_p),
        ("dns", ctypes.c_void_p), ("suffix", ctypes.c_void_p),
        ("description", ctypes.c_wchar_p), ("friendly", ctypes.c_wchar_p),
    ]


def _adapter_names():
    """Windows IPv4 -> (friendly name, description). Only _adapters grants bind eligibility."""
    if os.name != "nt":
        return {}
    query = ctypes.WinDLL("iphlpapi").GetAdaptersAddresses
    query.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
                      ctypes.POINTER(ctypes.c_uint32))
    query.restype = ctypes.c_uint32
    size = ctypes.c_uint32(15 * 1024)
    for _ in range(2):
        buf = ctypes.create_string_buffer(size.value)
        result = query(socket.AF_INET, 0x0E, None, buf, ctypes.byref(size))  # skip anycast, multicast, DNS
        if not result:
            break
        if result != 111 or not len(buf) < size.value <= 1024 * 1024:  # ERROR_BUFFER_OVERFLOW
            return {}
    else:
        return {}
    names = {}
    adapter = ctypes.cast(buf, ctypes.POINTER(_Adapter))
    while adapter:
        row = adapter.contents
        unicast = row.unicast
        while unicast:
            entry = unicast.contents
            if entry.address and entry.length >= 16:
                family, _, raw_ip = struct.unpack("=HH4s", ctypes.string_at(entry.address, 8))
                if family == socket.AF_INET:
                    names[socket.inet_ntoa(raw_ip)] = (row.friendly or "", row.description or "")
            unicast = entry.next
        adapter = row.next
    return names


def _preferred_lan(candidates):
    if len(candidates) < 2:
        return candidates[0] if candidates else None
    # UDP connect asks the OS for a source address without sending any data.
    for target in ("192.168.255.254", "10.255.255.254"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect((target, 9))
                address = probe.getsockname()[0]
                if address in candidates:
                    return address
        except OSError:
            continue
    return candidates[0]


def local_address_details(*, allow_loopback=False):
    if allow_loopback is True:
        return [dict(ip="127.0.0.1", label="本机回环 · 仅本机可用", kind="loopback", recommended=False)]
    values = set()
    try:
        for address in _adapters():
            try:
                values.add(private_ipv4(address))
            except ValueError:
                continue
    except OSError:
        pass
    if not values:
        return []
    try:
        names = _adapter_names()
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        names = {}
    kinds = {}
    for ip in sorted(values, key=ipaddress.IPv4Address):
        name = " ".join(names.get(ip, ()))
        if ip.startswith("169.254."):
            kinds[ip] = "link_local"
        elif re.search(r"Tailscale|ZeroTier|WireGuard|TAP[- ]Windows|\bTUN\d*\b|Tunnel|Wintun|VPN|"
                       r"Sangfor|EasyConnect|AnyConnect", name, re.I):
            kinds[ip] = "vpn"
        elif re.search(r"WSL|Hyper-V|vEthernet|VMware|VirtualBox|Docker|Loopback|Host[- ]Only|虚拟网卡", name, re.I):
            kinds[ip] = "virtual"
        else:
            kinds[ip] = "lan"
    # A host-only switch often owns .1. Do not demote the sole LAN or a known physical adapter.
    if any(kind == "lan" and not ip.endswith(".1") for ip, kind in kinds.items()):
        for ip, kind in kinds.items():
            if kind == "lan" and ip.endswith(".1") and not any(names.get(ip, ())):
                kinds[ip] = "virtual"
    best = _preferred_lan([ip for ip, kind in kinds.items() if kind == "lan"])
    labels = {"lan": "内网网卡", "vpn": "VPN / 隧道网卡 · 请确认同事可达",
              "virtual": "虚拟网卡 · 同事通常无法直连", "link_local": "链路本地 · 仅直连可用"}
    details = []
    for ip, kind in kinds.items():
        label = "推荐内网网卡" if ip == best else labels[kind]
        friendly = names.get(ip, ("", ""))[0]
        if friendly:
            label += " · " + friendly
        details.append(dict(ip=ip, label=label, kind=kind, recommended=ip == best))
    order = {"lan": 0, "vpn": 1, "virtual": 2, "link_local": 3}
    return sorted(details, key=lambda item: (not item["recommended"], order[item["kind"]]))


def local_addresses(*, allow_loopback=False):
    return [detail["ip"] for detail in local_address_details(allow_loopback=allow_loopback)]


def endpoint(ip, port, *, allow_loopback=False, bind=False):
    private_ipv4(ip, allow_loopback=allow_loopback)
    require(
        type(port) is int and (1 <= port <= 65535 or (bind and port == 0)),
        "端口须为 1～65535 的整数，建房可填 0 自动选择。",
    )
    require(port not in (18743, 18745, 18746, 8743), "请使用独立协同端口，避开本机管理端口。")
    return f"{ip}:{port}"


def parse_invite(code, *, allow_loopback=False):
    message = "配对码格式无效，请向主机索取新码。"
    require(type(code) is str and len(code) <= 180, message)
    found = re.fullmatch(r"AW12@([0-9.]{7,15}):([1-9][0-9]{0,4})/(R-[0-9a-f]{32})/([a-f0-9]{32})", code.strip())
    require(found, message)
    ip, port, room, token = found.groups()
    endpoint(ip, int(port), allow_loopback=allow_loopback)
    return ip, int(port), room, bytes.fromhex(token)


def handshake(token, room):
    require(type(token) is bytes and len(token) == 16 and ROOM.fullmatch(room))
    return hashlib.pbkdf2_hmac("sha256", token, b"aw.lan/pair/v1/" + room.encode(), 200_000, 32)


def wire(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def _xor(data, key, nonce, stamp):
    mask = hashlib.shake_256(key + nonce + struct.pack("!Q", stamp)).digest(len(data))
    return (int.from_bytes(mask, "little") ^ int.from_bytes(data, "little")).to_bytes(len(data), "little")


def _keys(secret, scope):
    require(type(secret) is bytes and len(secret) == 32)
    context = b"aw.lan/v1/" + scope.encode("ascii")
    return (hmac.digest(secret, b"enc/" + context, "sha256"), hmac.digest(secret, b"mac/" + context, "sha256"))


def seal(secret, scope, payload, *, now=None):
    """Context includes direction, room, member, request target and (for replies) request nonce."""
    enc, mac = _keys(secret, scope)
    nonce = secrets.token_bytes(16)
    stamp = int(time.time()) if now is None else now
    raw = wire(payload)
    require(len(raw) + HEADER.size + 32 <= MAX_PACKET, "单次协同材料过大，请缩小范围。")
    packet = HEADER.pack(b"AW12", stamp, nonce) + _xor(raw, enc, nonce, stamp)
    return packet + hmac.digest(mac, packet, "sha256")


class Nonces:
    def __init__(self):
        self.seen = OrderedDict()
        self.swept = None
        self.lock = threading.Lock()

    def __call__(self, nonce, stamp, now):
        with self.lock:
            # Timestamps are whole seconds. Sweep once per second even in a burst.
            if self.swept != now:
                for key in [k for k, end in self.seen.items() if end < now]:
                    del self.seen[key]
                self.swept = now
            require(nonce not in self.seen)
            if len(self.seen) >= 16384:
                self.seen.popitem(last=False)
            self.seen[nonce] = stamp + 120


def unseal(secret, scope, packet, remember, *, now=None):
    require(type(packet) is bytes and HEADER.size + 32 < len(packet) <= MAX_PACKET)
    enc, mac = _keys(secret, scope)
    require(hmac.compare_digest(packet[-32:], hmac.digest(mac, packet[:-32], "sha256")))
    magic, stamp, nonce = HEADER.unpack_from(packet)
    now = int(time.time()) if now is None else now
    require(magic == b"AW12" and abs(stamp - now) <= 120)
    remember(nonce, stamp, now)
    try:
        payload = json.loads(
            _xor(packet[HEADER.size : -32], enc, nonce, stamp).decode(), object_pairs_hook=_unique
        )
        require(type(payload) is dict)
        return payload
    except (ValueError, RecursionError):
        raise ValueError(INVALID) from None


def reply_scope(scope, packet):
    return "response/" + scope + "/" + HEADER.unpack_from(packet)[2].hex()


class KeyringUnavailable(ValueError):
    """Failure of the local key store must stop peer traffic, not desktop-only work."""


class Keyring:
    """Only the DPAPI blob is ever written. Reuse the core's link-safe, fsynced atomic replacement."""

    def __init__(self, files):
        self.files = files
        self.cache = None
        self._cached_stamp = None
        self.lock = threading.RLock()

    def _stamp(self):
        root = getattr(self.files, "root", None)
        if root is None:
            return None
        info = model_router._check_path(root / KEY_FILE, check_size=False)
        if info is not None:
            return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

    @staticmethod
    def _decode(raw):
        data = json.loads(desk_access._user_data(raw, decrypt=True, limit=KEY_LIMIT), object_pairs_hook=_unique)
        require(type(data) is dict and data.get("schema") == "aw.lan.keys.v1")
        peers = data.get("peers")
        require(isinstance(peers, dict))
        require(all(type(v) is str and re.fullmatch(r"[0-9a-fA-F]{64}", v) for v in peers.values()))
        return {k: bytes.fromhex(v) for k, v in peers.items()}

    def _keys(self):
        # A restored or damaged file must invalidate even a warm (including empty) snapshot.
        with self.lock:
            try:
                stamp = self._stamp()
                if self.cache is not None and self._cached_stamp == stamp:
                    return self.cache
                raw = self.files._read(KEY_FILE)
                self.cache = {} if raw is None else self._decode(raw)
                self._cached_stamp = stamp
                return self.cache
            except (OSError, ValueError, TypeError, RecursionError):
                self.cache = None
                raise KeyringUnavailable(_KEYRING_ERROR) from None

    def require_available(self):
        self._keys()

    @property
    def keyring_error(self):
        try:
            self.require_available()
        except KeyringUnavailable:
            return _KEYRING_ERROR
        return ""

    def clear_corrupt(self):
        """Only discard an unreadable blob on explicit recovery. Never delete on an I/O error."""
        with self.lock:
            self.cache = None
            stamp = self._stamp()
            if stamp is None:
                return False
            if stamp[-1] <= KEY_LIMIT:
                raw = self.files._read(KEY_FILE)
                if raw is None:
                    return False
                try:
                    self._decode(raw)
                except (ValueError, RecursionError):
                    pass
                else:
                    raise ValueError("协同密钥库可正常读取，无需清理。")
            require(stamp == self._stamp(), "协同密钥库已变化，请重新核对。")
            self.files._write(KEY_FILE, None)
            return True

    def contains_key(self, raw, *, allow_unreadable=False):
        try:
            keys = self._keys()
        except KeyringUnavailable:
            if allow_unreadable:
                return False
            raise
        if not keys or len(raw) < 64:
            return False
        raw = raw.lower()
        return any(secret.hex().encode() in raw for secret in keys.values())

    def get(self, room, member):
        key = self._keys().get(room + "/" + member)
        require(key)
        return key

    def known(self, room, member):
        return room + "/" + member in self._keys()

    def put(self, room, member, key):
        with self.lock:
            peers = self._keys().copy()
            name = room + "/" + member
            if key is None:
                peers.pop(name, None)
            else:
                require(type(key) is bytes and len(key) == 32)
                peers[name] = key
            raw = wire(dict(schema="aw.lan.keys.v1", peers={k: v.hex() for k, v in peers.items()}))
            self.files._write(KEY_FILE, desk_access._user_data(raw, decrypt=False, limit=KEY_LIMIT))
            self.cache = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError(UNAVAILABLE)


def _remaining(deadline, client=None):
    left = deadline - time.monotonic()
    if left <= 0 or (client is not None and client.closed):
        raise TimeoutError(UNAVAILABLE)
    return left


class _DeadlineReader(io.RawIOBase):
    """Enforce a single deadline below BufferedReader, including HTTP lines and body."""

    def __init__(self, stream, sock, deadline, client=None):
        self.raw = stream.detach()
        self.sock, self.deadline, self.client = sock, deadline, client

    def readable(self):
        return True

    def readinto(self, buffer):
        # Winsock shutdown alone need not wake a blocked file object's recv.
        while self.client is not None:
            if select.select([self.sock], [], [], min(0.1, _remaining(self.deadline, self.client)))[0]:
                break
        self.sock.settimeout(_remaining(self.deadline, self.client))
        return self.raw.readinto(buffer)

    def close(self):
        self.raw.close()
        super().close()


class _Direct(urllib.request.HTTPHandler):
    """Keep both connection setup and long polls interruptible from Client.close()."""

    def __init__(self, client):
        super().__init__()
        self.client = client

    def http_open(self, req):
        client = self.client
        deadline = time.monotonic() + req.timeout

        class Response(http.client.HTTPResponse):
            def __init__(self, sock, *args, **kwargs):
                super().__init__(sock, *args, **kwargs)
                self.fp = io.BufferedReader(_DeadlineReader(self.fp, sock, deadline, client))

        class Connection(http.client.HTTPConnection):
            response_class = Response

            def connect(self):
                # endpoint() already verified the numeric IPv4. Register the socket
                # before connecting so a stalled handshake can also be cancelled.
                self.sock = sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                with client.lock:
                    if client.closed:
                        raise OSError(UNAVAILABLE)
                    client.socket = sock
                sock.setblocking(False)
                error = sock.connect_ex((self.host, self.port))
                while error in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EINTR):
                    timeout = min(0.1, _remaining(deadline, client))
                    _, ready, failed = select.select([], [sock], [sock], timeout)
                    if ready or failed:
                        error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if error:
                    raise OSError(error, UNAVAILABLE)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            def send(self, data):
                # HTTPConnection sends headers and packet separately. Each sendall
                # shares the deadline with the connect and subsequent response.
                if self.sock is None:
                    self.connect()
                self.sock.settimeout(_remaining(deadline, client))
                super().send(data)

        return self.do_open(Connection, req)


class Client:
    """One independent outbound lane per poll or push worker."""

    def __init__(self, ip, port, room, member, secret, *, allow_loopback=False):
        self.host = endpoint(ip, port, allow_loopback=allow_loopback)
        require(ROOM.fullmatch(room) and MEMBER.fullmatch(member))
        self.room, self.member, self.secret = room, member, secret
        self.lock = threading.Lock()
        self.socket = None
        self.closed = False
        self.replies = Nonces()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _Direct(self))

    def close(self):
        with self.lock:
            self.closed = True
            if self.socket:
                try:
                    self.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def send(self, path, obj):
        poll = POLL.fullmatch(path)
        require(not self.closed and (path in (PAIR, PUSH) or poll))
        scope = self.room + "/" + self.member + path
        packet = seal(self.secret, scope, obj)
        headers = {
            "X-AW-Room": self.room,
            "X-AW-Member": self.member,
            "Content-Type": "application/octet-stream",
        }
        if poll:
            headers["X-AW-Packet"] = base64.b64encode(packet).decode("ascii")
        request = urllib.request.Request("http://" + self.host + path, None if poll else packet, headers)
        try:
            with self.opener.open(request, timeout=26 if poll else 6) as response:
                raw = response.read(MAX_PACKET + 1)
            return unseal(self.secret, reply_scope(scope, packet), raw, self.replies)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ValueError(INVALID) from None
        except (OSError, http.client.HTTPException):
            raise ValueError(UNAVAILABLE) from None
        finally:
            with self.lock:
                self.socket = None


class _PeerHTTP(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.deadline = time.monotonic() + self.timeout
        self.rfile = io.BufferedReader(_DeadlineReader(self.rfile, self.connection, self.deadline))

    def send_error(self, code, *args, **kwargs):
        self._write(code, b"")

    def _write(self, status, raw):
        self.connection.settimeout(self.timeout)
        self.send_response_only(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if raw:
            self.wfile.write(raw)

    def _request(self):
        poll = POLL.fullmatch(self.path)
        if not ((self.command == "GET" and poll) or (self.command == "POST" and self.path in (PAIR, PUSH))):
            return self._write(404, b"")
        try:
            private_ipv4(self.client_address[0], allow_loopback=self.server.allow_loopback)
            require(
                self.headers.get_all("Host") == [self.server.host]
                and "Origin" not in self.headers
                and "Transfer-Encoding" not in self.headers
            )
            (room,) = self.headers.get_all("X-AW-Room", [])
            (member,) = self.headers.get_all("X-AW-Member", [])
            require(ROOM.fullmatch(room) and MEMBER.fullmatch(member))
            if poll:
                (token,) = self.headers.get_all("X-AW-Packet", [])
                require(len(token) < 1024 and "Content-Length" not in self.headers)
                packet = base64.b64decode(token, validate=True)
            else:
                (length,) = self.headers.get_all("Content-Length", [])
                require(length.isdecimal() and 0 < int(length) <= (4096 if self.path == PAIR else MAX_PACKET))
                packet = self.rfile.read(int(length))
                require(len(packet) == int(length))
            _remaining(self.deadline)
            result = self.server.receive(room, member, self.path, packet)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError, OSError):
            return self._write(403, b"")
        self._write(200, result)

    do_GET = do_POST = _request


class PeerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 24

    def __init__(self, ip, port, receive, *, allow_loopback=False):
        endpoint(ip, port, allow_loopback=allow_loopback, bind=True)
        require(ip in local_addresses(allow_loopback=allow_loopback), "请选择本机当前可用的内网地址。")
        self.allow_loopback = allow_loopback
        self.receive = receive
        self.lanes = threading.BoundedSemaphore(32)
        super().__init__((ip, port), _PeerHTTP)
        self.host = f"{ip}:{self.server_port}"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer would query reverse DNS for its server_name.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def process_request(self, request, client_address):
        if not self.lanes.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.lanes.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.lanes.release()

    def handle_error(self, request, client_address):
        # Never print an untrusted packet, traceback or session metadata.
        pass
