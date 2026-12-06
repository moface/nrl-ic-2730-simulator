import socket
import unittest

from softhead.nrl_endpoint import Identity, NrlEndpoint
from softhead.protocol import decode_packet


class EndpointTests(unittest.TestCase):
    def test_heartbeat_and_bidirectional_udp(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind(('127.0.0.1', 0))
            server.settimeout(1)
            identity = Identity('N0TEST', 101, password=b'test')
            host = Identity('N0TEST', 0)
            with NrlEndpoint(server.getsockname(), identity) as client:
                frame = bytes.fromhex('fe0f08fd')
                with self.assertRaises(RuntimeError):
                    client.send_control(frame)
                client.heartbeat()
                raw, address = server.recvfrom(2048)
                self.assertEqual(decode_packet(raw).kind, 2)
                self.assertEqual(raw[9:20], b'test' + bytes(7))
                server.sendto(identity.packet(3), address)
                self.assertIsNone(client.receive())
                self.assertTrue(client.online)
                client.send_control(frame)
                self.assertEqual(decode_packet(server.recv(2048)).payload, frame)
                for kind, data in ((1, bytes(100)), (6, frame), (5, b'')):
                    server.sendto(host.packet(kind, data), address)
                    packet = client.receive()
                    self.assertEqual((packet.kind, packet.payload), (kind, data))
                server.sendto(Identity('N0TEST', 1).packet(6, frame), address)
                self.assertIsNone(client.receive())
                with self.assertRaises(ValueError):
                    client.send_control(bytes.fromhex('fe16140000fd'))

    def test_network_metrics_observe_only_existing_heartbeat_and_host_handshake(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind(('127.0.0.1', 0))
            server.settimeout(1)
            identity, host = Identity('N0TEST', 101), Identity('N0TEST', 0)
            with NrlEndpoint(server.getsockname(), identity) as client:
                client.heartbeat()
                raw, address = server.recvfrom(2048)
                server.sendto(identity.packet(3), address)
                client.receive()
                self.assertIsNotNone(client.network_metrics['nrl'])
                server.sendto(host.packet(6, bytes.fromhex('fef1fd')), address)
                client.receive()
                self.assertIsNone(client.network_metrics['host'])
                client.send(6, bytes.fromhex('fef0fd'))
                self.assertEqual(decode_packet(server.recv(2048)).payload, bytes.fromhex('fef0fd'))
                server.sendto(host.packet(6, bytes.fromhex('fef1fd')), address)
                client.receive()
                sample = client.network_metrics['host']
                self.assertGreaterEqual(sample['ms'], 0)
                server.sendto(host.packet(6, bytes.fromhex('fef1fd')), address)
                client.receive()
                self.assertIs(client.network_metrics['host'], sample)
                # Metering itself produces no new UDP packets.
                server.settimeout(.02)
                with self.assertRaises(TimeoutError):
                    server.recv(2048)
