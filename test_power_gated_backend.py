import contextlib
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import unittest
from unittest.mock import patch


loader = importlib.machinery.SourceFileLoader(
    "power_gated_backend", str(Path(__file__).with_name("power-gated-backend"))
)
spec = importlib.util.spec_from_loader(loader.name, loader)
backend = importlib.util.module_from_spec(spec)
loader.exec_module(backend)


class PowerGateTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.calls = 0
        self.output = contextlib.redirect_stderr(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def sleep(self, seconds):
        self.now += seconds

    def run_states(self, states):
        iterator = iter(states)

        def fetch(printer):
            self.assertEqual(printer, "Lexmark_OptraN")
            self.calls += 1
            return next(iterator)

        backend.wait_for_power(
            "Lexmark_OptraN", fetch_status=fetch,
            clock=lambda: self.now, sleep=self.sleep,
        )

    def test_off_and_warming_jobs_wait_until_ready(self):
        self.run_states([
            {"plug_status": False},
            {"plug_status": True, "on_seconds": 10, "warmup_seconds": 60},
            {"plug_status": True, "on_seconds": 60, "warmup_seconds": 60},
        ])
        self.assertEqual(self.calls, 3)
        self.assertEqual(self.now, 4)

    def test_already_warm_has_no_delay(self):
        self.run_states([
            {"plug_status": True, "on_seconds": 600, "warmup_seconds": 60}
        ])
        self.assertEqual(self.now, 0)

    def test_unknown_uptime_restarts_wait_after_power_loss(self):
        on = {"plug_status": True, "on_seconds": None, "warmup_seconds": 4}
        self.run_states([on, {"plug_status": False}, on, on, on])
        self.assertEqual(self.now, 8)

    def test_unavailable_dashboard_times_out(self):
        def unavailable(printer):
            raise OSError("dashboard unavailable")

        with self.assertRaises(TimeoutError):
            backend.wait_for_power(
                "Lexmark_OptraN", fetch_status=unavailable,
                clock=lambda: self.now, sleep=self.sleep,
            )
        self.assertEqual(self.now, backend.MAX_WAIT_SECONDS)

    def test_timeout_retries_without_invoking_usb(self):
        with patch.object(backend.sys, "argv", ["backend", "1", "pi", "test", "1", ""]), \
             patch.dict(os.environ, {"PRINTER": "Lexmark_OptraN", "DEVICE_URI": "power-gated://test"}), \
             patch.object(backend, "wait_for_power", side_effect=TimeoutError("not ready")), \
             patch.object(backend.os, "execve") as forward:
            self.assertEqual(backend.main(), 6)
            forward.assert_not_called()


if __name__ == "__main__":
    unittest.main()
