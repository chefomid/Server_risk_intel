"""Errors the API returns as JSON."""

from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status: int, error: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.retry_after = retry_after


class IngestBusy(Exception):
    pass


class ConfigError(Exception):
    pass
