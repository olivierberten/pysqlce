import datetime
import io
import json
import sqlite3
from decimal import Decimal

import pytest

import pysqlce
from pysqlce.export import to_csv, to_json, to_sqlite

EXPECTED_COUNTS = {
    "Categories": 8, "CustomerCustomerDemo": 0, "CustomerDemographics": 0, "Customers": 91,
    "EmployeeTerritories": 49, "Employees": 9, "Order Details": 2155, "Orders": 830, "Products": 77,
    "Region": 4, "Shippers": 3, "Suppliers": 29, "Territories": 53,
}


@pytest.fixture
def db(northwind_path):
    with pysqlce.open(northwind_path) as database:
        yield database


def test_metadata(db):
    assert db.format_version == pysqlce.FormatVersion.SQLCE_40
    assert db.encryption_mode == pysqlce.EncryptionMode.NONE
    assert db.tables() == sorted(EXPECTED_COUNTS)
    for table, count in EXPECTED_COUNTS.items():
        assert db.row_count(table) == count
        assert sum(1 for _ in db.rows(table)) == count


def test_values_and_types(db):
    shippers = db.read_table("Shippers")
    assert shippers[0] == {"ShipperID": 1, "CompanyName": "Speedy Express", "Phone": "(503) 555-9831"}
    order = next(db.rows("Orders"))
    assert order["OrderID"] == 10248
    assert order["OrderDate"] == datetime.datetime(1996, 7, 4)
    assert order["Freight"] == Decimal("32.38")
    assert order["ShipRegion"] is None
    detail = next(db.rows("Order Details"))
    assert detail == {"OrderID": 10248, "ProductID": 11, "UnitPrice": Decimal("14.0000"), "Quantity": 12, "Discount": 0.0}
    customer = next(r for r in db.rows("Customers") if r["CustomerID"] == "ANTON")
    assert customer["CompanyName"] == "Antonio Moreno Taquería"  # non-ASCII text
    product = next(db.rows("Products"))
    assert product["Discontinued"] is False


def test_lobs(db):
    category = next(db.rows("Categories"))
    assert isinstance(category["Description"], str)
    assert isinstance(category["Picture"], bytes) and len(category["Picture"]) > 10000
    lazy = next(db.rows("Categories", lazy_lobs=True))
    assert isinstance(lazy["Picture"], pysqlce.Lob)
    assert b"".join(lazy["Picture"].chunks()) == category["Picture"]
    assert len(lazy["Picture"]) == len(category["Picture"])


def test_schema_and_ddl(db):
    info = db.table_info("Order Details")
    assert info.primary_key == ("OrderID", "ProductID")
    assert [c.nullable for c in info.columns] == [False] * 5
    assert {(f.ref_table, f.columns) for f in info.foreign_keys} == {("Orders", ("OrderID",)), ("Products", ("ProductID",))}
    orders = db.table_info("Orders")
    assert orders.columns[0].identity and not orders.columns[1].identity
    assert orders.columns[7].default == "((0))"
    assert ("ShipVia",) in [f.columns for f in orders.foreign_keys]
    assert "CREATE TABLE [Customers]" in db.ddl()
    products = db.schema("Products")
    assert products[1].sql_type == "nvarchar(40)"


def test_csv_and_json(db):
    buf = io.StringIO()
    assert to_csv(db, "Shippers", buf) == 3
    assert buf.getvalue().splitlines()[1] == "1,Speedy Express,(503) 555-9831"
    buf = io.StringIO()
    to_json(db, "Orders", buf, limit=2)
    data = json.loads(buf.getvalue())
    assert data[0]["Freight"] == "32.3800" and data[0]["OrderDate"].startswith("1996-07-04")


def test_sqlite_export(db, tmp_path):
    out = tmp_path / "nw.db"
    to_sqlite(db, str(out))
    con = sqlite3.connect(str(out))
    for table, count in EXPECTED_COUNTS.items():
        assert con.execute('SELECT COUNT(*) FROM "%s"' % table).fetchone()[0] == count
    assert con.execute('SELECT SUM(Quantity) FROM "Order Details"').fetchone()[0] == 51317
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    con.close()


def test_open_from_bytes_and_fileobj(northwind_path):
    data = open(northwind_path, "rb").read()
    assert pysqlce.open(data).row_count("Orders") == 830
    with open(northwind_path, "rb") as fh:
        assert len(pysqlce.open(fh).read_table("Region")) == 4


def test_unknown_table(db):
    with pytest.raises(KeyError):
        db.schema("Nope")


def test_invalid_files(tmp_path):
    with pytest.raises(pysqlce.InvalidSdfError):
        pysqlce.open(b"x" * 100)
    with pytest.raises(pysqlce.SqlceError):
        pysqlce.open(bytes(4096 * 3))


def test_cli(northwind_path, tmp_path, capsys):
    from pysqlce.cli import main
    assert main(["info", northwind_path]) == 0
    assert "Order Details" in capsys.readouterr().out
    assert main(["dump", northwind_path, "Region", "-f", "jsonl"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 4
    assert main(["sqlite", northwind_path, str(tmp_path / "x.db")]) == 0
    assert main(["export", northwind_path, str(tmp_path / "csv")]) == 0
    assert (tmp_path / "csv" / "Order Details.csv").exists()
    assert (tmp_path / "csv" / "schema.sql").exists()


def test_unreadable_lob_can_be_skipped(northwind_path, monkeypatch):
    import pysqlce._pages as P
    db = pysqlce.open(northwind_path)
    lob = next(db.rows("Categories", lazy_lobs=True))["Picture"]
    victim = {p: l for l, p in db._page_map._map.items()}[lob._pages[1]]
    original = P.PageMap._build

    def broken(self):
        original(self)
        self._map.pop(victim, None)

    monkeypatch.setattr(P.PageMap, "_build", broken)
    db = pysqlce.open(northwind_path)
    with pytest.raises(pysqlce.InvalidSdfError):
        list(db.rows("Categories"))
    rows = list(db.rows("Categories", on_lob_error="null"))
    assert len(rows) == 8 and rows[0]["Picture"] is None and rows[1]["Picture"] is not None
    assert db.lob_errors[0]["table"] == "Categories" and db.lob_errors[0]["column"] == "Picture"


def test_continuation_on_page_with_other_owner_is_still_followed(northwind_path):
    """A continuation fragment on a page whose owner byte differs is followed (not silently dropped)."""
    from pysqlce._pages import page_rows
    data = bytearray(open(northwind_path, "rb").read())
    db = pysqlce.open(bytes(data))
    expected = {t: list(db.rows(t)) for t in db.tables()}
    targets = set()
    for table in db._tables.values():
        for p in table.data_pages:
            for s in page_rows(db._storage.page(p)):
                if s.continuation_page is not None:
                    targets.add(db._page_map.physical(s.continuation_page))
    assert targets
    for physical in targets:
        data[physical * 4096 + 16] ^= 0x55  # corrupt the owner object id of the target page
    db2 = pysqlce.open(bytes(data))
    for table, rows in expected.items():
        assert list(db2.rows(table)) == rows
    stats = db2.read_stats()
    assert any(k.startswith("continuation followed despite owner") for k in stats)
