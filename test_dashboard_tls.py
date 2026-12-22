"""Exercise dashboard provisioning and renewal without root or a live service."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class DashboardTLSTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.script = Path(__file__).parent.resolve() / "scripts/dashboard_tls.sh"
        self.ca = self.directory / "ca/cert.pem"
        self.leaf = self.directory / "cert.pem"
        self.restart = self.directory / "restart"
        mock = self.directory / "systemctl"
        mock.write_text('#!/bin/sh\necho "$@" >>restart\n')
        mock.chmod(0o700)
        (self.directory / "interface").write_text(
            "DASHBOARD_HOST=testpi\nDASHBOARD_INTERFACE=192.168.10.2/24\n")

    def command(self, *args, check=True):
        return subprocess.run(args, cwd=self.directory, check=check, capture_output=True,
                              env=dict(os.environ, PATH=f"{self.directory}:{os.environ['PATH']}"))

    def test_setup_and_renew(self):
        self.command(self.script, "--setup", ".")
        root = self.ca.read_bytes()
        original = self.leaf.read_bytes()
        for key in ("ca/key.pem", "key.pem"):
            self.assertEqual((self.directory / key).stat().st_mode & 0o077, 0)
        self.command(self.script, "--setup", ".")
        self.command(self.script, "--renew", ".")
        self.assertEqual(self.leaf.read_bytes(), original)
        self.assertFalse(self.restart.exists())
        # Reissue with the same extensions but just 7 days remaining.
        self.command("openssl", "x509", "-in", "cert.pem", "-x509toreq", "-signkey",
                     "key.pem", "-copy_extensions", "copy", "-out", "short.csr")
        self.command("openssl", "x509", "-req", "-in", "short.csr", "-CA", "ca/cert.pem",
                     "-CAkey", "ca/key.pem", "-copy_extensions", "copy", "-days", "7",
                     "-out", "short.pem")
        (self.directory / "short.pem").replace(self.leaf)
        short = self.leaf.read_bytes()
        self.command("openssl", "verify", "-x509_strict", "-trusted", self.ca, self.leaf)
        self.command(self.script, "--renew", ".")
        self.assertEqual(self.ca.read_bytes(), root)
        self.assertNotEqual(self.leaf.read_bytes(), short)
        self.assertEqual(self.restart.read_text(), "try-restart web-dashboard.service\n")
        self.assertEqual(next(self.directory.glob("previous-tls.*/cert.pem")).read_bytes(), short)
        self.command("openssl", "verify", "-trusted", self.ca, "-purpose", "sslserver",
                     "-verify_hostname", "testpi.local", "-verify_ip", "192.168.10.2", self.leaf)

    def test_missing_ca_does_not_change_trust(self):
        self.assertNotEqual(self.command(self.script, "--renew", ".", check=False).returncode, 0)
        self.assertFalse(self.ca.exists())
        self.command(self.script, "--setup", ".")
        original = self.leaf.read_bytes()
        (self.directory / "ca/key.pem").unlink()
        for action in ("--setup", "--renew"):
            self.assertNotEqual(self.command(self.script, action, ".", check=False).returncode, 0)
        self.assertEqual(self.leaf.read_bytes(), original)
        self.assertFalse(self.restart.exists())
