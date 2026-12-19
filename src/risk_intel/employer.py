"""Employer identity: EIN canonicalization and employer_key for DuckDB."""

from __future__ import annotations

from risk_intel.util import ident


def ein_digits_sql(column: str = "ein") -> str:
    col = ident(column)
    return f"regexp_replace(COALESCE({col}, ''), '[^0-9]', '', 'g')"


def folded_company_sql(column: str = "company_name") -> str:
    col = ident(column)
    return f"trim(regexp_replace(upper(COALESCE({col}, '')), '[^A-Z0-9]+', ' ', 'g'))"


def valid_ein_digits_sql(digits_expr: str) -> str:
    return f"length({digits_expr}) > 0 AND NOT regexp_matches({digits_expr}, '^0+$')"


def canonical_ein_sql(digits_expr: str, *, all_digits_cte: str = "all_ein_digits") -> str:
    """Prefer 9-digit form when an 8-digit value matches '0' || digits in the global set."""
    return (
        f"CASE "
        f"WHEN length({digits_expr}) = 8 "
        f"     AND EXISTS (SELECT 1 FROM {all_digits_cte} a WHERE a.d = '0' || {digits_expr}) "
        f"  THEN '0' || {digits_expr} "
        f"ELSE {digits_expr} "
        f"END"
    )


def employer_key_from_parts_sql(canonical_ein_expr: str, folded_expr: str) -> str:
    valid = valid_ein_digits_sql(canonical_ein_expr)
    return (
        f"CASE WHEN {valid} THEN 'ein:' || {canonical_ein_expr} "
        f"ELSE 'name:' || {folded_expr} END"
    )


def employer_key_sql(column_ein: str = "ein", column_company: str = "company_name") -> str:
    """Legacy row-wise key (no 8→9 merge). Used when employer_key column is absent."""
    digits = ein_digits_sql(column_ein)
    folded = folded_company_sql(column_company)
    return employer_key_from_parts_sql(digits, folded)


def employer_filter_column_sql(*, stamped: bool = True) -> str:
    """Match rows to an employer key. Use stamped when serving facts include employer_key."""
    if stamped:
        return ident("employer_key")
    return employer_key_sql()