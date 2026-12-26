"""SQL Server Compact identifiers are case-insensitive; pysqlce follows suit."""
import io
import json
import pickle
import sqlite3

import pytest

import pysqlce
from pysqlce.export import to_csv, to_sqlite


@pytest.fixture
def db(northwind_path):
    with pysqlce.open(northwind_path) as database:
        yield database


def test_table_names_ignore_case(db):
    assert db.has_table("order details") and db.has_table("ORDER DETAILS")
    assert not db.has_table("nope")
    assert db.table_name("order details") == "Order Details"
    assert db.row_count("orders") == db.row_count("Orders") == 830
    assert db.columns("SHIPPERS") == ["ShipperID", "CompanyName", "Phone"]
    assert list(db.rows("shippers")) == list(db.rows("Shippers"))
    assert db.table_info("customers").name == "Customers"
    assert db.ddl("region").startswith("CREATE TABLE [Region]")
    with pytest.raises(KeyError):
        db.rows("nope").__next__()


def test_row_keys_ignore_case(db):
    row = next(db.rows("Shippers"))
    assert isinstance(row, dict) and isinstance(row, pysqlce.Row)
    assert row["companyname"] == row["COMPANYNAME"] == row["CompanyName"] == "Speedy Express"
    assert row.get("phone") == "(503) 555-9831" and row.get("nope", 42) == 42
    assert "shipperid" in row and "nope" not in row
    assert list(row) == ["ShipperID", "CompanyName", "Phone"]  # stored spelling is kept
    assert row == {"ShipperID": 1, "CompanyName": "Speedy Express", "Phone": "(503) 555-9831"}
    with pytest.raises(KeyError):
        row["nope"]
    assert pickle.loads(pickle.dumps(row))["companyname"] == "Speedy Express"
    assert json.loads(json.dumps(row)) == dict(row)


def test_full_width_forms_match_in_column_names_only():
    row = pysqlce.Row({"CompanyName": "x"})
    assert row["ＣＯＭＰＡＮＹＮＡＭＥ"] == "x" and "ｃｏｍｐａｎｙｎａｍｅ" in row
    from pysqlce.types import fold_name
    assert fold_name("ＯＲＤＥＲＳ") != fold_name("Orders")  # table names keep their width


def test_exports_accept_any_case(db, tmp_path):
    buf = io.StringIO()
    assert to_csv(db, "shippers", buf) == 3
    out = tmp_path / "x.db"
    to_sqlite(db, str(out), ["orders", "CUSTOMERS", "employees", "Shippers"])
    con = sqlite3.connect(str(out))
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    assert names == ["Customers", "Employees", "Orders", "Shippers"]  # stored spelling
    fks = {r[2] for r in con.execute("PRAGMA foreign_key_list(Orders)")}
    assert fks == {"Customers", "Employees", "Shippers"}


def test_catalog_references_with_other_case(northwind_path, monkeypatch):
    """Columns, indexes and foreign keys whose catalog rows spell the table differently still attach."""
    import pysqlce._catalog as C
    original = C.decode_catalog_row

    def recased(raw):
        row = original(raw)
        if row is not None and row.object_type != C.TABLE:
            for key in ("SysObjectOwner", "SysConstraintTargetTable", "SysConstraintIndex", "SysConstraintTargetIndex"):
                if isinstance(row.values.get(key), str):
                    row.values[key] = row.values[key].upper()
        return row

    reference = pysqlce.open(northwind_path).table_info("Order Details")
    monkeypatch.setattr(C, "decode_catalog_row", recased)
    info = pysqlce.open(northwind_path).table_info("Order Details")
    assert info.columns == reference.columns
    assert info.primary_key == reference.primary_key == ("OrderID", "ProductID")
    assert {f.ref_table for f in info.foreign_keys} == {"Orders", "Products"}
    assert {f.ref_columns for f in info.foreign_keys} == {("OrderID",), ("ProductID",)}


def test_cli_table_argument_any_case(northwind_path, capsys):
    from pysqlce.cli import main
    assert main(["dump", northwind_path, "region", "-f", "jsonl"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 4
    assert main(["schema", northwind_path, "ORDER DETAILS"]) == 0
    assert "CREATE TABLE [Order Details]" in capsys.readouterr().out
