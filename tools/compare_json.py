#!/usr/bin/env python3
"""Compare a .sdf read by pysqlce with an earlier JSON export of the same database.

Expected JSON shape (e.g. produced with adodbapi on Windows):

    {"Table": [[v1, v2, ...], [v1, v2, ...]], "OtherTable": [...]}

Rows are lists in column order. Rows are matched by primary key (from the
.sdf catalog), or by the first column when the table has none.

Usage:
    python3 compare_json.py base.sdf export.json [--password PW] [--show] [--max 10]
    python3 compare_json.py base.sdf export.json --by-content [--ignore col1,col2]

--by-content ignores the key and every column ending in "_id" (renumbered ids
between two versions of a database) and compares the remaining values as
multisets: it reports how many rows exist identically on both sides.

By default the report shows only keys, column names, lengths and the position
of the first difference, never the values themselves; add --show to print them.
"""

import argparse
import base64
import collections
import datetime as dt
import getpass
import json
import os
import sys
import uuid
from decimal import Decimal

try:
    import pysqlce
except ImportError:  # running from the source tree
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
    import pysqlce


def parse_datetime(text):
    t = text.strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y",
                "%m/%d/%Y %H:%M:%S", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(t, fmt)
        except ValueError:
            pass
    return None


def same(sdf_value, json_value):
    """Return (equal, kind) where kind describes a tolerated difference."""
    if sdf_value == json_value and type(sdf_value) is type(json_value):
        return True, None
    if sdf_value is None or json_value is None:
        if (sdf_value in (None, "") and json_value in (None, "")):
            return True, "NULL vs empty string"
        return False, "NULL on one side"
    if isinstance(sdf_value, bool):
        return sdf_value == bool(json_value) and json_value in (0, 1, True, False), None
    if isinstance(sdf_value, (int, float, Decimal)) and not isinstance(sdf_value, bool):
        try:
            return abs(float(sdf_value) - float(json_value)) <= 1e-6 * max(1.0, abs(float(sdf_value))), None
        except (TypeError, ValueError):
            return False, "type"
    if isinstance(sdf_value, dt.datetime):
        other = parse_datetime(str(json_value))
        if other is None:
            return False, "unparsed datetime"
        return abs((sdf_value - other).total_seconds()) < 0.004, None
    if isinstance(sdf_value, uuid.UUID):
        return str(sdf_value).lower() == str(json_value).strip("{}").lower(), None
    if isinstance(sdf_value, bytes):
        candidates = {sdf_value.hex(), "0x" + sdf_value.hex(), base64.b64encode(sdf_value).decode()}
        return str(json_value).lower() in {c.lower() for c in candidates} or json_value == list(sdf_value), None
    if isinstance(sdf_value, str) and isinstance(json_value, str):
        if sdf_value.rstrip() == json_value.rstrip():
            return True, "trailing spaces"
        if sdf_value.replace("\r\n", "\n") == json_value.replace("\r\n", "\n"):
            return True, "line endings"
        return False, None
    return str(sdf_value) == str(json_value), None


def normalize(value):
    """Canonical form used by --by-content."""
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (int, float, Decimal)):
        f = float(value)
        return str(int(f)) if f == int(f) else repr(round(f, 6))
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, uuid.UUID):
        return str(value).lower()
    if isinstance(value, bytes):
        return value.hex()
    text = str(value).replace("\r\n", "\n").rstrip()
    parsed = parse_datetime(text) if len(text) >= 10 and text[4:5] == "-" else None
    return parsed.strftime("%Y-%m-%d %H:%M:%S") if parsed else text


def compare_by_content(db, exported, table, ignore, show, max_examples):
    columns = db.columns(table)
    info = db.table_info(table)
    skipped = set(info.primary_key) | {c for c in columns if c.lower().endswith("_id")} | set(ignore)
    keep = [i for i, c in enumerate(columns) if c not in skipped]
    sdf_rows = collections.Counter(tuple(normalize(r[i]) for i in keep) for r in db.iter_tuples(table))
    json_rows = collections.Counter(tuple(normalize(r[i]) if i < len(r) else "" for i in keep) for r in exported[table])
    common = sum((sdf_rows & json_rows).values())
    only_sdf = sdf_rows - json_rows
    only_json = json_rows - sdf_rows
    n_sdf, n_json = sum(sdf_rows.values()), sum(json_rows.values())
    print("== %s: %d rows (.sdf) / %d (JSON), compared on %d columns (ignored: %s)" % (
        table, n_sdf, n_json, len(keep), ", ".join(c for c in columns if c in skipped) or "-"))
    print("    identical on both sides   %8d  (%.2f%% of .sdf rows)" % (common, 100.0 * common / max(1, n_sdf)))
    print("    only in .sdf              %8d" % sum(only_sdf.values()))
    print("    only in JSON              %8d" % sum(only_json.values()))
    if show:
        for label, rows in ((".sdf", only_sdf), ("JSON", only_json)):
            for row in list(rows)[:max_examples]:
                print("      only in %s: %r" % (label, dict(zip([columns[i] for i in keep], row))))
    return not only_sdf and not only_json


def first_difference(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return min(len(a), len(b))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sdf")
    ap.add_argument("json")
    ap.add_argument("-p", "--password")
    ap.add_argument("--show", action="store_true", help="print the differing values")
    ap.add_argument("--max", type=int, default=10, help="examples shown per table")
    ap.add_argument("--by-content", action="store_true",
                    help="match rows by content, ignoring keys and *_id columns")
    ap.add_argument("--ignore", default="", help="extra comma-separated columns to ignore with --by-content")
    args = ap.parse_args()

    password = args.password
    if password is None and pysqlce.SqlceDatabase.read_encryption_mode(args.sdf) != pysqlce.EncryptionMode.NONE:
        password = getpass.getpass("Password: ")
    db = pysqlce.open(args.sdf, password)
    with open(args.json, encoding="utf-8") as fh:
        exported = json.load(fh)

    all_ok = True
    # Table names are case-insensitive in SQL Server Compact: "Personen" in the
    # .sdf and "personen" in the JSON are the same table.
    json_by_fold = {}
    for name in exported:
        if name.casefold() in json_by_fold:
            print("warning: JSON has two tables differing only by case: %s / %s"
                  % (json_by_fold[name.casefold()], name))
        json_by_fold[name.casefold()] = name
    sdf_by_fold = {name.casefold(): name for name in db.tables()}
    for folded in sorted(set(sdf_by_fold) | set(json_by_fold)):
        if folded not in json_by_fold:
            print("== %s: missing from the JSON export" % sdf_by_fold[folded])
            all_ok = False
            continue
        if folded not in sdf_by_fold:
            print("== %s: missing from the .sdf" % json_by_fold[folded])
            all_ok = False
            continue
        table = sdf_by_fold[folded]
        if json_by_fold[folded] != table:
            exported[table] = exported[json_by_fold[folded]]
        if args.by_content:
            all_ok &= compare_by_content(db, exported, table, [c for c in args.ignore.split(",") if c],
                                         args.show, args.max)
            continue
        columns = db.columns(table)
        info = db.table_info(table)
        key_idx = [columns.index(c) for c in info.primary_key] or [0]
        key_names = [columns[i] for i in key_idx]

        def key_of(row):
            return tuple(str(row[i]) for i in key_idx)

        json_rows = {}
        duplicates = 0
        width_problems = 0
        for row in exported[table]:
            if len(row) != len(columns):
                width_problems += 1
            k = key_of(row)
            if k in json_rows:
                duplicates += 1
            json_rows[k] = row

        counts = collections.Counter()
        tolerated = collections.Counter()
        examples = []
        seen = set()
        n_sdf = 0
        for row in db.iter_tuples(table):
            n_sdf += 1
            k = key_of(row)
            seen.add(k)
            other = json_rows.get(k)
            if other is None:
                counts["rows only in .sdf"] += 1
                continue
            for i, name in enumerate(columns):
                if i >= len(other):
                    break
                ok, kind = same(row[i], other[i])
                if ok:
                    if kind:
                        tolerated["%s: %s" % (name, kind)] += 1
                    continue
                counts["column %s differs" % name] += 1
                if len(examples) < args.max:
                    a, b = row[i], other[i]
                    if isinstance(a, str) and isinstance(b, str):
                        desc = "lengths %d (.sdf) / %d (json), first difference at char %d" % (
                            len(a), len(b), first_difference(a, b))
                    else:
                        desc = "types %s (.sdf) / %s (json)" % (type(a).__name__, type(b).__name__)
                    if args.show:
                        desc += "\n        .sdf: %r\n        json: %r" % (a, b)
                    examples.append("    %s=%s  %s: %s" % ("/".join(key_names), "/".join(k), name, desc))
        only_json = sum(1 for k in json_rows if k not in seen)
        if only_json:
            counts["rows only in JSON"] += only_json

        ok = not counts and not width_problems and not duplicates
        all_ok &= ok
        print("== %s: %d rows (.sdf) / %d rows (JSON), key %s -> %s" % (
            table, n_sdf, len(exported[table]), "+".join(key_names), "IDENTICAL" if ok else "DIFFERENCES"))
        if width_problems:
            print("    %d JSON rows do not have %d values" % (width_problems, len(columns)))
        if duplicates:
            print("    %d duplicate keys in JSON (rows matched by %s may be ambiguous)" % (duplicates, "+".join(key_names)))
        for what, n in counts.most_common():
            print("    %-50s %d" % (what, n))
        for what, n in tolerated.most_common():
            print("    (tolerated) %-38s %d" % (what, n))
        for line in examples:
            print(line)
    print("\nRESULT:", "everything matches" if all_ok else "differences found")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
