"""Page-level access to an .sdf file, with optional on-the-fly decryption."""

from __future__ import annotations

import hashlib
import io
import os
import struct
from collections import OrderedDict
from typing import BinaryIO, Optional, Union

from . import _format as F
from ._crypto import aes_cbc_decrypt, tdes_cbc_decrypt
from .errors import InvalidPasswordError, InvalidSdfError, UnsupportedEncryptionModeError
from .types import EncryptionMode, FormatVersion

Source = Union[str, "os.PathLike[str]", bytes, bytearray, memoryview, BinaryIO]

_U32 = struct.Struct("<I")


def read_format_version(page0: bytes) -> FormatVersion:
    raw = _U32.unpack_from(page0, F.PAGE0_FORMAT_VERSION_OFFSET)[0]
    try:
        return FormatVersion(raw)
    except ValueError:
        return FormatVersion.UNKNOWN


def read_encryption_mode(page0: bytes) -> EncryptionMode:
    raw = _U32.unpack_from(page0, F.PAGE0_MODE_OFFSET)[0]
    try:
        return EncryptionMode(raw)
    except ValueError:
        raise UnsupportedEncryptionModeError(raw) from None


class PageCipher:
    """Derives the page key from a password and decrypts pages.

    The algorithm is detected by trying every known mode against the
    password verifier stored on page 0.
    """

    _CANDIDATES = (
        EncryptionMode.TRIPLE_DES_SHA1,
        EncryptionMode.AES128_SHA1,
        EncryptionMode.AES128_SHA256,
        EncryptionMode.AES256_SHA512,
    )

    def __init__(self, page0: bytes, password: str):
        if len(password) > F.MAX_PASSWORD_LENGTH:
            raise ValueError("password exceeds the maximum length of %d characters" % F.MAX_PASSWORD_LENGTH)
        self._password = password.encode("utf-16-le")
        self._verifier = bytes(page0[F.PAGE0_VERIFIER_OFFSET:F.PAGE0_VERIFIER_OFFSET + F.PAGE0_VERIFIER_LENGTH])
        self._key_param = bytes(page0[F.PAGE0_KEY_PARAM_OFFSET:F.PAGE0_KEY_PARAM_OFFSET + F.PAGE0_KEY_PARAM_LENGTH])
        self._mode: Optional[EncryptionMode] = None
        self._key_cache: dict = {}

    # -- key derivation -------------------------------------------------------
    def _hash_password(self, mode: EncryptionMode, key_param: bytes) -> bytes:
        if mode in (EncryptionMode.TRIPLE_DES_SHA1, EncryptionMode.AES128_SHA1):
            # CryptoAPI-style CryptDeriveKey expansion of SHA1(password || salt)
            base = hashlib.sha1(self._password + key_param).digest()
            ipad = bytearray(b"\x36" * 64)
            opad = bytearray(b"\x5c" * 64)
            for i, b in enumerate(base):
                ipad[i] ^= b
                opad[i] ^= b
            return hashlib.sha1(ipad).digest() + hashlib.sha1(opad).digest()
        if mode == EncryptionMode.AES128_SHA256:
            return hashlib.sha256(self._password + key_param).digest()
        if mode == EncryptionMode.AES256_SHA512:
            return hashlib.sha512(self._password + key_param).digest()
        raise UnsupportedEncryptionModeError(int(mode))

    def _key(self, mode: EncryptionMode, key_param: bytes) -> bytes:
        cache_key = (mode, key_param)
        key = self._key_cache.get(cache_key)
        if key is None:
            digest = self._hash_password(mode, key_param)
            if mode == EncryptionMode.TRIPLE_DES_SHA1:
                length = 24
            elif mode in (EncryptionMode.AES128_SHA1, EncryptionMode.AES128_SHA256):
                length = 16
            else:
                length = 32
            key = digest[:length]
            if len(self._key_cache) > 4096:
                self._key_cache.clear()
            self._key_cache[cache_key] = key
        return key

    def _decrypt(self, mode: EncryptionMode, key_param: bytes, data: bytes) -> bytes:
        key = self._key(mode, key_param)
        if mode == EncryptionMode.TRIPLE_DES_SHA1:
            return tdes_cbc_decrypt(key, b"\x00" * 8, data)
        return aes_cbc_decrypt(key, b"\x00" * 16, data)

    # -- verification ---------------------------------------------------------
    def verify_with(self, mode: EncryptionMode) -> bool:
        plain = self._decrypt(mode, self._key_param, self._verifier)
        expected = self._password[:F.PAGE0_VERIFIER_LENGTH].ljust(F.PAGE0_VERIFIER_LENGTH, b"\x00")
        if plain == expected:
            self._mode = mode
            return True
        return False

    def verify(self) -> bool:
        if self._mode is not None:
            return True
        return any(self.verify_with(m) for m in self._CANDIDATES)

    @property
    def mode(self) -> EncryptionMode:
        if not self.verify():
            raise InvalidPasswordError()
        assert self._mode is not None
        return self._mode

    # -- pages ------------------------------------------------------------------
    def decrypt_page(self, page_number: int, page: bytes) -> bytes:
        mode = self.mode
        if page_number == 0:
            plain = self._decrypt(mode, self._key_param, self._verifier)
            buf = bytearray(page)
            buf[F.PAGE0_VERIFIER_OFFSET:F.PAGE0_VERIFIER_OFFSET + len(plain)] = plain
            return bytes(buf)
        type_word = _U32.unpack_from(page, F.ENCRYPTED_PAGE_TYPE_WORD_OFFSET)[0]
        page_type = (type_word >> F.ENCRYPTED_PAGE_TYPE_SHIFT) & F.ENCRYPTED_PAGE_TYPE_MASK
        if page_type <= F.ENCRYPTED_PAGE_TYPE_MAX_PLAINTEXT:
            return bytes(page)
        key_param = bytes(page[:F.PAGE0_KEY_PARAM_LENGTH])
        head = bytes(page[:F.PLAINTEXT_HEADER_LENGTH])
        return head + self._decrypt(mode, key_param, bytes(page[F.PLAINTEXT_HEADER_LENGTH:]))


def _open_source(source: Source):
    """Return (file object, owns_file, display name)."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        return io.BytesIO(bytes(source)), True, "<bytes>"
    if hasattr(source, "read") and hasattr(source, "seek"):
        return source, False, getattr(source, "name", "<stream>")
    path = os.fspath(source)
    return open(path, "rb"), True, path


def read_first_page(source: Source) -> bytes:
    fh, owns, name = _open_source(source)
    try:
        fh.seek(0)
        page = fh.read(F.PAGE_SIZE)
    finally:
        if owns:
            fh.close()
    if len(page) < F.PAGE_SIZE:
        raise InvalidSdfError("file is smaller than one page, not a valid .sdf: %s" % name)
    return page


class PageStorage:
    """Reads 4 KiB pages, decrypting them when a cipher is given, with an LRU cache."""

    def __init__(self, source: Source, cipher: Optional[PageCipher] = None, cache_pages: int = 2048):
        self._fh, self._owns, self.name = _open_source(source)
        self._fh.seek(0, os.SEEK_END)
        size = self._fh.tell()
        if size % F.PAGE_SIZE:
            self.close()
            raise InvalidSdfError("file size is not a multiple of the 4096-byte page size: %s" % self.name)
        self.page_count = size // F.PAGE_SIZE
        if self.page_count == 0:
            self.close()
            raise InvalidSdfError("empty file: %s" % self.name)
        self._cipher = cipher
        self._cache: "OrderedDict[int, bytes]" = OrderedDict()
        self._cache_pages = max(16, cache_pages)
        if cipher is not None and not cipher.verify():
            self.close()
            raise InvalidPasswordError()

    def page(self, number: int) -> bytes:
        cache = self._cache
        data = cache.get(number)
        if data is not None:
            cache.move_to_end(number)
            return data
        if not 0 <= number < self.page_count:
            raise InvalidSdfError("page number %d out of range" % number)
        self._fh.seek(number * F.PAGE_SIZE)
        data = self._fh.read(F.PAGE_SIZE)
        if len(data) != F.PAGE_SIZE:
            raise InvalidSdfError("failed to read page %d" % number)
        if self._cipher is not None:
            data = self._cipher.decrypt_page(number, data)
        cache[number] = data
        if len(cache) > self._cache_pages:
            cache.popitem(last=False)
        return data

    def close(self) -> None:
        if self._owns and self._fh is not None:
            self._fh.close()
        self._fh = None


def compute_page_checksum(page: bytes) -> int:
    """Fletcher-style checksum stored in the first 4 bytes of page 0."""
    modulus = 0xFFFF

    def fold(v: int) -> int:
        while v > modulus:
            v = (v >> 16) + (v & modulus)
        return 0 if v == modulus else v

    sum1 = sum2 = 0
    words = struct.unpack("<%dH" % (len(page) // 2), page[: len(page) // 2 * 2])
    limit = 0xFFFFFFFF - 0xFFFF
    for w in words:
        sum1 = (sum1 + w) & 0xFFFFFFFF  # emulate 32-bit unsigned arithmetic
        sum2 = (sum2 + sum1) & 0xFFFFFFFF
        if sum1 > limit:
            sum1 = fold(sum1)
        if sum2 > limit:
            sum2 = fold(sum2)
    if len(page) & 1:
        sum1 += page[-1]
        sum2 += sum1
    return fold(sum2) + modulus * fold(sum1)
