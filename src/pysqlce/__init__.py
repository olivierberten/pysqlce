"""pysqlce — read Microsoft SQL Server Compact (.sdf) databases in pure Python.

Works on any platform (Linux, macOS, Windows) without the SQL CE runtime.

>>> import pysqlce
>>> with pysqlce.open("Northwind.sdf") as db:
...     print(db.tables())
...     for row in db.rows("Shippers"):
...         print(row)
"""

from ._rows import Lob
from .database import Row, SqlceDatabase, open
from .errors import InvalidPasswordError, InvalidSdfError, SqlceError, UnsupportedEncryptionModeError
from .types import Column, ColumnType, EncryptionMode, ForeignKey, FormatVersion, Index, TableInfo

__version__ = "0.1.4"

__all__ = [
    "Column",
    "ColumnType",
    "EncryptionMode",
    "ForeignKey",
    "FormatVersion",
    "Index",
    "TableInfo",
    "InvalidPasswordError",
    "InvalidSdfError",
    "Lob",
    "Row",
    "SqlceDatabase",
    "SqlceError",
    "UnsupportedEncryptionModeError",
    "open",
    "__version__",
]
