"""
NIST SHA-256 test vectors for calc_sha_arr.
Validates that the Python SHA256 library used in mot_crc_sign produces
correct digests for known inputs.
Run with: python -m unittest python_scripts/firmware_upgrade/test_sha256_lib.py
      or: python python_scripts/firmware_upgrade/test_sha256_lib.py
"""
import hashlib
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from mot_crc_sign import calc_sha_arr  # noqa: E402

# NIST FIPS 180-4 SHA-256 test vectors
NIST_VECTORS = [
    (b"",
     "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
    (b"abc",
     "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    (b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
     "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"),
]


class TestCalcShaArrNistVectors(unittest.TestCase):
    def _check(self, message, expected_hex):
        m = hashlib.sha256()
        calc_sha_arr(message, m)
        self.assertEqual(m.hexdigest(), expected_hex)

    def test_nist_empty_string(self):
        self._check(*NIST_VECTORS[0])

    def test_nist_abc(self):
        self._check(*NIST_VECTORS[1])

    def test_nist_448bit_message(self):
        self._check(*NIST_VECTORS[2])

    def test_one_million_a(self):
        m = hashlib.sha256()
        chunk = b"a" * 1000
        for _ in range(1000):
            calc_sha_arr(chunk, m)
        self.assertEqual(m.hexdigest(),
                         "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0")


class TestCalcShaArrChunking(unittest.TestCase):
    def test_chunked_equals_one_shot(self):
        data = b"abcdefghij" * 100
        m_one = hashlib.sha256()
        calc_sha_arr(data, m_one)

        m_chunked = hashlib.sha256()
        for i in range(0, len(data), 64):
            calc_sha_arr(data[i:i + 64], m_chunked)

        self.assertEqual(m_one.digest(), m_chunked.digest())

    def test_different_inputs_different_digests(self):
        m1 = hashlib.sha256()
        m2 = hashlib.sha256()
        calc_sha_arr(b"hello", m1)
        calc_sha_arr(b"world", m2)
        self.assertNotEqual(m1.digest(), m2.digest())

    def test_numpy_array_input(self):
        data = np.array([0x61, 0x62, 0x63], dtype=np.uint8)  # "abc"
        m = hashlib.sha256()
        calc_sha_arr(data, m)
        self.assertEqual(m.hexdigest(),
                         "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")


if __name__ == "__main__":
    unittest.main()

