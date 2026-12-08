import os

import pytest

from pysqlce import _crypto as C


def test_aes_fips197_vectors():
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    assert C._aes_cbc_decrypt_pure(bytes(range(16)), bytes(16), bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")) == pt
    assert C._aes_cbc_decrypt_pure(bytes(range(32)), bytes(16), bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")) == pt


def test_des_known_vector_through_tdes():
    # Classic DES example; 3DES with K1 = K2 = K3 degenerates to single DES.
    key = bytes.fromhex("133457799BBCDFF1") * 3
    ct = bytes.fromhex("85E813540F0AB405")
    assert C._tdes_cbc_decrypt_pure(key, bytes(8), ct) == bytes.fromhex("0123456789ABCDEF")


def test_cbc_chaining():
    # Two identical plaintext blocks must decrypt correctly with a non-zero IV.
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key, iv = os.urandom(16), os.urandom(16)
    pt = b"A" * 64
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    assert C._aes_cbc_decrypt_pure(key, iv, enc.update(pt) + enc.finalize()) == pt


@pytest.mark.parametrize("key_len", [16, 32])
def test_aes_matches_cryptography(key_len):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    for _ in range(5):
        key, iv, pt = os.urandom(key_len), os.urandom(16), os.urandom(4080)
        enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        assert C._aes_cbc_decrypt_pure(key, iv, enc.update(pt) + enc.finalize()) == pt


def test_tdes_matches_cryptography():
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    try:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    except ImportError:
        from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
    for _ in range(3):
        key, iv, pt = os.urandom(24), os.urandom(8), os.urandom(4080)
        enc = Cipher(TripleDES(key), modes.CBC(iv)).encryptor()
        assert C._tdes_cbc_decrypt_pure(key, iv, enc.update(pt) + enc.finalize()) == pt
