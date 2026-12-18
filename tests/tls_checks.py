"""Checks for the TLS certificate store helpers."""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.error
from pathlib import Path

from sitegrab import tls

ROOT = Path(__file__).resolve().parent.parent


def run(tmp, check):
    failures = []
    if not check("certificate errors are recognized",
                 tls.is_cert_error(urllib.error.URLError(
                     __import__("ssl").SSLCertVerificationError(
                         1, "certificate verify failed")))):
        failures.append("TLS error check")
    empty_ca = tmp / "empty-ca.pem"
    empty_ca.write_bytes(b"")
    probe = (
        "import sys; sys.path.insert(0, %r); "
        "from sitegrab import tls; "
        "print(tls.create_context().cert_store_stats()['x509_ca'])" % str(ROOT)
    )
    environment = dict(os.environ, SSL_CERT_FILE=str(empty_ca),
                       SSL_CERT_DIR=str(tmp / "no-certs"))
    probe_run = subprocess.run([sys.executable, "-c", probe], env=environment,
                               capture_output=True, text=True, timeout=120)
    count = probe_run.stdout.strip()
    if not check("TLS list is filled when Python has none",
                 probe_run.returncode == 0 and count.isdigit() and int(count) > 0,
                 (probe_run.stderr or probe_run.stdout).strip()[:200]):
        failures.append("TLS store")

    return failures
