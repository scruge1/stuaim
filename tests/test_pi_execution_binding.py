"""Exercise the complete Pi coordinator with explicit local transport fixtures."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PiExecutionBindingTests(unittest.TestCase):
    def test_original_operation_and_result_attribution(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node is required for Pi coordinator qualification")
        version = subprocess.run(
            [node, "--version"], capture_output=True, text=True, check=True
        ).stdout.strip()
        if tuple(int(part) for part in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node 22.13+ is required to strip TypeScript")
        result = subprocess.run(
            [node, "--experimental-vm-modules", str(ROOT / "tests/test_pi_execution_binding.mjs")],
            env={**os.environ, "PI_EXECUTION_TEST_PYTHON": sys.executable},
            capture_output=True,
            text=True,
            timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"success":true', result.stdout)


if __name__ == "__main__":
    unittest.main()
