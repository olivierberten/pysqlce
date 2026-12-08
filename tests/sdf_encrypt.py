"""Test helper: encrypt a plain .sdf the way SQL Server Compact does.

Mirrors the decryption model (verifier on page 0, per-page key derived from
the password and the first 4 bytes of the page, CBC with a zero IV). Needs
the ``cryptography`` package; only used by the test-suite.
"""

import hashlib
import os
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
except ImportError:  # pragma: no cover
    TripleDES = algorithms.TripleDES


def _key(mode, password, key_param):
    pw = password.encode("utf-16-le")
    if mode in (1, 2):
        base = hashlib.sha1(pw + key_param).digest()
        ipad = bytes(b ^ 0x36 for b in base.ljust(64, b"\x00"))
        opad = bytes(b ^ 0x5C for b in base.ljust(64, b"\x00"))
        digest = hashlib.sha1(ipad).digest() + hashlib.sha1(opad).digest()
    elif mode == 3:
        digest = hashlib.sha256(pw + key_param).digest()
    else:
        digest = hashlib.sha512(pw + key_param).digest()
    return digest[: {1: 24, 2: 16, 3: 16, 4: 32}[mode]]


def _encrypt(mode, key, data):
    algo = TripleDES(key) if mode == 1 else algorithms.AES(key)
    iv = bytes(8 if mode == 1 else 16)
    enc = Cipher(algo, modes.CBC(iv)).encryptor()
    return enc.update(data) + enc.finalize()


def encrypt_sdf(plain: bytes, password: str, mode: int) -> bytes:
    pages = [bytearray(plain[i:i + 4096]) for i in range(0, len(plain), 4096)]
    page0 = pages[0]
    key_param = os.urandom(4)
    struct.pack_into("<I", page0, 184, mode)
    page0[188:192] = key_param
    verifier = password.encode("utf-16-le").ljust(96, b"\x00")
    page0[76:172] = _encrypt(mode, _key(mode, password, key_param), verifier)
    for page in pages[1:]:
        page_type = (struct.unpack_from("<I", page, 4)[0] >> 20) & 0xF
        if page_type <= 2:
            continue
        page[16:] = _encrypt(mode, _key(mode, password, bytes(page[:4])), bytes(page[16:]))
    return b"".join(pages)
