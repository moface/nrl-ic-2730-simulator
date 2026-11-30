"""DNS caching for NRL UDP connections and HTTP device queries."""
from concurrent.futures import Future
from functools import partial
from http.client import HTTPConnection, HTTPSConnection
import socket
import ssl
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPHandler, HTTPSHandler, build_opener


DNS_TTL = 600


class DNSResolver:
    def __init__(self):
        self.lock = Lock()
        self.entries = {}
        self.refreshed = {}

    def resolve(self, host, port, socket_type=socket.SOCK_STREAM, family=socket.AF_UNSPEC):
        key = (host, port, socket_type, family)
        now = monotonic()
        with self.lock:
            cached = self.entries.get(key)
            owner = cached is None or now >= cached[0]
            if owner:
                future = Future()
                self.entries[key] = (now + DNS_TTL, future)
            else:
                future = cached[1]
        if owner:
            try:
                future.set_result(socket.getaddrinfo(host, port, family=family, type=socket_type))
            except OSError as error:
                with self.lock:
                    self.entries[key] = (monotonic() + 3, future)
                future.set_exception(error)
        return future.result()

    def invalidate(self, host, port, socket_type=socket.SOCK_STREAM, family=socket.AF_UNSPEC):
        key = (host, port, socket_type, family)
        now = monotonic()
        with self.lock:
            if now - self.refreshed.get(key, float('-inf')) < 5:
                return
            self.refreshed[key] = now
            self.entries.pop(key, None)

    def connect(self, address, timeout, source_address=None):
        last_error = None
        for family, kind, protocol, _, target in self.resolve(*address):
            connection = socket.socket(family, kind, protocol)
            try:
                connection.settimeout(timeout)
                if source_address:
                    connection.bind(source_address)
                connection.connect(target)
                return connection
            except OSError as error:
                last_error = error
                connection.close()
        if last_error:
            raise last_error
        raise OSError('NRL status server has no usable address')


DNS_CACHE = DNSResolver()


class ResolvedHTTPConnection(HTTPConnection):
    def __init__(self, host, *, resolver, **options):
        super().__init__(host, **options)
        self._create_connection = resolver.connect


class NetworkHTTPHandler(HTTPHandler):
    def http_open(self, request):
        return self.do_open(partial(ResolvedHTTPConnection, resolver=DNS_CACHE), request)


class ResolvedHTTPSConnection(HTTPSConnection):
    def __init__(self, host, *, resolver, **options):
        super().__init__(host, **options)
        self._create_connection = resolver.connect


class NetworkHTTPSHandler(HTTPSHandler):
    def __init__(self, resolver):
        super().__init__(context=ssl.create_default_context())
        self.resolver = resolver

    def https_open(self, request):
        connection = partial(ResolvedHTTPSConnection, resolver=self.resolver)
        return self.do_open(connection, request, context=self._context)


class NetworkClient:
    def __init__(self):
        # Keep hostnames for TLS SNI, certificate validation, and the Host header.
        self.opener = build_opener(NetworkHTTPHandler(), NetworkHTTPSHandler(DNS_CACHE))

    def open(self, request, timeout=1):
        try:
            return self.opener.open(request, timeout=timeout)
        except HTTPError:
            raise
        except OSError:
            url = request.full_url if hasattr(request, 'full_url') else request
            parsed = urlsplit(url)
            if not parsed.hostname or parsed.scheme not in ('http', 'https'):
                raise
            DNS_CACHE.invalidate(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
            return self.opener.open(request, timeout=timeout)


NETWORK_CLIENT = NetworkClient()
