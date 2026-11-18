import unittest

from softhead.recording import receive_frequencies


class FrequencyAttributionTests(unittest.TestCase):
    def test_selects_busy_band_and_preserves_fine_suffix(self):
        cells = [0] * 32
        cells[3:13] = b'1451O62   '
        cells[17:27] = b'43831OO   '
        cells[0x0e] = 0x80
        cells[0x1d] = 0x40
        self.assertEqual(receive_frequencies(cells), ('438.310',))
        cells[0x1d] = 0
        cells[0x0f] = 0x40
        self.assertEqual(receive_frequencies(cells), ('145.10625',))
        cells[0x1d] = 0x40
        self.assertEqual(receive_frequencies(cells), ('145.10625', '438.310'))
        cells[17:27] = cells[3:13]
        self.assertEqual(receive_frequencies(cells), ('145.10625',))
        cells[0x0e] |= 0x40
        self.assertEqual(receive_frequencies(cells), ())

    def test_scan_label_and_missing_busy_are_unattributed(self):
        cells = [0] * 32
        cells[3:13] = b'HAM    P01'
        cells[0x0f] = 0x40
        self.assertEqual(receive_frequencies(cells), ())
        cells[3:13] = b'145500 P02'
        cells[0x0f] = 0
        self.assertEqual(receive_frequencies(cells), ())
