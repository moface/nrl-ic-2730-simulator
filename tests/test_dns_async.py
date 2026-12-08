from concurrent.futures import Future
from threading import Event
from unittest.mock import patch,Mock
import socket,time,unittest
from softhead.network import DNSResolver,DNS_WORKERS
from softhead.nrl_endpoint import NrlEndpoint,Identity
ANSWER=[(socket.AF_INET,socket.SOCK_DGRAM,17,'',('127.0.0.1',60050))]
class AsyncDnsTests(unittest.TestCase):
 def test_wait_is_bounded_and_invalidation_deduplicates_pending_lookup(self):
  r=DNSResolver();gate=Event();begun=Event();calls=[]
  def stuck(*args,**kw):calls.append(args);begun.set();gate.wait(3);return ANSWER
  with patch('softhead.network.socket.getaddrinfo',side_effect=stuck),patch('softhead.network.DNS_TIMEOUT',.03):
   try:
    before=time.monotonic()
    with self.assertRaises(TimeoutError):r.resolve('test.invalid',60050)
    self.assertLess(time.monotonic()-before,.2);self.assertTrue(begun.is_set())
    old=r.resolve_async('test.invalid',60050);r.invalidate('test.invalid',60050)
    self.assertIs(r.resolve_async('test.invalid',60050),old);self.assertEqual(len(calls),1)
   finally:gate.set();old.result(timeout=1)
 def test_stuck_lookup_worker_count_is_bounded(self):
  r=DNSResolver();gate=Event()
  with patch('softhead.network.socket.getaddrinfo',side_effect=lambda *a,**k:(gate.wait(3),ANSWER)[1]):
   fs=[]
   try:
    fs=[r.resolve_async(str(i)+'.invalid',60050) for i in range(DNS_WORKERS)]
    extra=r.resolve_async('overflow.invalid',60050)
    self.assertTrue(extra.done())
    with self.assertRaises(TimeoutError):extra.result()
   finally:
    gate.set()
    for f in fs:f.result(timeout=1)
 def test_pending_refresh_does_not_block_heartbeat(self):
  connection=Mock();pending=Future()
  with patch('softhead.nrl_endpoint.socket.socket',return_value=connection),patch('softhead.nrl_endpoint.DNS_CACHE.resolve',return_value=ANSWER):
   endpoint=NrlEndpoint(('test.invalid',60050),Identity('N0TEST',1));endpoint.last_dns_check=0
  with patch('softhead.nrl_endpoint.DNS_CACHE.resolve_async',return_value=pending),patch('softhead.nrl_endpoint.DNS_CACHE.invalidate'):
   before=time.monotonic();endpoint.heartbeat();self.assertLess(time.monotonic()-before,.1);connection.send.assert_called()
   self.assertEqual(endpoint.target,ANSWER[0][4]);pending.set_exception(socket.gaierror('test failure'))
   endpoint.heartbeat();self.assertEqual(endpoint.target,ANSWER[0][4]);self.assertIsNone(endpoint._dns_refresh)
 def test_completed_background_refresh_updates_target(self):
  connection=Mock();pending=Future();new=[(*ANSWER[0][:4],('127.0.0.2',60050))]
  with patch('softhead.nrl_endpoint.socket.socket',return_value=connection),patch('softhead.nrl_endpoint.DNS_CACHE.resolve',return_value=ANSWER):
   endpoint=NrlEndpoint(('test.invalid',60050),Identity('N0TEST',1));endpoint.last_dns_check=0
  with patch('softhead.nrl_endpoint.DNS_CACHE.resolve_async',return_value=pending),patch('softhead.nrl_endpoint.DNS_CACHE.invalidate'):
   endpoint.heartbeat();self.assertEqual(endpoint.target,ANSWER[0][4]);pending.set_result(new);endpoint.heartbeat()
   self.assertEqual(endpoint.target,new[0][4]);connection.connect.assert_called_with(new[0][4])
if __name__=='__main__':unittest.main()
