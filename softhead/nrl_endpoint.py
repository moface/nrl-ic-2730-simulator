"""NRL2 UDP transport for a provisioned soft-head identity."""
from dataclasses import dataclass, field
import re
import socket
import struct
import time

from .protocol import decode_packet
from .lcd import decode_patch
from .network import DNS_CACHE, DNS_TTL


@dataclass(frozen=True)
class Identity:
    callsign: str
    ssid: int
    model: int = 14
    password: bytes = field(default=b'', repr=False)

    def __post_init__(self):
        if not re.fullmatch(r'[A-Z0-9]{1,6}', self.callsign):
            raise ValueError('Invalid NRL callsign')
        if not 0 <= self.ssid <= 255 or not 1 <= self.model <= 255:
            raise ValueError('Invalid NRL SSID or device model')
        if not isinstance(self.password, bytes) or len(self.password) > 11:
            raise ValueError('NRL password must fit the 11-byte field')

    def packet(self, kind, payload=b'', status=0):
        header = bytearray(48)
        header[:4] = b'NRL2'
        struct.pack_into('>H', header, 4, len(header) + len(payload))
        header[9:9 + len(self.password)] = self.password
        header[20:22] = bytes((kind, status))
        callsign = self.callsign.encode('ascii')
        header[24:24 + len(callsign)] = callsign
        header[30:32] = bytes((self.ssid, self.model))
        return bytes(header) + payload


class NrlEndpoint:
    """Call heartbeat every two seconds from the bridge's event loop."""

    def __init__(self, address, identity, host_ssid=0):
        if identity.ssid == host_ssid:
            raise ValueError('Soft head and radio host must have distinct SSIDs')
        self.identity = identity
        self.host_ssid = host_ssid
        self.last_reply = None
        self.network_metrics = {'nrl': None, 'host': None}
        self._heartbeat_sent = self._host_probe_sent = None
        self._dns_refresh = None
        self.address = address
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            targets = DNS_CACHE.resolve(*address, socket_type=socket.SOCK_DGRAM, family=socket.AF_INET)
            if not targets:
                raise OSError('NRL server has no IPv4 address')
            self.target = targets[0][4]
            self.socket.connect(self.target)
            self.socket.settimeout(0.25)
            self.last_dns_check = time.monotonic()
        except BaseException:
            self.socket.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.socket.close()

    @property
    def online(self):
        return self.last_reply is not None and time.monotonic() - self.last_reply < 6

    def heartbeat(self, status=0):
        now = time.monotonic()
        interval = DNS_TTL if self.online else 6
        if self._dns_refresh is None and now - self.last_dns_check >= interval:
            self.last_dns_check = now
            if not self.online:
                DNS_CACHE.invalidate(*self.address, socket_type=socket.SOCK_DGRAM, family=socket.AF_INET)
            self._dns_refresh = DNS_CACHE.resolve_async(
                *self.address, socket_type=socket.SOCK_DGRAM, family=socket.AF_INET)
        # Keep sending heartbeats, processing releases and ticking the PTT lease
        # while DNS is pending. Only consume already-completed lookup results.
        if self._dns_refresh is not None and self._dns_refresh.done():
            refresh, self._dns_refresh = self._dns_refresh, None
            try:
                targets = refresh.result()
            except OSError:
                # Retain the working address and retry in about six seconds.
                self.last_dns_check = now - interval + 6
            else:
                if targets and targets[0][4] != self.target:
                    self.target = targets[0][4]
                    self.socket.connect(self.target)
                    self.last_reply = None
                    self.network_metrics = {'nrl': None, 'host': None}
                    self._heartbeat_sent = self._host_probe_sent = None
        self.send(2, status=status)
        self._heartbeat_sent = time.monotonic()

    def send(self, kind, payload=b'', status=0):
        try:
            self.socket.send(self.identity.packet(kind, payload, status))
            if kind == 6 and payload == bytes.fromhex('fef0fd'):
                self._host_probe_sent = time.monotonic()
        except OSError:
            DNS_CACHE.invalidate(*self.address, socket_type=socket.SOCK_DGRAM, family=socket.AF_INET)
            self.last_dns_check = 0
            raise

    def receive(self):
        try:
            raw = self.socket.recv(65535)
        except TimeoutError:
            return None
        try:
            packet = decode_packet(raw)
        except ValueError:
            return None
        if packet.callsign != self.identity.callsign:
            return None
        if packet.ssid == self.identity.ssid:
            if packet.kind in (2, 3):
                self.last_reply = time.monotonic()
                self._measure('nrl', self._heartbeat_sent, self.last_reply, 2)
                self._heartbeat_sent = None
            return None
        if packet.ssid != self.host_ssid or packet.model != 14:
            return None
        if packet.kind == 1 and len(packet.payload) == 100:
            return packet
        if packet.kind == 6 and packet.payload:
            if packet.payload == bytes.fromhex('fef1fd'):
                self._measure('host', self._host_probe_sent, time.monotonic(), 3.4)
                self._host_probe_sent = None
            return packet
        if packet.kind == 5 and not packet.payload:
            return packet
        return None

    def _measure(self, lane, sent, received, limit):
        # Observe existing request/reply pairs only; never send extra radio probes.
        if sent is not None and 0 <= received - sent < limit:
            self.network_metrics[lane] = {'ms': round((received - sent) * 1000, 1), 'at': time.time()}

    def send_control(self, payload):
        if not self.online:
            raise RuntimeError('NRL heartbeat reply missing or stale')
        frame = decode_patch(payload.hex(), 26)
        if frame is None or frame['kind'] != 'patch':
            raise ValueError('Expected an IC-2730 Type 6 state patch')
        if frame['offset'] + len(frame['data']) > 0x16:
            raise ValueError('PTT and accessory state require a separate session handler')
        self.socket.send(self.identity.packet(6, payload))
