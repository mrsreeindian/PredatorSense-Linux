"""Read-only live host hardware verification (no writes, skips cleanly if no DMI)."""

from __future__ import annotations

import os
import unittest

from predatorsense.client import BackendClient


class LiveHostReadOnlyTests(unittest.TestCase):
    @unittest.skipUnless(os.path.exists("/sys/class/dmi/id/product_name"), "No host DMI sysfs")
    def test_real_host_analyze_and_status_readonly(self) -> None:
        client = BackendClient(prefer_daemon=False)
        report = client.analyze_hardware()
        ident = report["identity"]
        self.assertTrue(ident.get("product_name"))
        self.assertIn(ident.get("series"), ("predator", "triton", "nitro", "unknown"))

        status = client.get_status()
        self.assertEqual(status["transport"], "direct")
        self.assertIn(status["dgpu_status"], ("suspended", "active", "unavailable", "unknown"))
        # Verify suspended dGPU never lies with 0°C
        if status["dgpu_status"] == "suspended":
            self.assertIsNone(status["gpu_temp_c"])


if __name__ == "__main__":
    unittest.main()
