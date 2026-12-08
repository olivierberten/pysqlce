"""Pure-Python AES-CBC and Triple-DES-CBC decryption (no padding, zero IV allowed).

Only decryption is needed to read encrypted .sdf files. Both ciphers are
implemented with lookup tables so they stay usable in plain CPython; when the
optional ``cryptography`` package is importable it is used instead, because it
is several hundred times faster. Set the environment variable
``PYSQLCE_PURE_CRYPTO=1`` to force the pure-Python implementation.
"""

from __future__ import annotations

import os
import struct

__all__ = ["aes_cbc_decrypt", "tdes_cbc_decrypt", "backend_name"]


# =============================================================================
# AES (FIPS-197), decryption only, "equivalent inverse cipher" with T-tables
# =============================================================================

def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) if a & 0x100 else a


def _gmul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = _xtime(a)
        b >>= 1
    return result


def _build_sboxes():
    sbox = [0] * 256
    inv = [0] * 256
    p = q = 1
    while True:
        # p := p * 3 in GF(2^8)
        p = (p ^ (p << 1) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        # q := q / 3
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        rot = lambda v, s: ((v << s) | (v >> (8 - s))) & 0xFF  # noqa: E731
        x = q ^ rot(q, 1) ^ rot(q, 2) ^ rot(q, 3) ^ rot(q, 4)
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    for i, v in enumerate(sbox):
        inv[v] = i
    return sbox, inv


_SBOX, _INV_SBOX = _build_sboxes()


def _ror8(word: int) -> int:
    return ((word >> 8) | (word << 24)) & 0xFFFFFFFF


_TD0 = []
for _x in range(256):
    _s = _INV_SBOX[_x]
    _TD0.append((_gmul(_s, 0x0E) << 24) | (_gmul(_s, 0x09) << 16) | (_gmul(_s, 0x0D) << 8) | _gmul(_s, 0x0B))
_TD1 = [_ror8(w) for w in _TD0]
_TD2 = [_ror8(w) for w in _TD1]
_TD3 = [_ror8(w) for w in _TD2]
del _x, _s


def _aes_expand_decryption_key(key: bytes):
    nk = len(key) // 4
    if len(key) not in (16, 24, 32):
        raise ValueError("AES key must be 16, 24 or 32 bytes")
    rounds = nk + 6
    w = list(struct.unpack(">%dI" % nk, key))
    rcon = 1
    sbox = _SBOX
    for i in range(nk, 4 * (rounds + 1)):
        t = w[i - 1]
        if i % nk == 0:
            t = ((t << 8) | (t >> 24)) & 0xFFFFFFFF
            t = (sbox[t >> 24] << 24) | (sbox[(t >> 16) & 0xFF] << 16) | (sbox[(t >> 8) & 0xFF] << 8) | sbox[t & 0xFF]
            t ^= rcon << 24
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            t = (sbox[t >> 24] << 24) | (sbox[(t >> 16) & 0xFF] << 16) | (sbox[(t >> 8) & 0xFF] << 8) | sbox[t & 0xFF]
        w.append(w[i - nk] ^ t)

    # Reverse round order, apply InvMixColumns to the middle round keys.
    dk = []
    for r in range(rounds, -1, -1):
        block = w[4 * r: 4 * r + 4]
        if 0 < r < rounds:
            block = [
                _TD0[sbox[v >> 24]] ^ _TD1[sbox[(v >> 16) & 0xFF]] ^ _TD2[sbox[(v >> 8) & 0xFF]] ^ _TD3[sbox[v & 0xFF]]
                for v in block
            ]
        dk.extend(block)
    return dk, rounds


def _aes_cbc_decrypt_pure(key: bytes, iv: bytes, data: bytes) -> bytes:
    if len(data) % 16:
        raise ValueError("AES-CBC ciphertext length must be a multiple of 16")
    dk, rounds = _aes_expand_decryption_key(key)
    td0, td1, td2, td3, si = _TD0, _TD1, _TD2, _TD3, _INV_SBOX
    unpack = struct.Struct(">4I").unpack_from
    pack = struct.Struct(">4I").pack
    p0, p1, p2, p3 = unpack(iv)
    out = bytearray(len(data))
    last = 4 * rounds
    for off in range(0, len(data), 16):
        c0, c1, c2, c3 = unpack(data, off)
        s0 = c0 ^ dk[0]
        s1 = c1 ^ dk[1]
        s2 = c2 ^ dk[2]
        s3 = c3 ^ dk[3]
        k = 4
        while k < last:
            t0 = td0[s0 >> 24] ^ td1[(s3 >> 16) & 255] ^ td2[(s2 >> 8) & 255] ^ td3[s1 & 255] ^ dk[k]
            t1 = td0[s1 >> 24] ^ td1[(s0 >> 16) & 255] ^ td2[(s3 >> 8) & 255] ^ td3[s2 & 255] ^ dk[k + 1]
            t2 = td0[s2 >> 24] ^ td1[(s1 >> 16) & 255] ^ td2[(s0 >> 8) & 255] ^ td3[s3 & 255] ^ dk[k + 2]
            t3 = td0[s3 >> 24] ^ td1[(s2 >> 16) & 255] ^ td2[(s1 >> 8) & 255] ^ td3[s0 & 255] ^ dk[k + 3]
            s0, s1, s2, s3 = t0, t1, t2, t3
            k += 4
        o0 = ((si[s0 >> 24] << 24) | (si[(s3 >> 16) & 255] << 16) | (si[(s2 >> 8) & 255] << 8) | si[s1 & 255]) ^ dk[last]
        o1 = ((si[s1 >> 24] << 24) | (si[(s0 >> 16) & 255] << 16) | (si[(s3 >> 8) & 255] << 8) | si[s2 & 255]) ^ dk[last + 1]
        o2 = ((si[s2 >> 24] << 24) | (si[(s1 >> 16) & 255] << 16) | (si[(s0 >> 8) & 255] << 8) | si[s3 & 255]) ^ dk[last + 2]
        o3 = ((si[s3 >> 24] << 24) | (si[(s2 >> 16) & 255] << 16) | (si[(s1 >> 8) & 255] << 8) | si[s0 & 255]) ^ dk[last + 3]
        out[off:off + 16] = pack(o0 ^ p0, o1 ^ p1, o2 ^ p2, o3 ^ p3)
        p0, p1, p2, p3 = c0, c1, c2, c3
    return bytes(out)


# =============================================================================
# DES / Triple-DES (FIPS 46-3), decryption only
# =============================================================================

_IP = (58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4,
       62, 54, 46, 38, 30, 22, 14, 6, 64, 56, 48, 40, 32, 24, 16, 8,
       57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3,
       61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7)
_FP = (40, 8, 48, 16, 56, 24, 64, 32, 39, 7, 47, 15, 55, 23, 63, 31,
       38, 6, 46, 14, 54, 22, 62, 30, 37, 5, 45, 13, 53, 21, 61, 29,
       36, 4, 44, 12, 52, 20, 60, 28, 35, 3, 43, 11, 51, 19, 59, 27,
       34, 2, 42, 10, 50, 18, 58, 26, 33, 1, 41, 9, 49, 17, 57, 25)
_P = (16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10,
      2, 8, 24, 14, 32, 27, 3, 9, 19, 13, 30, 6, 22, 11, 4, 25)
_PC1 = (57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18,
        10, 2, 59, 51, 43, 35, 27, 19, 11, 3, 60, 52, 44, 36,
        63, 55, 47, 39, 31, 23, 15, 7, 62, 54, 46, 38, 30, 22,
        14, 6, 61, 53, 45, 37, 29, 21, 13, 5, 28, 20, 12, 4)
_PC2 = (14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10,
        23, 19, 12, 4, 26, 8, 16, 7, 27, 20, 13, 2,
        41, 52, 31, 37, 47, 55, 30, 40, 51, 45, 33, 48,
        44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32)
_SHIFTS = (1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1)
_SBOXES = (
    (14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7, 0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8,
     4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0, 15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13),
    (15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10, 3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5,
     0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15, 13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9),
    (10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8, 13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1,
     13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7, 1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12),
    (7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15, 13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9,
     10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4, 3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14),
    (2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9, 14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6,
     4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14, 11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3),
    (12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11, 10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8,
     9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6, 4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13),
    (4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1, 13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6,
     1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2, 6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12),
    (13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7, 1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2,
     7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8, 2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11),
)


def _permute(value: int, table, in_bits: int) -> int:
    out = 0
    for pos in table:
        out = (out << 1) | ((value >> (in_bits - pos)) & 1)
    return out


def _byte_permutation_tables(table):
    """Precompute a 64-bit permutation as 8 tables of 256 partial results."""
    tables = []
    for byte_index in range(8):
        shift = 56 - 8 * byte_index
        tables.append([_permute(b << shift, table, 64) for b in range(256)])
    return tables


_IP_TABLES = _byte_permutation_tables(_IP)
_FP_TABLES = _byte_permutation_tables(_FP)


def _build_sp_tables():
    """S-box i output placed in its nibble and passed through P, per 6-bit input."""
    sp = []
    for i, box in enumerate(_SBOXES):
        entries = []
        for six in range(64):
            row = ((six >> 4) & 2) | (six & 1)
            col = (six >> 1) & 0xF
            nibble = box[row * 16 + col]
            entries.append(_permute(nibble << (28 - 4 * i), _P, 32))
        sp.append(entries)
    return sp


_SP = _build_sp_tables()


def _des_subkeys(key8: bytes, decrypt: bool):
    k = int.from_bytes(key8, "big")
    cd = _permute(k, _PC1, 64)
    c, d = cd >> 28, cd & 0xFFFFFFF
    keys = []
    for shift in _SHIFTS:
        c = ((c << shift) | (c >> (28 - shift))) & 0xFFFFFFF
        d = ((d << shift) | (d >> (28 - shift))) & 0xFFFFFFF
        sub = _permute((c << 28) | d, _PC2, 56)
        keys.append(tuple((sub >> (42 - 6 * j)) & 0x3F for j in range(8)))
    if decrypt:
        keys.reverse()
    return keys


def _apply_perm(tables, v: int) -> int:
    return (tables[0][v >> 56] | tables[1][(v >> 48) & 255] | tables[2][(v >> 40) & 255]
            | tables[3][(v >> 32) & 255] | tables[4][(v >> 24) & 255] | tables[5][(v >> 16) & 255]
            | tables[6][(v >> 8) & 255] | tables[7][v & 255])


def _des_rounds(left: int, right: int, subkeys):
    sp0, sp1, sp2, sp3, sp4, sp5, sp6, sp7 = _SP
    for k0, k1, k2, k3, k4, k5, k6, k7 in subkeys:
        # Expansion E: windows of 6 bits over R rotated right by one, doubled for wrap-around.
        r1 = ((right >> 1) | (right << 31)) & 0xFFFFFFFF
        x = (r1 << 32) | r1
        f = (sp0[((x >> 58) & 63) ^ k0] | sp1[((x >> 54) & 63) ^ k1] | sp2[((x >> 50) & 63) ^ k2]
             | sp3[((x >> 46) & 63) ^ k3] | sp4[((x >> 42) & 63) ^ k4] | sp5[((x >> 38) & 63) ^ k5]
             | sp6[((x >> 34) & 63) ^ k6] | sp7[((x >> 30) & 63) ^ k7])
        left, right = right, left ^ f
    return left, right


def _tdes_cbc_decrypt_pure(key: bytes, iv: bytes, data: bytes) -> bytes:
    if len(key) != 24:
        raise ValueError("Triple-DES key must be 24 bytes")
    if len(data) % 8:
        raise ValueError("3DES-CBC ciphertext length must be a multiple of 8")
    # EDE decryption: D(K3) -> E(K2) -> D(K1)
    k3 = _des_subkeys(key[16:24], True)
    k2 = _des_subkeys(key[8:16], False)
    k1 = _des_subkeys(key[0:8], True)
    ip, fp = _IP_TABLES, _FP_TABLES
    prev = int.from_bytes(iv, "big")
    out = bytearray(len(data))
    for off in range(0, len(data), 8):
        c = int.from_bytes(data[off:off + 8], "big")
        v = c
        for subkeys in (k3, k2, k1):
            v = _apply_perm(ip, v)
            left, right = _des_rounds(v >> 32, v & 0xFFFFFFFF, subkeys)
            v = _apply_perm(fp, (right << 32) | left)
        out[off:off + 8] = (v ^ prev).to_bytes(8, "big")
        prev = c
    return bytes(out)


# =============================================================================
# Backend selection
# =============================================================================

_accelerated = None
if os.environ.get("PYSQLCE_PURE_CRYPTO", "") not in ("1", "true", "yes"):
    try:  # pragma: no cover - depends on environment
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        try:
            from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES as _TripleDES
        except ImportError:  # older cryptography versions
            _TripleDES = algorithms.TripleDES

        def _aes_fast(key, iv, data):
            d = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
            return d.update(data) + d.finalize()

        def _tdes_fast(key, iv, data):
            d = Cipher(_TripleDES(key), modes.CBC(iv)).decryptor()
            return d.update(data) + d.finalize()

        _accelerated = (_aes_fast, _tdes_fast)
    except Exception:  # noqa: BLE001
        _accelerated = None


def backend_name() -> str:
    return "cryptography" if _accelerated else "pure-python"


def aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    if _accelerated:
        return _accelerated[0](bytes(key), bytes(iv), bytes(data))
    return _aes_cbc_decrypt_pure(bytes(key), bytes(iv), bytes(data))


def tdes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    if _accelerated:
        return _accelerated[1](bytes(key), bytes(iv), bytes(data))
    return _tdes_cbc_decrypt_pure(bytes(key), bytes(iv), bytes(data))
