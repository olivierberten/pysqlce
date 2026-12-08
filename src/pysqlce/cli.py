"""Command-line interface: ``pysqlce`` or ``python -m pysqlce``."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import time

from . import __version__
from .database import SqlceDatabase
from .errors import InvalidPasswordError, SqlceError
from ._rows import Lob
from .export import to_csv, to_json, to_sqlite
from .types import EncryptionMode


def _open(args) -> SqlceDatabase:
    password = args.password
    if password is None and os.environ.get("PYSQLCE_PASSWORD"):
        password = os.environ["PYSQLCE_PASSWORD"]
    try:
        return SqlceDatabase(args.file, password)
    except InvalidPasswordError:
        if password is None and sys.stdin.isatty():
            return SqlceDatabase(args.file, getpass.getpass("Password: "))
        raise


def cmd_info(args) -> None:
    with _open(args) as db:
        print("File:        %s" % args.file)
        print("Format:      %s" % db.format_version.name)
        enc = db.encryption_mode
        print("Encryption:  %s" % (enc.name if enc == EncryptionMode.NONE else db.resolved_encryption_mode.name))
        print("Pages:       %d (%d bytes)" % (db.page_count, db.page_count * 4096))
        tables = db.tables()
        print("Tables:      %d" % len(tables))
        width = max((len(t) for t in tables), default=0)
        for t in tables:
            print("  %-*s  %8d rows  %d columns" % (width, t, db.row_count(t), len(db.columns(t))))


def cmd_schema(args) -> None:
    with _open(args) as db:
        print(db.ddl(args.table))


def cmd_dump(args) -> None:
    with _open(args) as db:
        out = open(args.output, "w", encoding="utf-8", newline="") if args.output else sys.stdout
        try:
            if args.format == "csv":
                n = to_csv(db, args.table, out, limit=args.limit, on_lob_error=_lob_mode(args))
            else:
                n = to_json(db, args.table, out, lines=args.format == "jsonl", limit=args.limit,
                            on_lob_error=_lob_mode(args))
        finally:
            if args.output:
                out.close()
        if args.output:
            print("%d rows written to %s" % (n, args.output), file=sys.stderr)
        _report_lob_errors(db)


def _safe_filename(name: str) -> str:
    return re.sub(r"[^\w.\- ]", "_", name)


def cmd_export(args) -> None:
    with _open(args) as db:
        os.makedirs(args.directory, exist_ok=True)
        ext = {"csv": ".csv", "json": ".json", "jsonl": ".jsonl"}[args.format]
        for t in db.tables():
            path = os.path.join(args.directory, _safe_filename(t) + ext)
            with open(path, "w", encoding="utf-8", newline="") as out:
                if args.format == "csv":
                    n = to_csv(db, t, out, on_lob_error=_lob_mode(args))
                else:
                    n = to_json(db, t, out, lines=args.format == "jsonl", on_lob_error=_lob_mode(args))
            print("%-40s %8d rows -> %s" % (t, n, path))
        if args.format == "csv":
            with open(os.path.join(args.directory, "schema.sql"), "w", encoding="utf-8") as out:
                out.write(db.ddl() + "\n")
        _report_lob_errors(db)


def cmd_sqlite(args) -> None:
    with _open(args) as db:
        to_sqlite(db, args.output, args.tables or None, overwrite=args.force,
                  constraints=not args.no_constraints, on_lob_error=_lob_mode(args),
                  progress=lambda name, n: print("%-40s %8d rows" % (name, n), flush=True))
        print("SQLite database written to %s" % args.output)
        _report_lob_errors(db)


def _lob_mode(args) -> str:
    return "null" if getattr(args, "skip_bad_lobs", False) else "raise"


def _report_lob_errors(db) -> None:
    errors = db.lob_errors
    if not errors:
        return
    groups = {}
    for e in errors:
        groups.setdefault((e["table"], e["column"]), []).append(e)
    print("warning: %d large value(s) could not be read and were written as NULL:" % len(errors), file=sys.stderr)
    for (table, column), items in groups.items():
        print("  %s.%s: %d" % (table, column, len(items)), file=sys.stderr)
    print("  run `pysqlce diagnose` for details", file=sys.stderr)


def cmd_diagnose(args) -> None:
    """Scan every value and report structure only (sizes, page numbers, page types)."""
    report = {"file_pages": None, "tables": {}, "lob_errors": []}
    with _open(args) as db:
        report["file_pages"] = db.page_count
        report["format"] = db.format_version.name
        report["encryption"] = db.resolved_encryption_mode.name
        for table in db.tables():
            start = time.time()
            rows = 0
            lob_count = lob_bytes = lob_max = 0
            buckets = {"<=248B": 0, "<=370KB": 0, "<=6.2MB": 0, ">6.2MB": 0}
            for row in db.iter_tuples(table, lazy_lobs=True, on_lob_error="null"):
                rows += 1
                for value in row:
                    if isinstance(value, Lob):
                        lob_count += 1
                        lob_bytes += value.length
                        lob_max = max(lob_max, value.length)
                        n = value.length
                        key = "<=248B" if n <= 0xF8 else "<=370KB" if n <= 0x5CA30 else "<=6.2MB" if n <= 1527 * 4080 else ">6.2MB"
                        buckets[key] += 1
            info = {"rows": rows, "header_row_count": db.row_count(table), "seconds": round(time.time() - start, 1),
                    "lobs_read": lob_count, "lob_bytes": lob_bytes, "lob_max": lob_max, "lob_sizes": buckets,
                    "structure": db.read_stats(table)}
            report["tables"][table] = info
            print("%-30s %8d rows (header %d)  %d LOBs ok, max %d bytes, sizes %s  [%.1fs]" % (
                table, rows, info["header_row_count"], lob_count, lob_max, buckets, info["seconds"]), flush=True)
            for key, value in sorted(info["structure"].items()):
                print("    %-70s %d" % (key, value))
        report["lob_errors"] = db.lob_errors
    errors = report["lob_errors"]
    print("\n%d unreadable large value(s)" % len(errors))
    sizes = sorted(e["length"] for e in errors)
    if sizes:
        print("  sizes: min %d, median %d, max %d bytes" % (sizes[0], sizes[len(sizes) // 2], sizes[-1]))
        modes = {}
        for e in errors:
            modes[e["mode"]] = modes.get(e["mode"], 0) + 1
        print("  modes:", modes)
        print("\nFirst cases (structure only, no data):")
        for e in errors[:3]:
            print(json.dumps(e, indent=1))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as out:
            json.dump(report, out, indent=1)
        print("\nFull report written to %s" % args.output)


def cmd_decrypt(args) -> None:
    with _open(args) as db:
        data = db.export_decrypted()
    if os.path.exists(args.output) and not args.force:
        raise SystemExit("error: %s exists (use --force)" % args.output)
    with open(args.output, "wb") as out:
        out.write(data)
    print("Decrypted copy written to %s" % args.output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pysqlce", description="Read SQL Server Compact (.sdf) databases.")
    parser.add_argument("--version", action="version", version="pysqlce " + __version__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, func, help_):
        p = sub.add_parser(name, help=help_)
        p.add_argument("file", help=".sdf file")
        p.add_argument("-p", "--password", help="password (or set PYSQLCE_PASSWORD)")
        p.set_defaults(func=func)
        return p

    add("info", cmd_info, "format, encryption and tables with row counts")
    p = add("schema", cmd_schema, "CREATE TABLE script (all tables or one)")
    p.add_argument("table", nargs="?")
    p = add("dump", cmd_dump, "print one table as CSV / JSON")
    p.add_argument("table")
    p.add_argument("-f", "--format", choices=("csv", "json", "jsonl"), default="csv")
    p.add_argument("-o", "--output", help="output file (default: stdout)")
    p.add_argument("-n", "--limit", type=int)
    p.add_argument("--skip-bad-lobs", action="store_true", help="write unreadable ntext/image values as NULL")
    p = add("export", cmd_export, "export every table to a directory")
    p.add_argument("directory")
    p.add_argument("-f", "--format", choices=("csv", "json", "jsonl"), default="csv")
    p.add_argument("--skip-bad-lobs", action="store_true", help="write unreadable ntext/image values as NULL")
    p = add("sqlite", cmd_sqlite, "convert to a SQLite database")
    p.add_argument("output")
    p.add_argument("-t", "--tables", nargs="*", help="only these tables")
    p.add_argument("--no-constraints", action="store_true", help="skip primary/foreign keys and NOT NULL")
    p.add_argument("--skip-bad-lobs", action="store_true", help="write unreadable ntext/image values as NULL")
    p.add_argument("--force", action="store_true", help="overwrite the output file")
    p = add("diagnose", cmd_diagnose, "scan all rows and report structural problems (no data shown)")
    p.add_argument("-o", "--output", help="also write a JSON report")
    p = add("decrypt", cmd_decrypt, "write an unencrypted copy of an encrypted .sdf")
    p.add_argument("output")
    p.add_argument("--force", action="store_true", help="overwrite the output file")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
        sys.stdout.flush()
    except BrokenPipeError:  # e.g. piped into `head`
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0
    except (SqlceError, KeyError, FileExistsError, OSError) as e:
        print("error: %s" % (e.args[0] if isinstance(e, KeyError) else e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
