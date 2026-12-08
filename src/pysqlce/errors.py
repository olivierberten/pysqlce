"""Exceptions raised by pysqlce."""


class SqlceError(Exception):
    """Base class for all pysqlce errors."""


class InvalidSdfError(SqlceError, ValueError):
    """The file is not a valid (or not a supported) SQL Server Compact database."""

    def __init__(self, detail: str):
        super().__init__("invalid .sdf structure: " + detail)


class InvalidPasswordError(SqlceError, ValueError):
    """The database is encrypted and the password is missing or wrong."""

    def __init__(self, message: str = "password verification failed"):
        super().__init__(message)


class UnsupportedEncryptionModeError(SqlceError, ValueError):
    """Page 0 declares an encryption mode this library does not know."""

    def __init__(self, mode: int):
        super().__init__("unsupported .sdf encryption mode: %d" % mode)
        self.mode = mode
