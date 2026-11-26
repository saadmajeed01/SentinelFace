"""Envelope encryption for recording / snapshot media at rest.

Design
------
A single per-install AES-256 key is generated once and wrapped with DPAPI
(``security.seal``) into ``APP_DIR/media.key``.  Media files are streamed
through AES-256-GCM in bounded chunks, so multi-hundred-MiB videos never
need to be held in memory.  Each file carries a sealed-looking header::

    MAGIC (8) | key-id (16) | base-nonce (12) | [len|ct+tag] ... | END|tag

The key-id is an HMAC fingerprint of the unwrapped key: it lets a reader
detect a replaced/lost key (wrong DPAPI user, key rotation) without ever
exposing key material.  Every chunk is bound to its index through GCM AAD,
and a final authenticated END record detects truncation.  Any header,
tag, key or truncation failure raises :class:`security.CryptoError` --
there is no plaintext fallback.

Legacy plaintext files are still readable (``read_media`` /
``readable_path``) and can be converted with ``protect_file`` or
``migrate_legacy``.  New writes should go through ``protected_sink`` (a
path-like staging area that encrypts on close) so no plaintext ever
persists at the final path.

This module never invents a crypto backend: the AES key can only be
unwrapped by the real DPAPI of the current Windows user (or, in tests,
the authenticated adapter in ``tests/support.py``).
"""

from __future__ import annotations

import atexit
import hashlib
import hmac
import os
import shutil
import struct
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import config
import security

# --------------------------------------------------------------- constants
MAGIC = b"SFMEDIA1"          # "SentinelFace media, format v1"
KEY_ID_LEN = 16
NONCE_LEN = 12
TAG_LEN = 16
CHUNK_SIZE = 1 << 20         # 1 MiB plaintext per GCM chunk
END_MARKER = 0xFFFFFFFF
END_COUNTER = 0xFFFFFFFFFFFFFFFF
_HEADER_LEN = len(MAGIC) + KEY_ID_LEN + NONCE_LEN

APP_DIR = config.APP_DIR
KEY_PATH = config.MEDIA_KEY_PATH   # single source of truth (see config.py)

_KEY_LABEL = b"SentinelFace media key v1"
_AAD_DATA = b"\x00"
_AAD_END = b"\x01"

_KEY_CACHE: dict[str, bytes] = {}
_KEY_LOCK = threading.Lock()
_OPEN_READABLES: set["ReadablePath"] = set()


# ------------------------------------------------------------------- errors
# Reuse security.CryptoError so callers only have to catch one exception
# type for every fail-closed path (biometric payloads and media alike).
CryptoError = security.CryptoError


def _key_id(key: bytes) -> bytes:
    """Short, non-secret fingerprint used to detect a wrong/lost key."""
    return hmac.new(key, _KEY_LABEL, hashlib.sha256).digest()[:KEY_ID_LEN]


def _cache_key() -> str:
    return str(Path(KEY_PATH).resolve())


def _load_key() -> bytes:
    """Unwrap the AES key.  Fail closed when the key is absent/tampered."""
    ck = _cache_key()
    cached = _KEY_CACHE.get(ck)
    if cached is not None and Path(KEY_PATH).exists():
        return cached
    path = Path(KEY_PATH)
    try:
        blob = path.read_bytes()
    except OSError as exc:
        raise CryptoError(f"media key unreadable ({path.name}): {exc}") from exc
    try:
        key = security.unseal(blob)          # real DPAPI (or test adapter)
    except Exception as exc:
        raise CryptoError("cannot unwrap media key (wrong user or tampered "
                          "key file)") from exc
    if not isinstance(key, bytes) or len(key) != 32:
        raise CryptoError("media key has invalid length")
    _KEY_CACHE[ck] = key
    return key


def _load_or_create_key() -> bytes:
    """Return the AES key, creating + DPAPI-sealing it on first use."""
    ck = _cache_key()
    cached = _KEY_CACHE.get(ck)
    if cached is not None and Path(KEY_PATH).exists():
        return cached
    with _KEY_LOCK:
        # Re-check under the lock (two writers may start together).
        cached = _KEY_CACHE.get(ck)
        if cached is not None and Path(KEY_PATH).exists():
            return cached
        if Path(KEY_PATH).exists():
            return _load_key()
        key = os.urandom(32)
        security.atomic_write(KEY_PATH, security.seal(key))
        _KEY_CACHE[ck] = key
        security.audit("media_key_created")
        return key


def reset_key_cache() -> None:
    """Forget the cached key (used by tests / after key rotation)."""
    _KEY_CACHE.clear()


# -------------------------------------------------------------- stream i/o
def _reader(src):
    if hasattr(src, "read"):
        return src, False
    return open(Path(src), "rb"), True


def _writer(dst):
    if hasattr(dst, "write"):
        return dst, False
    path = Path(dst)
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "wb"), True


def _chunk_nonce(base_nonce: bytes, counter: int) -> bytes:
    """12-byte GCM nonce: 4 random prefix bytes + 8-byte chunk counter."""
    return base_nonce[:4] + struct.pack(">Q", counter)


def encrypt_stream(src, dst, key: bytes | None = None):
    """Stream plaintext from ``src`` to AES-256-GCM ciphertext in ``dst``.

    ``src``/``dst`` may be paths or already-open binary file objects.  The
    returned object is the destination (path or file object) as supplied.
    Write failures propagate (fail closed).
    """
    key = _load_or_create_key() if key is None else key
    if len(key) != 32:
        raise CryptoError("AES-256 key must be 32 bytes")
    kid = _key_id(key)
    base_nonce = os.urandom(NONCE_LEN)
    aes = AESGCM(key)
    fin, close_in = _reader(src)
    fout, close_out = _writer(dst)
    try:
        fout.write(MAGIC + kid + base_nonce)
        aad_prefix = MAGIC + kid
        index = 0
        while True:
            chunk = fin.read(CHUNK_SIZE)
            if not chunk:
                break
            nonce = _chunk_nonce(base_nonce, index)
            aad = aad_prefix + _AAD_DATA + struct.pack(">Q", index)
            ciphertext = aes.encrypt(nonce, chunk, aad)
            fout.write(struct.pack(">I", len(ciphertext)) + ciphertext)
            index += 1
        # Authenticated end-of-stream marker (detects truncation).
        nonce = _chunk_nonce(base_nonce, END_COUNTER)
        aad = aad_prefix + _AAD_END + struct.pack(">Q", index)
        tag = aes.encrypt(nonce, b"", aad)  # 16-byte tag for empty plaintext
        fout.write(struct.pack(">I", END_MARKER) + tag)
        fout.flush()
    finally:
        if close_in:
            fin.close()
        if close_out:
            fout.close()
    return dst


def decrypt_stream(src, dst, key: bytes | None = None):
    """Stream ciphertext from ``src`` to plaintext in ``dst``.

    Any corrupt header, wrong key, bad tag or truncation raises
    :class:`security.CryptoError` before any plaintext is returned.
    """
    key = _load_key() if key is None else key
    if len(key) != 32:
        raise CryptoError("AES-256 key must be 32 bytes")
    fin, close_in = _reader(src)
    fout, close_out = _writer(dst)
    try:
        _decrypt_into(fin, fout, key)
        fout.flush()
    finally:
        if close_in:
            fin.close()
        if close_out:
            fout.close()
    return dst


def _decrypt_into(fin, fout, key: bytes) -> None:
    header = fin.read(_HEADER_LEN)
    if len(header) != _HEADER_LEN or header[:len(MAGIC)] != MAGIC:
        raise CryptoError("bad media header (not an encrypted media file)")
    kid = header[len(MAGIC):len(MAGIC) + KEY_ID_LEN]
    base_nonce = header[len(MAGIC) + KEY_ID_LEN:]
    expected_kid = _key_id(key)
    if not hmac.compare_digest(kid, expected_kid):
        raise CryptoError("media key mismatch (wrong key or different install)")
    aes = AESGCM(key)
    aad_prefix = MAGIC + kid
    index = 0
    while True:
        raw_len = fin.read(4)
        if len(raw_len) != 4:
            raise CryptoError("truncated media stream (missing chunk length)")
        length = struct.unpack(">I", raw_len)[0]
        if length == END_MARKER:
            tag = fin.read(TAG_LEN)
            if len(tag) != TAG_LEN:
                raise CryptoError("truncated media stream (missing end tag)")
            nonce = _chunk_nonce(base_nonce, END_COUNTER)
            aad = aad_prefix + _AAD_END + struct.pack(">Q", index)
            try:
                aes.decrypt(nonce, tag, aad)
            except InvalidTag as exc:
                raise CryptoError("media authentication failed (end tag)") from exc
            return
        if length < TAG_LEN or length > CHUNK_SIZE + TAG_LEN:
            raise CryptoError("corrupt media chunk length")
        ciphertext = fin.read(length)
        if len(ciphertext) != length:
            raise CryptoError("truncated media stream (short chunk)")
        nonce = _chunk_nonce(base_nonce, index)
        aad = aad_prefix + _AAD_DATA + struct.pack(">Q", index)
        try:
            plaintext = aes.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise CryptoError("media authentication failed (bad tag)") from exc
        fout.write(plaintext)
        index += 1


def _decrypt_bytes(path: Path, key: bytes) -> bytes:
    import io
    buf = io.BytesIO()
    with open(path, "rb") as fin:
        _decrypt_into(fin, buf, key)
    return buf.getvalue()


# ---------------------------------------------------------------- detection
def is_protected(path) -> bool:
    """True when ``path`` is (or was) an encrypted-media envelope.

    Besides the magic header, a file is recognized by the key-id fingerprint
    in its header.  That second check makes a *damaged magic* fail closed:
    the reader will try to decrypt and raise CryptoError instead of serving
    the ciphertext as if it were legacy plaintext.
    """
    try:
        with open(Path(path), "rb") as fh:
            head = fh.read(_HEADER_LEN)
    except OSError:
        return False
    if head[:len(MAGIC)] == MAGIC:
        return True
    if len(head) != _HEADER_LEN:
        return False
    try:
        kid = _key_id(_load_key())
    except CryptoError:
        return False
    return hmac.compare_digest(head[len(MAGIC):len(MAGIC) + KEY_ID_LEN], kid)


# ------------------------------------------------------------------ writers
@contextmanager
def protected_sink(path):
    """Stage a plaintext write, then atomically replace ``path`` with
    ciphertext on success (discarding the plaintext on failure).

    Yields a path-like :class:`StagingFile` with an open binary ``.file``
    handle.  Writers that need a path (``cv2.VideoWriter``,
    ``cv2.imwrite``) can use ``str(staging)``; writers that accept a file
    object (``wave.open``, ``json.dump``) can use ``staging.file``.  Use it
    as::

        with media_crypto.protected_sink(path) as sink:
            cv2.VideoWriter(str(sink), ...).write(frame)  # writes plaintext
        # path now holds authenticated ciphertext; no plaintext remains
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=".sf_stage_", dir=str(target.parent)))
    staging = staging_dir / target.name
    handle = open(staging, "wb")
    staged = StagingFile(staging, handle, staging_dir)
    try:
        yield staged
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        _encrypt_replace(staging, target)
    except BaseException:
        if handle is not None:
            handle.close()
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    else:
        shutil.rmtree(staging_dir, ignore_errors=True)


class StagingFile:
    """Path-like plaintext staging object yielded by :func:`protected_sink`."""

    def __init__(self, path: Path, file, temp_dir: Path):
        self.path = Path(path)
        self.file = file
        self._temp_dir = Path(temp_dir)

    def __fspath__(self):
        return str(self.path)

    def __str__(self):
        return str(self.path)

    @property
    def name(self):
        return self.path.name

    def __repr__(self):
        return f"<StagingFile {self.name}>"


def _encrypt_replace(source: Path, target: Path) -> None:
    """Encrypt ``source`` into a sibling temp file then atomically replace
    ``target``.  Only ciphertext is ever written to the temp file."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(target.parent),
                                         prefix=f".{target.name}.",
                                         suffix=".enc.tmp",
                                         delete=False) as out:
            tmp = Path(out.name)
            encrypt_stream(source, out)
            out.flush()
            os.fsync(out.fileno())
        security.harden(tmp)
        os.replace(tmp, target)
        tmp = None
        security.harden(target)
        security.audit("media_protected", name=target.name)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def protect_file(path, in_place: bool = True) -> Path:
    """Encrypt a plaintext media file (idempotent).

    With ``in_place=True`` the file itself is atomically replaced with its
    ciphertext.  Otherwise a ``.sfenc`` sibling is written and returned.
    Returns the path of the protected file.  A file that is already
    protected is returned untouched.
    """
    source = Path(path)
    if is_protected(source):
        return source
    target = source if in_place else source.with_name(source.name + ".sfenc")
    # Encrypt into a temp file first so no plaintext ever reappears at the
    # destination, and so a failure leaves the original intact.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(source.parent),
                                         prefix=f".{source.name}.",
                                         suffix=".enc.tmp",
                                         delete=False) as out:
            tmp = Path(out.name)
            encrypt_stream(source, out)
            out.flush()
            os.fsync(out.fileno())
        security.harden(tmp)
        os.replace(tmp, target)
        tmp = None
        security.harden(target)
        security.audit("media_protected", name=source.name)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return target


def migrate_legacy(directory, extensions=(".mp4", ".avi", ".wav", ".png",
                                           ".jpg", ".jpeg")) -> dict:
    """Protect every legacy plaintext media file under ``directory``.

    Returns ``{"migrated": int, "already": int, "failed": int}``.
    """
    root = Path(directory)
    report = {"migrated": 0, "already": 0, "failed": 0}
    if not root.is_dir():
        return report
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in extensions:
            continue
        if is_protected(path):
            report["already"] += 1
            continue
        try:
            protect_file(path, in_place=True)
        except Exception as exc:                 # pragma: no cover - defensive
            report["failed"] += 1
            security.audit("media_migrate_failed", name=path.name,
                           reason=type(exc).__name__)
        else:
            report["migrated"] += 1
    return report


# ------------------------------------------------------------------ readers
def read_media(path) -> bytes:
    """Plaintext bytes for ``path`` (decrypted if protected).

    Legacy plaintext files are returned unchanged.  Any decryption failure
    raises :class:`security.CryptoError` -- never a partial plaintext.
    """
    p = Path(path)
    if not is_protected(p):
        try:
            return p.read_bytes()
        except OSError as exc:
            raise CryptoError(f"cannot read media ({p.name}): {exc}") from exc
    return _decrypt_bytes(p, _load_key())


class ReadablePath:
    """Path-like handle to a readable copy of a media file.

    For legacy plaintext files it simply wraps the original path (nothing
    is copied).  For protected files it materializes a decrypted copy in a
    private temporary directory.  Call :meth:`close` when done (also
    automatic via context manager, garbage collection and process exit).
    """

    def __init__(self, source: Path, temp_dir: Path | None, readable: Path):
        self._source = Path(source)
        self._temp_dir = Path(temp_dir) if temp_dir is not None else None
        self.path = Path(readable)
        self._closed = False

    def __fspath__(self):
        return str(self.path)

    def __str__(self):
        return str(self.path)

    @property
    def name(self):
        return self._source.name

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _OPEN_READABLES.discard(self)
        if self._temp_dir is not None:
            shutil.rmtree(self._temp_dir, ignore_errors=True)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def __repr__(self):
        return f"<ReadablePath {self.name} temp={self._temp_dir is not None}>"


@atexit.register
def _cleanup_readables() -> None:
    for handle in list(_OPEN_READABLES):
        try:
            handle.close()
        except Exception:
            pass


def readable_path(path) -> ReadablePath:
    """Return a path-like handle whose ``str()``/``__fspath__()`` points at
    readable media (decrypted temp copy for protected files, original path
    for legacy plaintext).  Existing callers can keep using ``str(path)``
    with ``cv2``/``wave``/``cv2.imread`` unchanged.
    """
    source = Path(path)
    if not is_protected(source):
        return ReadablePath(source, None, source)
    temp_dir = Path(tempfile.mkdtemp(prefix="sf_media_read_"))
    try:
        os.chmod(temp_dir, 0o700)
        readable = temp_dir / source.name
        decrypt_stream(source, readable)
        os.chmod(readable, 0o600)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    handle = ReadablePath(source, temp_dir, readable)
    _OPEN_READABLES.add(handle)
    return handle


# ``open_media`` is the intuitive alias used by callers that want a
# transparent readable path for either plaintext or encrypted media.
def open_media(path) -> ReadablePath:
    """Alias for :func:`readable_path`."""
    return readable_path(path)


__all__ = [
    "MAGIC", "KEY_PATH", "CryptoError", "is_protected", "protect_file",
    "protected_sink", "encrypt_stream", "decrypt_stream", "read_media",
    "readable_path", "open_media", "migrate_legacy", "reset_key_cache",
    "ReadablePath", "StagingFile",
]
