"""Shared helpers."""

from __future__ import annotations

import re


def sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def is_safe_ident(name: str) -> bool:
    return re.fullmatch(r"[a-z_][a-z0-9_]*", name) is not None


def ident(name: str) -> str:
    if not is_safe_ident(name):
        raise ValueError(f"Unsafe column name: {name}")
    return '"' + name + '"'


def safe_piece(value: str, limit: int = 40) -> str:
    piece = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return (piece[:limit] or "file")
