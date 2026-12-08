from concurrent.futures import ThreadPoolExecutor, Future
import socket
import time
import unittest
from unittest.mock import patch

from softhead.network import DNSResolver, NetworkClient


class DNSResolverTests(unittest.TestCase):
    def test_concurrent_queries_resolve_same_host_once(self):
        calls = []
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.0.2.1', 443))]

        def resolve(*args, **options):
            calls.append(args)
            time.sleep(.03)
            return answer

        resolver = DNSResolver()
        with patch('softhead.network.socket.getaddrinfo', side_effect=resolve):
            with ThreadPoolExecutor(max_workers=17) as pool:
                results = list(pool.map(lambda _: resolver.resolve('nrl.example.org', 443), range(17)))
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(value == answer for value in results))

    def test_dns_expiry_resolves_again(self):
        resolver = DNSResolver()
        with patch('softhead.network.monotonic', side_effect=[0, 10, 601]):
            with patch('softhead.network.socket.getaddrinfo', return_value=[]) as lookup:
                resolver.resolve('nrl.example.org', 443)
                resolver.resolve('nrl.example.org', 443)
                resolver.resolve('nrl.example.org', 443)
        self.assertEqual(lookup.call_count, 2)

    def test_resolver_preserves_failure_without_waiting_forever(self):
        resolver = DNSResolver()
        with patch('softhead.network.socket.getaddrinfo', side_effect=socket.gaierror('unavailable')) as lookup:
            for _ in range(2):
                with self.assertRaises(socket.gaierror):
                    resolver.resolve('nrl.example.org', 443)
        self.assertEqual(lookup.call_count, 1)

    def test_tls_still_verifies_certificates_and_hostname(self):
        import ssl
        from softhead.network import NetworkHTTPSHandler
        handler = next(item for item in NetworkClient().opener.handlers if isinstance(item, NetworkHTTPSHandler))
        self.assertTrue(handler._context.check_hostname)
        self.assertEqual(handler._context.verify_mode, ssl.CERT_REQUIRED)


class NetworkRetryTests(unittest.TestCase):
    def test_http_failure_refreshes_dns_and_retries_once(self):
        from urllib.error import URLError
        from softhead.network import NetworkClient
        client = NetworkClient()
        response = object()
        with patch.object(client.opener, 'open', side_effect=[URLError('unreachable'), response]) as opened:
            with patch('softhead.network.DNS_CACHE.invalidate') as refresh:
                self.assertIs(client.open('https://nrl.example.org/device/get'), response)
        self.assertEqual(opened.call_count, 2)
        refresh.assert_called_once_with('nrl.example.org', 443)

    def test_http_status_error_does_not_trigger_dns_retry(self):
        from urllib.error import HTTPError
        from softhead.network import NetworkClient
        client = NetworkClient()
        error = HTTPError('https://nrl.example.org', 403, 'Forbidden', {}, None)
        self.addCleanup(error.close)
        with patch.object(client.opener, 'open', side_effect=error) as opened:
            with patch('softhead.network.DNS_CACHE.invalidate') as refresh:
                with self.assertRaises(HTTPError):
                    client.open('https://nrl.example.org/device/get')
        self.assertEqual(opened.call_count, 1)
        refresh.assert_not_called()

    def test_udp_missing_heartbeat_refreshes_target(self):
        from unittest.mock import Mock
        from softhead.nrl_endpoint import Identity, NrlEndpoint
        old = [(socket.AF_INET, socket.SOCK_DGRAM, 17, '', ('192.0.2.1', 60050))]
        new = [(socket.AF_INET, socket.SOCK_DGRAM, 17, '', ('192.0.2.2', 60050))]
        connection = Mock()
        completed = Future(); completed.set_result(new)
        with patch('softhead.nrl_endpoint.socket.socket', return_value=connection):
            with patch('softhead.nrl_endpoint.DNS_CACHE.resolve', return_value=old), patch('softhead.nrl_endpoint.DNS_CACHE.resolve_async', return_value=completed):
                with patch('softhead.nrl_endpoint.DNS_CACHE.invalidate') as refresh:
                    with patch('softhead.nrl_endpoint.time.monotonic', return_value=0):
                        endpoint = NrlEndpoint(('nrl.example.org', 60050), Identity('N0TEST', 1))
                    with patch('softhead.nrl_endpoint.time.monotonic', return_value=7):
                        endpoint.heartbeat()
        self.assertEqual(connection.connect.call_args_list[0].args, (old[0][4],))
        self.assertEqual(connection.connect.call_args_list[1].args, (new[0][4],))
        refresh.assert_called_once_with('nrl.example.org', 60050, socket_type=socket.SOCK_DGRAM, family=socket.AF_INET)
