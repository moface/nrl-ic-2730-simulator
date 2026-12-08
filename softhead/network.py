"""DNS caching for NRL UDP connections and HTTP device queries."""
from concurrent.futures import Future
from functools import partial
from http.client import HTTPConnection, HTTPSConnection
import socket
import ssl
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPHandler, HTTPSHandler, build_opener


DNS_TTL = 600
DNS_TIMEOUT = 1.0
DNS_WORKERS = 4


class DNSResolver:
    def __init__(self):
        self.lock = Lock()
        self.entries = {}
        self.refreshed = {}
        self.workers = BoundedSemaphore(DNS_WORKERS)

    def resolve_async(self, host, port, socket_type=socket.SOCK_STREAM, family=socket.AF_UNSPEC):
        """Return one shared background lookup; never block a radio event loop."""
        key = (host, port, socket_type, family)
        now = monotonic()
        with self.lock:
            cached = self.entries.get(key)
            # A timed-out caller must not spawn another stuck system resolver.
            if cached and (now < cached[0] or not cached[1].done()):
                return cached[1]
            future = Future()
            self.entries[key] = (now + DNS_TTL, future)
            if not self.workers.acquire(blocking=False):
                self.entries[key] = (now + 3, future)
                future.set_exception(TimeoutError('DNS lookup capacity exhausted'))
                return future

        def lookup():
            try:
                future.set_result(socket.getaddrinfo(host, port, family=family, type=socket_type))
            except Exception as error:
                with self.lock:
                    if self.entries.get(key, (None, None))[1] is future:
                        self.entries[key] = (monotonic() + 3, future)
                future.set_exception(error)
            finally:
                self.workers.release()

        try:
            # Daemon threads do not prevent shutdown if the OS resolver stalls.
            Thread(target=lookup, name='softhead-dns', daemon=True).start()
        except Exception as error:
            self.workers.release()
            with self.lock:
                self.entries[key] = (now + 3, future)
            future.set_exception(error)
        return future

    def resolve(self, host, port, socket_type=socket.SOCK_STREAM, family=socket.AF_UNSPEC):
        return self.resolve_async(host, port, socket_type, family).result(timeout=DNS_TIMEOUT)

    def invalidate(self, host, port, socket_type=socket.SOCK_STREAM, family=socket.AF_UNSPEC):
        key = (host, port, socket_type, family)
        now = monotonic()
        with self.lock:
            if now - self.refreshed.get(key, float('-inf')) < 5:
                return
            self.refreshed[key] = now
            cached = self.entries.get(key)
            if not cached or cached[1].done():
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
