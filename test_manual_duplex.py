"""Offline checks for HP manual duplex. Never submit jobs to a printer."""
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import manual_duplex as duplex
from scripts.duplex_ppd import FILTER, patch as patch_ppd

SAMPLE = Path(__file__).parent / "docs" / "duplex-check.pdf"
ARGS = ["123", "test", "sample", "1", "sides=two-sided-long-edge"]
DATA = duplex.MAGIC + b"[4, 5, 4]\nFRONTBACK"


class DuplexTests(unittest.TestCase):
    def test_driver_options(self):
        self.assertEqual(duplex.binding("Duplex=DuplexTumble"), "short")
        self.assertEqual(duplex.binding("sides=two-sided-long-edge"), "long")
        self.assertIsNone(duplex.binding("Duplex=None"))
        self.assertIsNone(duplex.binding("sides=one-sided Duplex=DuplexTumble"))
        options = ("media=A4,Tray1 InputSlot=Auto page-ranges=2-4 number-up=2 "
                   "sides=two-sided-short-edge Duplex=DuplexTumble ColorModel=Gray")
        self.assertIn("page-ranges=2-4", duplex.simplex_options(options))
        final = duplex.simplex_options(options, "Tray2", laid_out=True)
        self.assertEqual(final, "media=A4 ColorModel=Gray sides=one-sided Duplex=None "
                                "outputorder=normal InputSlot=Tray2")

    def test_ppd_is_idempotent_and_preserves_simplex_default(self):
        source = (b'*ModelName: "HP LaserJet CP1520"\n'
                  b'*cupsFilter: "application/vnd.cups-postscript 0 hpps"\n'
                  b'*OpenGroup: HPFinishingPanel/Finishing Panel\n')
        result = patch_ppd(duplex.COLOR, source)
        self.assertEqual(patch_ppd(duplex.COLOR, result), result)
        self.assertIn(b"*DefaultDuplex: None", result)
        self.assertIn(FILTER, result)
        with self.assertRaises(ValueError):
            patch_ppd("Lexmark_OptraN", source)

    @unittest.skipUnless(shutil.which("qpdf") and shutil.which("pdftotext"), "needs PDF utilities")
    def test_page_order_and_unpaired_last_front(self):
        for count, expected in [(1, [[1]]), (2, [[1], [2]]), (3, [[1, 3], [2]]),
                                (4, [[1, 3], [4, 2]]), (5, [[1, 3, 1], [4, 2]])]:
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                selected = root / "in.pdf"
                pages = f"1-{count}" if count <= 4 else "1-4,1"
                subprocess.run(["qpdf", SAMPLE, "--pages", ".", pages, "--", selected], check=True)
                actual = []
                for pdf in duplex.split_pdf(selected, count, root):
                    text = subprocess.check_output(["pdftotext", "-layout", pdf, "-"], text=True)
                    actual.append([int(line.split("Page ")[-1][0])
                                   for line in text.splitlines() if "Page " in line])
                self.assertEqual(actual, expected)

    def test_bad_transfer_never_prints(self):
        for payload in [b"raw", DATA[:-1], DATA + b"extra", duplex.MAGIC + b"[4,1]\nA"]:
            with self.assertRaises(ValueError):
                duplex.print_passes(duplex.MONO, ARGS, io.BytesIO(payload), self.fail)

    def test_failed_front_never_releases_back(self):
        with patch.object(duplex, "wait_for_reload") as wait, self.assertRaises(RuntimeError):
            duplex.print_passes(duplex.MONO, ARGS, io.BytesIO(DATA), lambda *args: 1)
        wait.assert_not_called()

    def test_single_sheet_without_back_skips_prompt(self):
        sent = []
        data = duplex.MAGIC + b"[1, 1]\nA"
        with patch.object(duplex, "wait_for_reload") as wait:
            duplex.print_passes(duplex.COLOR, ARGS, io.BytesIO(data),
                                lambda f, args: sent.append(f.read()))
        self.assertEqual(sent, [b"A"])
        wait.assert_not_called()

    def test_live_reload_and_copy_isolation(self):
        queue = duplex.MONO
        sent = []

        def capture(f, args):
            sent.append((f.read(), args[4]))

        with tempfile.TemporaryDirectory() as tmp, patch.object(duplex, "RUNTIME", Path(tmp)):
            worker = threading.Thread(target=duplex.print_passes, daemon=True, args=(
                queue, [*ARGS[:3], "2", ARGS[4]], io.BytesIO(DATA), capture))
            worker.start()
            previous = "0" * 32
            for number in [1, 2]:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    current = duplex.exchange(queue)
                    if current and current["copy"] == number:
                        break
                    time.sleep(.01)
                else:
                    self.fail("No active reload request")
                self.assertEqual(len(sent), 2 * number - 1)
                self.assertFalse(duplex.exchange(queue, f"continue 123 {previous}"))
                previous = current["token"]
                self.assertFalse(duplex.exchange(queue, f"continue 124 {previous}"))
                self.assertTrue(duplex.exchange(queue, f"continue 123 {previous}"))
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertIsNone(duplex.exchange(queue))
            self.assertEqual([x[0] for x in sent], [b"FRONT", b"BACK"] * 2)
            self.assertIn("InputSlot=Lower", sent[1][1])
            self.assertTrue(all("sides=one-sided" in options for _, options in sent))
