"""TLS certificate settings for SiteGrab.

Some Python builds on macOS start with no CA certificates. The macOS
installer from python.org is one of them. HTTPS then fails with
"certificate verify failed: unable to get local issuer certificate".
This module gives SiteGrab a working certificate list: the Python default,
then the macOS list, then certifi, then the macOS keychains. The normal
certificate check stays on.
"""

from __future__ import annotations

import os
import ssl
import subprocess
import threading
from urllib.request import HTTPSHandler, build_opener

# Certificate lists that ship with macOS or with common Python installs.
CA_FILES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/usr/local/etc/openssl/cert.pem",
    "/usr/local/etc/openssl@1.1/cert.pem",
    "/opt/homebrew/etc/openssl@3/cert.pem",
    "/opt/homebrew/etc/ca-certificates/cert.pem",
)

# System keychains hold the roots that Safari and Chrome use.
KEYCHAINS = (
    "/System/Library/Keychains/SystemRootCertificates.keychain",
    "/Library/Keychains/System.keychain",
)

_lock = threading.Lock()
_contexts = {}


def _ca_count(context):
    try:
        return int(context.cert_store_stats().get("x509_ca", 0))
    except (AttributeError, ValueError):
        return 0


def _add_file(context, path):
    try:
        context.load_verify_locations(cafile=path)
        return True
    except (OSError, ssl.SSLError, ValueError):
        return False


def _certifi_file():
    try:
        import certifi  # not required; used when it is installed
    except ImportError:
        return ""
    path = certifi.where()
    return path if os.path.isfile(path) else ""


def _keychain_pem():
    blocks = []
    for path in KEYCHAINS:
        if not os.path.exists(path):
            continue
        try:
            done = subprocess.run(
                ["/usr/bin/security", "find-certificate", "-a", "-p", path],
                capture_output=True, timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0 and b"BEGIN CERTIFICATE" in done.stdout:
            blocks.append(done.stdout)
    return b"\n".join(blocks)


def create_context(wide=False):
    """Make a TLS context that checks certificates.

    A normal context keeps the Python certificate list. If that list is empty,
    the macOS list is added. With wide=True, every known list is added. Use it
    only after the normal check fails, for example with a certificate that
    macOS trusts but Python does not.
    """
    context = ssl.create_default_context()
    if not wide and _ca_count(context):
        return context
    for path in CA_FILES:
        if os.path.isfile(path) and _add_file(context, path):
            break
    if wide or not _ca_count(context):
        path = _certifi_file()
        if path:
            _add_file(context, path)
    if not _ca_count(context):
        pem = _keychain_pem()
        if pem:
            try:
                context.load_verify_locations(cadata=pem)
            except (ssl.SSLError, ValueError):
                pass
    return context


def context(wide=False):
    """The shared context. Built once for each kind."""
    key = bool(wide)
    with _lock:
        found = _contexts.get(key)
        if found is None:
            found = create_context(wide=key)
            _contexts[key] = found
        return found


def opener(wide=False):
    """A urllib opener that uses the SiteGrab TLS context."""
    return build_opener(HTTPSHandler(context=context(wide=wide)))


def is_cert_error(exc):
    """True when the error is a failed TLS certificate check."""
    seen = set()
    while isinstance(exc, BaseException) and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        text = ("%s %s" % (type(exc).__name__, exc)).lower()
        for phrase in ("certificate verify failed", "certificate_verify_failed",
                       "certificate verification failed"):
            if phrase in text:
                return True
        reason = getattr(exc, "reason", None)
        if not isinstance(reason, BaseException):
            reason = None
        exc = reason or exc.__cause__ or exc.__context__
    return False
