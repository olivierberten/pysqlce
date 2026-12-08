import pysqlce
from conftest import sample


def test_umbraco_large_file_and_altered_table():
    db = pysqlce.open(sample("UmbracoSqlCe.sdf"))
    # 12k pages: needs every Map B range of the logical page map.
    assert len(db.tables()) == 86
    for table in db.tables():
        assert sum(1 for _ in db.rows(table)) == db.row_count(table)
    # cmsPropertyData had a column added by ALTER TABLE: old rows are shorter.
    rows = list(db.rows("cmsPropertyData"))
    assert len(rows) == 6178
    assert all("dataDecimal" in r for r in rows)
    xml = next(db.rows("cmsContentXml"))["xml"]
    assert xml.lstrip().startswith("<")


def test_composite_foreign_key():
    db = pysqlce.open(sample("composite_foreign_key.sdf"))
    fk = db.table_info("Product").foreign_keys[0]
    assert fk.columns == ("OwnerId1", "OwnerId2") and fk.ref_columns == ("OwnerId1", "OwnerId2")


def test_sqlce35_empty_database():
    db = pysqlce.open(sample("SqlCe35AddinStore.sdf"))
    assert db.format_version == pysqlce.FormatVersion.SQLCE_35
    assert db.tables() == []
