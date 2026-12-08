import unittest
from ctypes import c_int16, c_int, byref
from softhead.denoise import SpeexDenoise

class DelayedIdentity:
    def __init__(self): self.previous = [0]*160
    def speex_preprocess_run(self, state, samples):
        current = list(samples)
        samples[:] = self.previous
        self.previous = current

def fake():
    s = SpeexDenoise.__new__(SpeexDenoise)
    s.pending = bytearray(); s.output = bytearray()
    s.received = s.delivered = 0; s.discard = 160
    s.lib = DelayedIdentity(); s.state = None
    return s

class TailChecks(unittest.TestCase):
    def test_every_burst_length_is_lossless_with_overlap_and_no_added_silence(self):
        s = fake()
        for count in range(1, 25):
            frames = [bytes((i*11+j)%256 for j in range(100)) for i in range(count)]
            output = [x for frame in frames for x in s.push(frame)] + list(s.flush())
            self.assertEqual(b''.join(output), b''.join(frames))
            self.assertTrue(all(len(x)==100 for x in output))
            self.assertEqual(list(s.flush()), [])
            self.assertEqual((len(s.pending), len(s.output)), (0, 0))

    def test_a_single_short_beep_does_not_wait_for_the_next_burst(self):
        s = fake(); beep = bytes([0x85])*100
        self.assertEqual(list(s.push(beep)), [])
        self.assertEqual(list(s.flush()), [beep])
        quiet = bytes([0xd5])*100
        list(s.push(quiet)); self.assertEqual(list(s.flush()), [quiet])

    def test_native_speex_overlap_is_drained_and_initial_padding_is_removed(self):
        try: s = SpeexDenoise(0)
        except OSError: self.skipTest('native SpeexDSP unavailable')
        try:
            self.assertEqual(s.lib.speex_preprocess_ctl(s.state,0,byref(c_int(0))),0)
            source=bytes([0x85])+bytes([0xd5])*99
            output=b''.join(list(s.push(source))+list(s.flush()))
            self.assertEqual(len(output),100)
            # Bypass denoise: the impulse must be at the beginning, not delayed
            # until a later 100-byte packet or the next radio burst.
            from softhead.denoise import ALAW
            peak=max(range(len(output)),key=lambda i:abs(ALAW[output[i]]))
            self.assertEqual(peak,0)
            self.assertGreater(abs(ALAW[output[0]]),1000)
            self.assertEqual(list(s.flush()),[])
        finally:s.close()

if __name__ == '__main__': unittest.main()
