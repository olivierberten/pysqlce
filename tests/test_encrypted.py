import pytest

import pysqlce

pytest.importorskip("cryptography")
from sdf_encrypt import encrypt_sdf  # noqa: E402

MODES = [
    (1, pysqlce.EncryptionMode.TRIPLE_DES_SHA1),
    (2, pysqlce.EncryptionMode.AES128_SHA1),
    (3, pysqlce.EncryptionMode.AES128_SHA256),
    (4, pysqlce.EncryptionMode.AES256_SHA512),
]


@pytest.fixture(scope="module")
def plain(request):
    from conftest import sample
    return open(sample("Northwind.sdf"), "rb").read()


@pytest.mark.parametrize("raw_mode,mode", MODES)
def test_encrypted_roundtrip(plain, raw_mode, mode):
    encrypted = encrypt_sdf(plain, "s3cr3t-Pass", raw_mode)
    assert pysqlce.SqlceDatabase.read_encryption_mode(encrypted) == mode
    with pytest.raises(pysqlce.InvalidPasswordError):
        pysqlce.open(encrypted)
    with pytest.raises(pysqlce.InvalidPasswordError):
        pysqlce.open(encrypted, "wrong")
    assert pysqlce.SqlceDatabase.verify_password(encrypted, "s3cr3t-Pass")
    assert pysqlce.SqlceDatabase.verify_password(encrypted, "s3cr3t-Pass", mode)
    db = pysqlce.open(encrypted, "s3cr3t-Pass")
    reference = pysqlce.open(plain)
    assert db.resolved_encryption_mode == mode
    for table in reference.tables():
        assert list(db.rows(table)) == list(reference.rows(table))
    decrypted = db.export_decrypted()
    assert decrypted[4096:] == plain[4096:]
    assert pysqlce.open(decrypted).read_table("Shippers") == reference.read_table("Shippers")


def test_non_ascii_password(plain):
    encrypted = encrypt_sdf(plain, "mötdepasse-ខ្មែរ", 4)
    assert pysqlce.open(encrypted, "mötdepasse-ខ្មែរ").row_count("Orders") == 830


def test_pure_python_backend(plain, monkeypatch):
    from pysqlce import _crypto
    monkeypatch.setattr(_crypto, "_accelerated", None)
    assert _crypto.backend_name() == "pure-python"
    encrypted = encrypt_sdf(plain, "pw", 2)
    db = pysqlce.open(encrypted, "pw")
    assert db.read_table("Shippers")[2]["CompanyName"] == "Federal Shipping"
