"""Focused native-session boundary controls with explicit local transports."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PiLifecycleCoordinatorTests(unittest.TestCase):
    def test_lifecycle_source_claim_and_receipt_boundaries(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node is required for Pi coordinator qualification")
        version = subprocess.check_output([node, "--version"], text=True).strip()
        if tuple(int(part) for part in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node 22.13+ is required to strip TypeScript")
        result = subprocess.run(
            [node, "--experimental-vm-modules", str(ROOT / "tests/test_pi_lifecycle_coordinator.mjs")],
            env={**os.environ, "PI_EXECUTION_TEST_PYTHON": sys.executable},
            capture_output=True, text=True, timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt = json.loads(result.stdout.splitlines()[-1])
        self.assertTrue(receipt["success"])
        self.assertEqual(receipt["count"], 61)
        self.assertEqual(len(receipt["checks"]), receipt["count"])


if __name__ == "__main__":
    unittest.main()
