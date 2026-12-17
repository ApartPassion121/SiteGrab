"""Unpack gzip, deflate, Brotli and Zstandard data.

Python 3.9 has gzip and deflate. Brotli and Zstandard need a module or a
command. SiteGrab asks a server for a type only when it can unpack it.

Every decoder stops at the size limit while it unpacks. A small compressed
file that expands a lot is reported as an error, not saved.
"""

from __future__ import annotations

import gzip
import io
import os
import shutil
import subprocess
import threading
import zlib

TOOL_TIMEOUT = 120.0
CHUNK = 65536


class CompressionError(Exception):
    """The data cannot be unpacked, or it must not be kept."""


try:
    import brotli as _brotli
except ImportError:
    try:
        import brotlicffi as _brotli
    except ImportError:
        _brotli = None

try:
    from compression import zstd as _zstd_std
except ImportError:
    _zstd_std = None

try:
    import zstandard as _zstandard
except ImportError:
    _zstandard = None

try:
    import pyzstd as _pyzstd
except ImportError:
    _pyzstd = None


def _tool_path(name):
    """Find a decoder command, also when the app starts with a short PATH."""
    for folder in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return shutil.which(name) or ""


_BROTLI_TOOL = _tool_path("brotli")
_ZSTD_TOOL = _tool_path("zstd")


def brotli_available():
    return bool(_brotli is not None or _BROTLI_TOOL)


def zstd_available():
    return bool(_zstd_std is not None or _zstandard is not None
                or _pyzstd is not None or _ZSTD_TOOL)


def _types():
    types = ["gzip", "deflate"]
    if brotli_available():
        types.append("br")
    if zstd_available():
        types.append("zstd")
    return types


ACCEPT_ENCODING = ", ".join(_types())


def _limit_error(limit):
    return CompressionError("file is larger than %d MB after unpacking"
                            % max(1, limit // (1024 * 1024)))


def _check(data, limit):
    if limit and len(data) > limit:
        raise _limit_error(limit)
    return data


def _gunzip(data, limit):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
            out = handle.read(limit + 1) if limit else handle.read()
    except (OSError, EOFError) as exc:
        raise CompressionError("The gzip data is damaged.") from exc
    return _check(out, limit)


def _inflate(data, limit):
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            obj = zlib.decompressobj(wbits)
            out = obj.decompress(data, limit + 1 if limit else 0)
        except zlib.error:
            continue
        if limit and len(out) > limit:
            raise _limit_error(limit)
        if obj.unconsumed_tail:
            raise _limit_error(limit) if limit else CompressionError(
                "The deflate data is damaged.")
        try:
            out += obj.flush()
        except zlib.error as exc:
            raise CompressionError("The deflate data is damaged.") from exc
        return _check(out, limit)
    raise CompressionError("The deflate data is damaged.")


def _brotli_decode(data, limit):
    if _brotli is not None:
        decompressor = _brotli.Decompressor()
        parts = []
        total = 0
        try:
            for start in range(0, len(data), 16384):
                piece = decompressor.process(data[start:start + 16384])
                total += len(piece)
                if limit and total > limit:
                    raise _limit_error(limit)
                parts.append(piece)
            if not decompressor.is_finished():
                raise CompressionError("The Brotli data is damaged.")
        except CompressionError:
            raise
        except Exception as exc:
            raise CompressionError("The Brotli data is damaged.") from exc
        return b"".join(parts)
    if _BROTLI_TOOL:
        return _tool_decode(_BROTLI_TOOL, ["-d", "-c"], data, "Brotli", limit)
    raise CompressionError(
        "The server sent Brotli data, but this Mac has no Brotli decoder. "
        "Use --render-js, or install the brotli tool.")


def _zstd_decode(data, limit):
    if _zstandard is not None:
        reader = _zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data))
        try:
            out = reader.read(limit + 1 if limit else -1)
        except Exception as exc:
            raise CompressionError("The Zstandard data is damaged.") from exc
        finally:
            reader.close()
        return _check(out, limit)
    if _zstd_std is not None:
        try:
            return _check(_zstd_std.decompress(data), limit)
        except CompressionError:
            raise
        except Exception as exc:
            raise CompressionError("The Zstandard data is damaged.") from exc
    if _pyzstd is not None:
        try:
            return _check(_pyzstd.decompress(data), limit)
        except CompressionError:
            raise
        except Exception as exc:
            raise CompressionError("The Zstandard data is damaged.") from exc
    if _ZSTD_TOOL:
        return _tool_decode(_ZSTD_TOOL, ["-q", "-d", "-c"], data,
                            "Zstandard", limit)
    raise CompressionError(
        "The server sent Zstandard data, but this Mac has no Zstandard "
        "decoder. Use --render-js, or install the zstd tool.")


def _tool_decode(path, args, data, label, limit):
    try:
        proc = subprocess.Popen([path] + args, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise CompressionError("Cannot start the %s decoder: %s"
                               % (label, exc)) from exc

    def feed():
        try:
            proc.stdin.write(data)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    timed_out = []

    def stop():
        timed_out.append(True)
        try:
            proc.kill()
        except OSError:
            pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    killer = threading.Timer(TOOL_TIMEOUT, stop)
    killer.start()
    parts = []
    total = 0
    try:
        while True:
            chunk = proc.stdout.read(CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if limit and total > limit:
                raise _limit_error(limit)
            parts.append(chunk)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            stop()
    finally:
        killer.cancel()
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        writer.join(timeout=2)
    if timed_out:
        raise CompressionError("The %s decoder took too long." % label)
    if proc.returncode != 0:
        raise CompressionError("The %s data is damaged." % label)
    return b"".join(parts)


def decode(data, encoding, limit=0):
    """Unpack one Content-Encoding layer. Raise rather than keep bad bytes."""
    encoding = (encoding or "").strip().lower()
    if encoding in ("", "identity"):
        return _check(data, limit)
    if encoding in ("gzip", "x-gzip"):
        return _gunzip(data, limit)
    if encoding == "deflate":
        return _inflate(data, limit)
    if encoding == "br":
        return _brotli_decode(data, limit)
    if encoding == "zstd":
        return _zstd_decode(data, limit)
    raise CompressionError("The server used a compression type that SiteGrab "
                           "does not know: %s." % encoding)
