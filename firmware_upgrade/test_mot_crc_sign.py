"""
Tests that mot_crc_sign.py fails the build when the SHA-256 signature cannot be
written into the image (NGCT-3680).

Background: if the signature variable (_SystemSHA256, 32 bytes) sits so close to
the end of flash that the signature would run past it, update_crc() fails. The
script must then exit non-zero and must NOT write the output .mot, otherwise CI
could publish an image that is not correctly signed.

How the tests work: each test writes a tiny synthetic .mot (Motorola S-records)
and .map file into a temporary folder, runs mot_crc_sign.py as a subprocess
exactly like CI does (``mot_crc_sign.py <mot> <map> --out_mot <out>``), and
inspects the exit code, the output file and the printed text.

Run with: python -m unittest python_scripts/firmware_upgrade/test_mot_crc_sign.py
      or: python python_scripts/firmware_upgrade/test_mot_crc_sign.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mot_crc_sign.py")

# RX72M flash ends at 0xFFFFFFFF; a 32-byte signature at this address overruns it.
ADDRESS_OVERRUNNING_FLASH = 0xFFFFFFF0
# Well inside flash: the 32-byte signature fits comfortably.
ADDRESS_INSIDE_FLASH = 0xFFFF0000


def s_record(kind, address, data=b""):
    """Build one S-record line (S3 = data record, S7 = start address record)."""
    body = bytes([len(data) + 5]) + address.to_bytes(4, "big") + data
    checksum = (~sum(body)) & 0xFF
    return "S%s%s%02X" % (kind, body.hex().upper(), checksum)


def write_inputs(folder, signature_address, data_length):
    """Write a synthetic .mot with data at signature_address, and a matching .map.

    The .map has the layout find_sys_crc_address() expects: the variable name on
    one line, followed by a line whose first token is its hex address.
    """
    mot_path = os.path.join(folder, "in.mot")
    map_path = os.path.join(folder, "in.map")
    with open(mot_path, "w") as fh:
        fh.write(s_record("3", signature_address, bytes(data_length)) + "\n")
        fh.write(s_record("7", signature_address) + "\n")
    with open(map_path, "w") as fh:
        fh.write("_SystemSHA256\n")
        fh.write("%08x         20   data ,g         1\n" % signature_address)
    return mot_path, map_path


def run_sign(folder, signature_address, data_length):
    """Run mot_crc_sign.py on synthetic inputs; return (result, out_mot_path)."""
    mot_path, map_path = write_inputs(folder, signature_address, data_length)
    out_path = os.path.join(folder, "out.mot")
    result = subprocess.run(
        [sys.executable, SCRIPT, mot_path, map_path, "--out_mot", out_path],
        capture_output=True,
        text=True,
    )
    return result, out_path


class TestSignatureWriteFailure(unittest.TestCase):
    """Signature would run past the end of flash -> update_crc() fails."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        # 16 data bytes end exactly at the flash end, so loading the .mot is
        # valid; only writing the 32-byte signature overruns it.
        cls.result, cls.out_path = run_sign(
            cls.folder.name, ADDRESS_OVERRUNNING_FLASH, 16
        )

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    # S1 - the script must report failure to CI through a non-zero exit code.
    def test_s1_exit_code_is_non_zero(self):
        self.assertNotEqual(self.result.returncode, 0, self.result.stdout)

    # S2 - no (mis-signed) output image may be left behind for CI to package.
    def test_s2_output_mot_not_created(self):
        self.assertFalse(os.path.exists(self.out_path))

    # S3 - the existing diagnostic message is still printed, so logs stay readable.
    def test_s3_error_message_printed(self):
        self.assertIn("ERROR fail to update crc", self.result.stdout)


class TestHappyPath(unittest.TestCase):
    # S4 - regression guard: with the signature well inside flash, the script
    # still exits 0 and writes the output .mot.
    def test_s4_signature_inside_flash_succeeds(self):
        with tempfile.TemporaryDirectory() as folder:
            result, out_path = run_sign(folder, ADDRESS_INSIDE_FLASH, 32)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(os.path.exists(out_path))


if __name__ == "__main__":
    unittest.main()
