import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service_tool.digest_worker import DigestWorker


class HardwareWorkerTest(unittest.TestCase):
    def setUp(self):
        prefix = "service_hardware_worker_" + uuid.uuid4().hex
        self.worker = DigestWorker(".", handshake_path=prefix + ".machine",
                                   shared_handshake_path_override=prefix + ".shared")
        self.worker._session = 1
        self.worker._stream_type = "usb"
        self.worker._ready_session = 1

    def test_urgent_stop_precedes_queued_hardware(self):
        operation = lambda _cli: "hardware"
        stop = lambda _cli: "stop"
        self.assertTrue(self.worker.enqueue_hardware(1, operation))
        self.worker.enqueue("STOP_MOTOR", stop, urgent=True)
        self.assertEqual(self.worker._pop_command(), ("STOP_MOTOR", stop, None))
        self.assertEqual(self.worker._pop_command(), ("hardware", operation, 1))

    def test_disconnect_invalidates_session_and_drops_queued_operations(self):
        self.assertTrue(self.worker.enqueue_hardware(1, lambda _cli: "write"))
        self.worker.disconnect()
        self.assertFalse(self.worker.hardware_session_active(1))
        self.assertFalse(self.worker.enqueue_hardware(1, lambda _cli: "write"))
        self.assertIsNone(self.worker._pop_command())

    def test_tcp_cannot_enqueue_hardware(self):
        self.worker._stream_type = "tcp"
        self.assertFalse(self.worker.enqueue_hardware(1, lambda _cli: "write"))
        self.assertIsNone(self.worker._pop_command())


if __name__ == "__main__":
    unittest.main()
