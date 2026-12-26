"""pysqlce.compat must behave like the ``sqlce`` package (boykopovar/sqlce).

The API checks run everywhere. The comparisons with the real package run
only when ``sqlce`` is installed (``pip install sqlce``).
"""
import datetime
import uuid
from decimal import Decimal

import pytest

import pysqlce.compat as compat
from conftest import sample

SAMPLES = ["Northwind.sdf", "composite_foreign_key.sdf", "SqlCe35AddinStore.sdf"]
# Needs sqlce >= 0.3.3, which reads rows written before ALTER TABLE ADD.
SAMPLES_033 = ["UmbracoSqlCe.sdf"]


def _sqlce_version():
    from importlib.metadata import version
    return tuple(int(p) for p in version("sqlce").split(".")[:3])


def _require_sqlce(minimum=(0, 3, 0)):
    sqlce = pytest.importorskip("sqlce")
    if _sqlce_version() < minimum:
        pytest.skip("needs sqlce >= %s" % ".".join(map(str, minimum)))
    return sqlce
SQLCE_API = {
    "SqlceDatabase": ["list_tables", "table_schema", "read_table", "iterate_table", "row_count",
                      "get_encryption_mode", "resolved_encryption_mode", "get_format_version",
                      "export_decrypted", "get_encryption_mode_from_file", "get_format_version_from_file",
                      "verify_password", "verify_password_with_mode"],
    "ColumnSchema": ["ordinal", "name", "type_name", "declared_size", "precision", "scale"],
    "LazyLob": ["read", "read_chunks"],
}


def test_api_surface():
    for name in ["ColumnSchema", "ColumnValue", "EncryptionMode", "FormatVersion", "InvalidPasswordError",
                 "InvalidSdfError", "LazyLob", "Row", "SqlceDatabase", "TableRowIterator",
                 "UnsupportedEncryptionModeError"]:
        assert hasattr(compat, name), name
    for cls, members in SQLCE_API.items():
        for member in members:
            assert hasattr(getattr(compat, cls), member), "%s.%s" % (cls, member)
    for exc in (compat.InvalidPasswordError, compat.InvalidSdfError, compat.UnsupportedEncryptionModeError):
        assert issubclass(exc, ValueError)
    assert [m.name for m in compat.EncryptionMode] == [
        "NONE", "TRIPLE_DES_SHA1", "AES128_SHA1", "AES128_SHA256", "AES256_SHA512"]
    assert int(compat.FormatVersion.SQLCE_40) == 4000000


def test_values_and_errors(northwind_path):
    db = compat.SqlceDatabase(northwind_path)
    detail = db.read_table("Order Details")[0]
    assert detail == {"OrderID": 10248, "ProductID": 11, "UnitPrice": 14.0, "Quantity": 12, "Discount": 0.0}
    assert type(detail["UnitPrice"]) is float  # money is a float in sqlce
    category = next(iter(db.iterate_table("Categories")))
    assert isinstance(category["Description"], compat.LazyLob)
    assert repr(category["Picture"]) == "<LazyLob binary length=10746>"
    chunks = category["Picture"].read_chunks()
    assert len(chunks) == 3 and b"".join(chunks) == category["Picture"].read()
    column = db.table_schema("Products")[1]
    assert (column.ordinal, column.name, column.type_name, column.declared_size) == (2, "ProductName", "nvarchar", 40)
    assert db.get_format_version() is compat.FormatVersion.SQLCE_40
    assert db.get_encryption_mode() is compat.EncryptionMode.NONE
    with pytest.raises(IndexError):
        db.row_count("nope")
    with pytest.raises(IndexError):
        db.iterate_table("nope")  # eager, like sqlce
    with pytest.raises(RuntimeError):
        compat.SqlceDatabase("/nonexistent/file.sdf")
    with pytest.raises(compat.InvalidPasswordError):
        compat.SqlceDatabase(northwind_path, "not-encrypted")
    assert compat.SqlceDatabase(northwind_path, "").row_count("Region") == 4
    with pytest.raises(compat.UnsupportedEncryptionModeError):
        compat.SqlceDatabase.verify_password_with_mode(northwind_path, "x", compat.EncryptionMode.NONE)
    assert db.row_count("orders") == 830  # case-insensitive, unlike sqlce


# ----------------------------------------------------------------------------------------------
# Side-by-side comparison with the real package

def _plain(value):
    """Comparable form of a value from either library (LOBs read, exact type kept)."""
    if type(value).__name__ == "LazyLob":
        chunks = list(value.read_chunks())
        return ("LazyLob", repr(value), value.read(), [len(c) for c in chunks], len(value.read_chunks()))
    return (type(value).__name__, value)


def _assert_same_database(ref, ours):
    assert ours.list_tables() == ref.list_tables()
    assert ours.get_format_version().name == ref.get_format_version().name
    assert ours.get_encryption_mode().name == ref.get_encryption_mode().name
    assert ours.resolved_encryption_mode().name == ref.resolved_encryption_mode().name
    for table in ref.list_tables():
        assert [(c.ordinal, c.name, c.type_name, c.declared_size, c.precision, c.scale) for c in ours.table_schema(table)] \
            == [(c.ordinal, c.name, c.type_name, c.declared_size, c.precision, c.scale) for c in ref.table_schema(table)]
        assert ours.row_count(table) == ref.row_count(table)
        ref_rows = [{k: _plain(v) for k, v in r.items()} for r in ref.iterate_table(table)]
        our_rows = [{k: _plain(v) for k, v in r.items()} for r in ours.iterate_table(table)]
        assert [list(r) for r in our_rows] == [list(r) for r in ref_rows], table
        assert our_rows == ref_rows, table
    assert ours.export_decrypted() == ref.export_decrypted()


@pytest.mark.parametrize("name", SAMPLES + SAMPLES_033)
def test_same_as_sqlce(name):
    sqlce = _require_sqlce((0, 3, 3) if name in SAMPLES_033 else (0, 3, 0))
    path = sample(name)
    _assert_same_database(sqlce.SqlceDatabase(path), compat.SqlceDatabase(path))
    assert compat.SqlceDatabase.get_format_version_from_file(path).name == \
        sqlce.SqlceDatabase.get_format_version_from_file(path).name


@pytest.mark.parametrize("mode", [1, 2, 3, 4])
def test_same_as_sqlce_encrypted(mode, tmp_path):
    sqlce = _require_sqlce()
    pytest.importorskip("cryptography")
    from sdf_encrypt import encrypt_sdf
    path = tmp_path / "encrypted.sdf"
    path.write_bytes(encrypt_sdf(open(sample("Northwind.sdf"), "rb").read(), "s3cret", mode))
    path = str(path)
    _assert_same_database(sqlce.SqlceDatabase(path, "s3cret"), compat.SqlceDatabase(path, "s3cret"))
    assert compat.SqlceDatabase.get_encryption_mode_from_file(path).name == \
        sqlce.SqlceDatabase.get_encryption_mode_from_file(path).name
    for password in ("s3cret", "wrong"):
        assert compat.SqlceDatabase.verify_password(path, password) == sqlce.SqlceDatabase.verify_password(path, password)
        for m in ("TRIPLE_DES_SHA1", "AES128_SHA1", "AES128_SHA256", "AES256_SHA512"):
            assert compat.SqlceDatabase.verify_password_with_mode(path, password, compat.EncryptionMode[m]) == \
                sqlce.SqlceDatabase.verify_password_with_mode(path, password, sqlce.EncryptionMode.__members__[m])
    with pytest.raises(sqlce.InvalidPasswordError):
        sqlce.SqlceDatabase(path, "wrong")
    with pytest.raises(compat.InvalidPasswordError):
        compat.SqlceDatabase(path, "wrong")
    with pytest.raises(sqlce.InvalidPasswordError):
        sqlce.SqlceDatabase(path)
    with pytest.raises(compat.InvalidPasswordError):
        compat.SqlceDatabase(path)


def test_name_matching_same_as_sqlce(tmp_path):
    """Table and column lookups (case, ß, full-width forms) match sqlce >= 0.3.3, which follows the engine."""
    sqlce = _require_sqlce((0, 3, 3))
    path = tmp_path / "strasse.sdf"
    path.write_bytes(open(sample("Northwind.sdf"), "rb").read().replace(b"Region", b"Stra\xdfe"))
    path = str(path)
    ref, ours = sqlce.SqlceDatabase(path), compat.SqlceDatabase(path)
    assert "Straße" in ours.list_tables()

    def table_found(db, name):
        try:
            db.row_count(name)
            return True
        except IndexError:
            return False

    for name in ["Straße", "STRASSE", "strasse", "STRAßE", "ＳＴＲＡＳＳＥ", "Strase", "region"]:
        assert table_found(ours, name) == table_found(ref, name), name
    ref_row, our_row = ref.read_table("Straße")[0], ours.read_table("Straße")[0]
    for column in ["StraßeID", "STRASSEID", "straßeid", "ＳＴＲＡＳＳＥＩＤ", "StraseID", "RegionID"]:
        assert (column in our_row) == (column in ref_row), column
        assert our_row.get(column) == ref_row.get(column), column


def test_value_types_match_sqlce_documentation(northwind_path):
    db = compat.SqlceDatabase(northwind_path)
    seen = set()
    for table in db.list_tables():
        for row in db.iterate_table(table):
            for value in row.values():
                seen.add(type(value))
    allowed = {type(None), int, float, bool, str, bytes, datetime.datetime, Decimal, uuid.UUID, compat.LazyLob}
    assert seen <= allowed
