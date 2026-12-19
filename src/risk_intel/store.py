"""Query the imported files with a hard memory cap and one query at a time."""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal

import duckdb

from risk_intel.config import Settings
from risk_intel.errors import ApiError
from risk_intel.ingest import _serving_files_from_pointer, _varchar_sql, configure_duckdb, load_pointer
from risk_intel.schema import (
    CASE_FIELDS,
    ESTABLISHMENT_TYPE,
    HOURS_PER_RATE_BASE,
    INCIDENT_OUTCOME,
    INCIDENT_TYPE,
    NAICS2,
    RATE_MIN_HOURS,
    SIZE_LABELS,
    SQL_TYPE,
    STATE_NAMES,
    SUMMARY_FIELDS,
    label_sql,
)
from risk_intel.employer import employer_filter_column_sql, employer_key_sql
from risk_intel.util import ident, sql_string

log = logging.getLogger("risk_intel")

QUALITY_SQL = """
(
  (total_hours_worked IS NULL OR (
      total_hours_worked >= 0
      AND total_hours_worked <= 50000000
      AND (
        annual_average_employees IS NULL
        OR annual_average_employees <= 0
        OR total_hours_worked <= annual_average_employees * 20000
      )
  ))
  AND (annual_average_employees IS NULL OR annual_average_employees BETWEEN 0 AND 1000000)
  AND (total_deaths IS NULL OR total_deaths >= 0)
  AND (total_dafw_cases IS NULL OR total_dafw_cases >= 0)
  AND (total_djtr_cases IS NULL OR total_djtr_cases >= 0)
  AND (total_other_cases IS NULL OR total_other_cases >= 0)
  AND (total_dafw_days IS NULL OR (total_dafw_days >= 0 AND total_dafw_days <= 1000000))
  AND (total_djtr_days IS NULL OR (total_djtr_days >= 0 AND total_djtr_days <= 1000000))
  AND (
    annual_average_employees IS NULL
    OR annual_average_employees <= 0
    OR recordable_cases IS NULL
    OR recordable_cases <= annual_average_employees * 25
  )
)
"""

SUMMARY_LIST = (
    "id",
    "year_filing_for",
    "establishment_name",
    "company_name",
    "ein",
    "city",
    "state",
    "zip_code",
    "naics_code",
    "industry_description",
    "establishment_type",
    "establishment_type_label",
    "size",
    "size_label",
    "annual_average_employees",
    "total_hours_worked",
    "total_deaths",
    "total_dafw_cases",
    "total_djtr_cases",
    "total_other_cases",
    "total_dafw_days",
    "total_djtr_days",
    "recordable_cases",
    "dart_cases",
    "trir",
    "dart_rate",
    "severity_rate",
    "source_file",
)

CASE_LIST = (
    "id",
    "year_filing_for",
    "case_number",
    "date_of_incident",
    "establishment_id",
    "establishment_name",
    "company_name",
    "ein",
    "city",
    "state",
    "naics_code",
    "industry_description",
    "job_description",
    "soc_code",
    "soc_description",
    "incident_outcome",
    "incident_outcome_label",
    "type_of_incident",
    "type_of_incident_label",
    "dafw_num_away",
    "djtr_num_tr",
    "nature_title_pred",
    "part_title_pred",
    "event_title_pred",
    "source_title_pred",
    "new_incident_description",
    "source_file",
)

SUMMARY_SORTS = {
    "year": "year_filing_for",
    "name": "establishment_name",
    "state": "state",
    "deaths": "total_deaths",
    "recordable": "recordable_cases",
    "trir": "trir",
    "dart": "dart_rate",
    "hours": "total_hours_worked",
    "employees": "annual_average_employees",
}

CASE_SORTS = {
    "date": "date_of_incident",
    "year": "year_filing_for",
    "name": "establishment_name",
    "state": "state",
    "outcome": "incident_outcome",
}

SUMMARY_CANONICAL = {field.name for field in SUMMARY_FIELDS} | {
    "recordable_cases",
    "dart_cases",
    "trir",
    "dart_rate",
    "severity_rate",
    "establishment_type_label",
    "size_label",
    "employer_key",
}
CASE_CANONICAL = {field.name for field in CASE_FIELDS} | {
    "establishment_type_label",
    "size_label",
    "incident_outcome_label",
    "type_of_incident_label",
    "employer_key",
}

_EMPLOYER_VIEWS: tuple[tuple[str, str, str], ...] = (
    (
        "employer_accounts",
        "employer_accounts",
        """
        CREATE VIEW employer_accounts AS SELECT
          CAST(NULL AS VARCHAR) AS employer_key,
          CAST(NULL AS VARCHAR) AS ein,
          CAST(NULL AS VARCHAR) AS display_name,
          CAST(NULL AS BIGINT) AS name_count,
          CAST(NULL AS BIGINT) AS establishments,
          CAST(NULL AS BIGINT) AS filings,
          CAST(NULL AS BIGINT) AS cases,
          CAST(NULL AS BIGINT) AS summary_year_min,
          CAST(NULL AS BIGINT) AS summary_year_max,
          CAST(NULL AS BIGINT) AS case_year_min,
          CAST(NULL AS BIGINT) AS case_year_max
        WHERE false
        """,
    ),
    (
        "employer_names",
        "employer_names",
        """
        CREATE VIEW employer_names AS SELECT
          CAST(NULL AS VARCHAR) AS employer_key,
          CAST(NULL AS VARCHAR) AS company_name,
          CAST(NULL AS BIGINT) AS rows,
          CAST(NULL AS BIGINT) AS filings,
          CAST(NULL AS BIGINT) AS cases,
          CAST(NULL AS BIGINT) AS first_year,
          CAST(NULL AS BIGINT) AS last_year
        WHERE false
        """,
    ),
)


@dataclass
class Filters:
    year: int | None = None
    state: str | None = None
    naics: str | None = None
    q: str | None = None
    zip_code: str | None = None
    establishment_id: str | None = None
    size: str | None = None
    establishment_type: str | None = None
    quality: str = "all"
    min_hours: int | None = None
    date_from: str | None = None
    date_to: str | None = None
    incident_outcome: str | None = None
    type_of_incident: str | None = None
    deep: bool = False

    def public(self) -> dict:
        shown = {}
        for key, value in asdict(self).items():
            if key == "deep":
                if value:
                    shown[key] = True
                continue
            if value is not None and value != "":
                shown[key] = value
        return shown

    def summary_clause(self, *, text: bool = True, size: bool = True, hours: bool = True) -> tuple[str, list]:
        parts = ["year_filing_for BETWEEN 2000 AND 2100"]
        params: list = []
        if self.year is not None:
            parts.append("year_filing_for = ?")
            params.append(self.year)
        if self.state:
            parts.append("state = ?")
            params.append(self.state.upper())
        if self.naics:
            parts.append("naics_code LIKE ?")
            params.append(self.naics + "%")
        if self.zip_code:
            parts.append("zip_code LIKE ?")
            params.append(self.zip_code + "%")
        if self.establishment_id:
            parts.append("establishment_id = ?")
            params.append(self.establishment_id)
        if size and self.size:
            parts.append('"size" = ?')
            params.append(self.size)
        if self.establishment_type:
            parts.append("establishment_type = ?")
            params.append(self.establishment_type)
        if hours and self.min_hours:
            parts.append("total_hours_worked >= ?")
            params.append(self.min_hours)
        if self.quality == "basic":
            parts.append(QUALITY_SQL)
        if text and self.q:
            like = _like(self.q)
            parts.append(
                "(establishment_name ILIKE ? OR company_name ILIKE ? OR city ILIKE ? OR industry_description ILIKE ?)"
            )
            params.extend([like, like, like, like])
        return " AND ".join(parts), params

    def case_clause(self, *, text: bool = True, outcome: bool = True, dates: bool = True) -> tuple[str, list]:
        parts = ["year_filing_for BETWEEN 2000 AND 2100"]
        params: list = []
        if self.year is not None:
            parts.append("year_filing_for = ?")
            params.append(self.year)
        if self.state:
            parts.append("state = ?")
            params.append(self.state.upper())
        if self.naics:
            parts.append("naics_code LIKE ?")
            params.append(self.naics + "%")
        if self.establishment_id:
            parts.append("establishment_id = ?")
            params.append(self.establishment_id)
        if self.size:
            parts.append('"size" = ?')
            params.append(self.size)
        if self.establishment_type:
            parts.append("establishment_type = ?")
            params.append(self.establishment_type)
        if dates and self.date_from:
            parts.append("date_of_incident >= CAST(? AS DATE)")
            params.append(self.date_from)
        if dates and self.date_to:
            parts.append("date_of_incident <= CAST(? AS DATE)")
            params.append(self.date_to)
        if outcome and self.incident_outcome:
            parts.append("incident_outcome = ?")
            params.append(self.incident_outcome)
        if outcome and self.type_of_incident:
            parts.append("type_of_incident = ?")
            params.append(self.type_of_incident)
        if text and self.q:
            columns = [
                "establishment_name",
                "company_name",
                "city",
                "job_description",
                "new_incident_description",
                "nature_title_pred",
                "event_title_pred",
            ]
            if self.deep:
                columns.extend(
                    [
                        "new_nar_what_happened",
                        "new_nar_before_incident",
                        "new_nar_injury_illness",
                        "new_nar_object_substance",
                        "new_incident_location",
                        "soc_description",
                    ]
                )
            like = _like(self.q)
            parts.append("(" + " OR ".join(f"{column} ILIKE ?" for column in columns) + ")")
            params.extend([like] * len(columns))
        return " AND ".join(parts), params


def json_ready(value):
    if value is None:
        return None
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        if abs(value) < 2**53 and value.is_integer():
            return int(value)
        return round(value, 4)
    if isinstance(value, Decimal):
        return json_ready(float(value))
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, memoryview):
        return None
    return value


def _row(columns: list[str], values) -> dict:
    return {column: json_ready(value) for column, value in zip(columns, values)}


def _fetch(connection, sql: str, params: list) -> list[dict]:
    cursor = connection.execute(sql, params)
    columns = [item[0] for item in cursor.description]
    return [_row(columns, item) for item in cursor.fetchall()]


def _like(text: str) -> str:
    return "%" + text.replace("%", "").replace("_", "") + "%"


def _employer_key_sql() -> str:
    return employer_key_sql()


def _employer_filter_sql(connection) -> str:
    stamped = _employer_directory_ready(connection)
    return employer_filter_column_sql(stamped=stamped)


def _ein_from_key(key: str) -> str | None:
    if key.startswith("ein:"):
        return key[4:]
    return None


def encode_company_cursor(cursor: dict | None) -> str | None:
    if not cursor:
        return None
    raw = json.dumps(cursor, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


_EMPLOYER_KEY_RE = re.compile(r"^(ein:[0-9]{1,20}|name:[A-Z0-9 ]{0,180})$")


def _folded_company_name(name: str | None) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", (name or "").upper()).strip()


def _bad_cursor() -> ApiError:
    return ApiError(422, "bad_cursor", "The page cursor is not valid.")


def decode_company_cursor(token: str | None) -> dict | None:
    if token is None or token == "":
        return None
    padded = token + "=" * (-len(token) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded))
    except (json.JSONDecodeError, ValueError):
        raise _bad_cursor() from None
    if not isinstance(payload, dict):
        raise _bad_cursor()
    cursor: dict = {}
    if "keys" in payload:
        keys = payload["keys"]
        if not isinstance(keys, list) or not keys or len(keys) > 15:
            raise _bad_cursor()
        if not all(isinstance(item, str) and _EMPLOYER_KEY_RE.fullmatch(item) for item in keys):
            raise _bad_cursor()
        try:
            index = int(payload.get("i", 0))
        except (TypeError, ValueError):
            raise _bad_cursor() from None
        if index < 0 or index >= len(keys):
            raise _bad_cursor()
        cursor["keys"] = keys
        cursor["i"] = index
    if "nulls" in payload:
        try:
            skipped = int(payload["nulls"])
        except (TypeError, ValueError):
            raise _bad_cursor() from None
        if skipped < 0:
            raise _bad_cursor()
        cursor["nulls"] = skipped
    elif "year" in payload or "id" in payload:
        try:
            year = int(payload["year"])
            row_id = int(payload["id"])
        except (KeyError, TypeError, ValueError):
            raise _bad_cursor() from None
        if year < 2000 or year > 2100:
            raise _bad_cursor()
        cursor["year"] = year
        cursor["id"] = row_id
    elif "keys" not in cursor:
        raise _bad_cursor()
    return cursor


def _pooled(numerator, hours):
    if not hours:
        return None
    return round(float(numerator) * HOURS_PER_RATE_BASE / float(hours), 4)


def _metrics(row: dict) -> dict:
    hours = row.get("hours") or 0
    return {
        "filings": int(row.get("filings") or 0),
        "establishments": int(row.get("establishments") or 0),
        "hours": json_ready(hours) or 0,
        "deaths": json_ready(row.get("deaths")) or 0,
        "dafw_cases": json_ready(row.get("dafw_cases")) or 0,
        "djtr_cases": json_ready(row.get("djtr_cases")) or 0,
        "other_cases": json_ready(row.get("other_cases")) or 0,
        "recordable_cases": json_ready(row.get("recordable_cases")) or 0,
        "dart_cases": json_ready(row.get("dart_cases")) or 0,
        "dafw_days": json_ready(row.get("dafw_days")) or 0,
        "trir": _pooled(row.get("recordable_with_hours"), hours),
        "dart_rate": _pooled(row.get("dart_with_hours"), hours),
        "severity_rate": _pooled(row.get("dafw_days"), hours),
    }


def _empty_metrics() -> dict:
    return _metrics({})


def _keep(row: dict, canonical: set[str]) -> dict:
    return {key: value for key, value in row.items() if key in canonical or value is not None}


def _order(column: str, direction: str, tie: str) -> str:
    way = "ASC" if direction == "asc" else "DESC"
    return f"{ident(column)} {way} NULLS LAST, {ident(tie)} ASC"


def _clean_select(fields) -> str:
    replaces = [
        f"{_varchar_sql(field.name)} AS {ident(field.name)}"
        for field in fields
        if field.kind == "varchar" and field.name != "source_file"
    ]
    if not replaces:
        return "SELECT *"
    return "SELECT * REPLACE (" + ", ".join(replaces) + ")"


def _view_sql(name: str, fields) -> str:
    columns = ", ".join(
        f"CAST(NULL AS {SQL_TYPE[field.kind]}) AS {ident(field.name)}" for field in fields
    )
    return f"CREATE VIEW {name} AS SELECT {columns} WHERE FALSE"


def _summary_rates_sql() -> str:
    recordable = """
    CASE
      WHEN total_deaths IS NULL AND total_dafw_cases IS NULL
           AND total_djtr_cases IS NULL AND total_other_cases IS NULL
        THEN CASE WHEN no_injuries_illnesses = 1 THEN 0 ELSE NULL END
      ELSE COALESCE(total_deaths, 0) + COALESCE(total_dafw_cases, 0)
         + COALESCE(total_djtr_cases, 0) + COALESCE(total_other_cases, 0)
    END
    """
    dart = """
    CASE
      WHEN total_dafw_cases IS NULL AND total_djtr_cases IS NULL
        THEN CASE WHEN no_injuries_illnesses = 1 THEN 0 ELSE NULL END
      ELSE COALESCE(total_dafw_cases, 0) + COALESCE(total_djtr_cases, 0)
    END
    """
    return f"""
    CREATE VIEW summary_rates AS
    WITH base AS (
      SELECT s.*, {recordable} AS recordable_cases, {dart} AS dart_cases
      FROM summary_300a s
    )
    SELECT
      base.*,
      CASE
        WHEN total_hours_worked >= {RATE_MIN_HOURS} AND recordable_cases IS NOT NULL
          THEN ROUND(recordable_cases * {HOURS_PER_RATE_BASE}.0 / total_hours_worked, 4)
      END AS trir,
      CASE
        WHEN total_hours_worked >= {RATE_MIN_HOURS} AND dart_cases IS NOT NULL
          THEN ROUND(dart_cases * {HOURS_PER_RATE_BASE}.0 / total_hours_worked, 4)
      END AS dart_rate,
      CASE
        WHEN total_hours_worked >= {RATE_MIN_HOURS}
             AND total_dafw_days IS NOT NULL AND total_dafw_days >= 0
          THEN ROUND(total_dafw_days * {HOURS_PER_RATE_BASE}.0 / total_hours_worked, 4)
      END AS severity_rate,
      {label_sql("establishment_type", ESTABLISHMENT_TYPE)} AS establishment_type_label,
      {label_sql("size", SIZE_LABELS)} AS size_label
    FROM base
    """


def _case_labels_sql() -> str:
    return f"""
    CREATE VIEW case_labeled AS
    SELECT
      c.*,
      {label_sql("establishment_type", ESTABLISHMENT_TYPE)} AS establishment_type_label,
      {label_sql("size", SIZE_LABELS)} AS size_label,
      {label_sql("incident_outcome", INCIDENT_OUTCOME)} AS incident_outcome_label,
      {label_sql("type_of_incident", INCIDENT_TYPE)} AS type_of_incident_label
    FROM case_detail c
    """


class Warehouse:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._connection = None
        self._token = None
        self._cache: dict = {}

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            self._token = None

    def ready(self) -> bool:
        return load_pointer(self.settings) is not None

    def call(self, fn, cache_key=None):
        if not self._lock.acquire(timeout=20):
            raise ApiError(
                503,
                "busy",
                "The database is busy with another query. Try again in a moment.",
                retry_after=2,
            )
        try:
            connection = self._ensure()
            if cache_key is not None:
                hit = self._cache.get(cache_key)
                if hit and time.monotonic() - hit[1] < 120:
                    return hit[0]
            try:
                result = fn(connection)
            except duckdb.Error as exc:
                log.exception("Query failed")
                raise ApiError(500, "query_failed", "The query failed. Narrow the filters and try again.") from exc
            if cache_key is not None:
                self._cache[cache_key] = (result, time.monotonic())
                if len(self._cache) > 32:
                    self._cache.pop(next(iter(self._cache)))
            return result
        finally:
            self._lock.release()

    def _ensure(self):
        pointer = load_pointer(self.settings)
        token = json_token(pointer)
        if self._connection is not None and token == self._token:
            return self._connection
        self.close()
        self._cache.clear()
        connection = duckdb.connect()
        configure_duckdb(connection, self.settings)
        try:
            connection.execute("SET enable_object_cache=true")
        except duckdb.Error:
            pass
        self._attach(connection, pointer)
        connection.execute(_summary_rates_sql())
        connection.execute(_case_labels_sql())
        self._connection = connection
        self._token = token
        self._cleanup(pointer)
        return connection

    def _attach(self, connection, pointer: dict | None) -> None:
        mapping = {
            "summary_300a": SUMMARY_FIELDS,
            "case_detail": CASE_FIELDS,
        }
        for name, fields in mapping.items():
            info = (pointer or {}).get(name)
            path = self.settings.warehouse / "serving" / info["file"] if info else None
            if path is not None and path.is_file():
                connection.execute(
                    f"CREATE VIEW {name} AS {_clean_select(fields)} "
                    f"FROM read_parquet({sql_string(path.as_posix())})"
                )
            else:
                connection.execute(_view_sql(name, fields))
        for view_name, pointer_key, empty_sql in _EMPLOYER_VIEWS:
            info = (pointer or {}).get(pointer_key)
            path = self.settings.warehouse / "serving" / info["file"] if info else None
            if path is not None and path.is_file():
                connection.execute(
                    f"CREATE VIEW {view_name} AS SELECT * FROM read_parquet({sql_string(path.as_posix())})"
                )
            else:
                connection.execute(empty_sql)

    def _cleanup(self, pointer: dict | None) -> None:
        serving = self.settings.warehouse / "serving"
        if not serving.is_dir():
            return
        keep = _serving_files_from_pointer(pointer or {})
        for path in serving.glob("*.parquet"):
            if path.name not in keep:
                try:
                    path.unlink()
                except OSError:
                    pass

    def facets(self) -> dict:
        def load(connection):
            years = [
                row["year"]
                for row in _fetch(
                    connection,
                    """
                    SELECT year FROM (
                      SELECT DISTINCT year_filing_for AS year FROM summary_300a
                      UNION
                      SELECT DISTINCT year_filing_for FROM case_detail
                    )
                    WHERE year BETWEEN 2000 AND 2100
                    ORDER BY year
                    """,
                    [],
                )
            ]
            states = [
                row["state"]
                for row in _fetch(
                    connection,
                    """
                    SELECT DISTINCT state FROM summary_300a
                    WHERE state IS NOT NULL
                    ORDER BY state
                    """,
                    [],
                )
            ]
            return {"years": years, "states": states}

        return self.call(load, cache_key=("facets",))

    def aggregates(self, filters: Filters) -> dict:
        key = ("agg", tuple(sorted(filters.public().items())))

        def load(connection):
            return _aggregates(connection, filters, self.ready())

        return self.call(load, cache_key=key)

    def list_summaries(self, filters: Filters, sort: str, direction: str, limit: int, offset: int) -> dict:
        column = SUMMARY_SORTS[sort]

        def load(connection):
            where, params = filters.summary_clause()
            total = _fetch(connection, f"SELECT COUNT(*) AS n FROM summary_rates WHERE {where}", params)[0]["n"]
            rows = _fetch(
                connection,
                f"""
                SELECT {", ".join(SUMMARY_LIST)}
                FROM summary_rates
                WHERE {where}
                ORDER BY {_order(column, direction, "establishment_name")}
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            )
            return _page(rows, limit, offset, total, self.ready(), filters)

        return self.call(load)

    def get_summary(self, row_id: int, year: int | None) -> dict:
        def load(connection):
            params: list = [row_id]
            where = "id = ?"
            if year is not None:
                where += " AND year_filing_for = ?"
                params.append(year)
            rows = _fetch(
                connection,
                f"SELECT * FROM summary_rates WHERE {where} ORDER BY year_filing_for DESC",
                params,
            )
            if not rows:
                raise ApiError(404, "not_found", "No Form 300A filing has that id.")
            return {
                "data": _keep(rows[0], SUMMARY_CANONICAL),
                "matches": len(rows),
                "years": [row["year_filing_for"] for row in rows],
            }

        return self.call(load)

    def list_cases(self, filters: Filters, sort: str, direction: str, limit: int, offset: int) -> dict:
        column = CASE_SORTS[sort]

        def load(connection):
            where, params = filters.case_clause()
            total = _fetch(connection, f"SELECT COUNT(*) AS n FROM case_labeled WHERE {where}", params)[0]["n"]
            rows = _fetch(
                connection,
                f"""
                SELECT {", ".join(CASE_LIST)}
                FROM case_labeled
                WHERE {where}
                ORDER BY {_order(column, direction, "establishment_name")}
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            )
            return _page(rows, limit, offset, total, self.ready(), filters)

        return self.call(load)

    def get_case(self, row_id: int, year: int | None) -> dict:
        def load(connection):
            params: list = [row_id]
            where = "id = ?"
            if year is not None:
                where += " AND year_filing_for = ?"
                params.append(year)
            rows = _fetch(
                connection,
                f"SELECT * FROM case_labeled WHERE {where} ORDER BY year_filing_for DESC",
                params,
            )
            if not rows:
                raise ApiError(404, "not_found", "No case has that id.")
            return {
                "data": _keep(rows[0], CASE_CANONICAL),
                "matches": len(rows),
                "years": [row["year_filing_for"] for row in rows],
            }

        return self.call(load)

    def by_industry(self, filters: Filters, level: int, min_hours: int, limit: int) -> dict:
        key = ("industry", level, min_hours, limit, tuple(sorted(filters.public().items())))

        def load(connection):
            where, params = filters.summary_clause(text=False, size=False, hours=False)
            rows = _fetch(
                connection,
                f"""
                SELECT * FROM (
                  SELECT
                    substr(naics_code, 1, {level}) AS naics,
                    any_value(industry_description) AS example_industry,
                    COUNT(*) AS filings,
                    COUNT(DISTINCT establishment_id) AS establishments,
                    SUM(CASE WHEN total_hours_worked > 0 THEN total_hours_worked ELSE 0 END) AS hours,
                    SUM(COALESCE(total_deaths, 0)) AS deaths,
                    SUM(COALESCE(total_dafw_cases, 0)) AS dafw_cases,
                    SUM(COALESCE(total_djtr_cases, 0)) AS djtr_cases,
                    SUM(COALESCE(total_other_cases, 0)) AS other_cases,
                    SUM(COALESCE(recordable_cases, 0)) AS recordable_cases,
                    SUM(CASE WHEN total_hours_worked > 0 THEN COALESCE(recordable_cases, 0) ELSE 0 END) AS recordable_with_hours,
                    SUM(COALESCE(dart_cases, 0)) AS dart_cases,
                    SUM(CASE WHEN total_hours_worked > 0 THEN COALESCE(dart_cases, 0) ELSE 0 END) AS dart_with_hours,
                    SUM(COALESCE(total_dafw_days, 0)) AS dafw_days
                  FROM summary_rates
                  WHERE {where}
                    AND naics_code IS NOT NULL
                    AND length(naics_code) >= {level}
                  GROUP BY 1
                )
                WHERE hours >= ?
                ORDER BY recordable_cases DESC
                LIMIT ?
                """,
                [*params, min_hours, limit],
            )
            shaped = []
            for row in rows:
                item = _metrics(row)
                item["naics"] = row["naics"]
                item["example_industry"] = row["example_industry"]
                if level == 2:
                    item["label"] = NAICS2.get(row["naics"] or "", "Unknown")
                shaped.append(item)
            return {
                "ready": self.ready(),
                "level": level,
                "min_hours": min_hours,
                "filters": filters.public(),
                "data": shaped,
            }

        return self.call(load, cache_key=key)

    def find_companies(self, text: str) -> dict:
        key = ("companies", text.casefold())

        def load(connection):
            return {"data": _find_company_rows(connection, text)}

        return self.call(load, cache_key=key)

    def company_profile(self, employer_key: str | None, quality: str, text: str | None = None) -> dict:
        cache_key = ("company", employer_key, text.casefold() if text else "", quality)

        def load(connection):
            if text:
                found = _find_company_rows(connection, text)
                if not found:
                    raise ApiError(404, "not_found", "No employer matches that search.")
                groups = [_load_company_profile(connection, item["key"], quality) for item in found]
                for group in groups:
                    group["related"] = _related_from_groups(groups, group["key"], group["company_name"])
                return {"q": text, "groups": groups, "quality": quality}
            profile = _load_company_profile(connection, employer_key, quality)
            profile["related"] = _related_for_key(connection, employer_key, profile["company_name"])
            return profile

        return self.call(load, cache_key=cache_key)

    def company_filings(
        self,
        employer_key: str | None,
        cursor: dict | None,
        limit: int,
        quality: str,
        text: str | None = None,
    ) -> dict:
        def load(connection):
            return _company_rows(connection, "summary_rates", employer_key, cursor, limit, quality, text)

        return self.call(load)

    def company_cases(
        self,
        employer_key: str | None,
        cursor: dict | None,
        limit: int,
        text: str | None = None,
    ) -> dict:
        def load(connection):
            return _company_rows(connection, "case_labeled", employer_key, cursor, limit, None, text)

        return self.call(load)


def _employer_directory_ready(connection) -> bool:
    try:
        return connection.execute("SELECT 1 FROM employer_accounts LIMIT 1").fetchone() is not None
    except duckdb.Error:
        return False


def _name_matches_search(company_name: str | None, like: str) -> bool:
    needle = like.strip("%").casefold()
    if not needle:
        return False
    return needle in (company_name or "").casefold()


def _employer_name_schedule(
    connection,
    employer_key: str,
    *,
    like: str | None = None,
    preview_limit: int | None = 10,
) -> tuple[list[dict], int]:
    total_row = _fetch(
        connection,
        "SELECT COUNT(*) AS n FROM employer_names WHERE employer_key = ?",
        [employer_key],
    )
    name_count = int(total_row[0]["n"] or 0) if total_row else 0
    if name_count == 0:
        return [], 0
    sql = """
        SELECT company_name, rows, filings, cases, first_year, last_year
        FROM employer_names
        WHERE employer_key = ?
        ORDER BY rows DESC, company_name
    """
    params: list = [employer_key]
    if preview_limit is not None:
        sql += " LIMIT ?"
        params.append(preview_limit)
    rows = _fetch(connection, sql, params)
    names = []
    for row in rows:
        names.append(
            {
                "company_name": row["company_name"],
                "rows": int(row["rows"] or 0),
                "filings": int(row["filings"] or 0),
                "cases": int(row["cases"] or 0),
                "first_year": row["first_year"],
                "last_year": row["last_year"],
                "matched": _name_matches_search(row["company_name"], like) if like else False,
            }
        )
    return names, name_count


def _company_hit_payload(
    connection,
    row: dict,
    *,
    like: str | None,
    preview: bool,
) -> dict:
    employer = row["employer_key"]
    ein = row.get("ein") or _ein_from_key(employer)
    preview_limit = 10 if preview else None
    names, name_count = _employer_name_schedule(
        connection, employer, like=like, preview_limit=preview_limit
    )
    if name_count == 0:
        name_count = int(row.get("name_count") or 0)
    payload = {
        "key": employer,
        "company_name": row.get("company_name") or row.get("display_name"),
        "ein": ein,
        "filings": int(row.get("filings") or 0),
        "cases": int(row.get("cases") or 0),
        "establishments": int(row.get("establishments") or 0),
        "name_count": name_count,
        "names": names,
    }
    if like and names:
        matched = next((item["company_name"] for item in names if item.get("matched")), None)
        if matched:
            payload["matched_name"] = matched
    return payload


def _find_company_rows_legacy(connection, like: str) -> list[dict]:
    rows = _fetch(
        connection,
        f"""
        WITH hits AS (
          SELECT {_employer_key_sql()} AS employer_key, company_name, establishment_id, 'summary' AS src
          FROM summary_rates
          WHERE company_name ILIKE ? OR establishment_name ILIKE ?
          UNION ALL
          SELECT {_employer_key_sql()}, company_name, establishment_id, 'case'
          FROM case_labeled
          WHERE company_name ILIKE ? OR establishment_name ILIKE ?
        ),
        ranked AS (
          SELECT employer_key, company_name, COUNT(*) AS name_rows
          FROM hits
          WHERE company_name IS NOT NULL AND company_name <> ''
          GROUP BY 1, 2
        ),
        chosen AS (
          SELECT employer_key, arg_max(company_name, name_rows) AS company_name
          FROM ranked
          GROUP BY 1
        )
        SELECT
          h.employer_key AS employer_key,
          c.company_name AS company_name,
          COUNT(*) FILTER (WHERE h.src = 'summary') AS filings,
          COUNT(*) FILTER (WHERE h.src = 'case') AS cases,
          COUNT(DISTINCT h.establishment_id) AS establishments
        FROM hits h
        LEFT JOIN chosen c ON h.employer_key = c.employer_key
        GROUP BY h.employer_key, c.company_name
        ORDER BY
          COUNT(*) FILTER (WHERE h.src = 'summary') DESC,
          COUNT(*) FILTER (WHERE h.src = 'case') DESC,
          c.company_name,
          h.employer_key
        LIMIT 15
        """,
        [like, like, like, like],
    )
    return [
        {
            "key": row["employer_key"],
            "company_name": row["company_name"],
            "ein": _ein_from_key(row["employer_key"]),
            "filings": int(row["filings"] or 0),
            "cases": int(row["cases"] or 0),
            "establishments": int(row["establishments"] or 0),
        }
        for row in rows
    ]


def _find_company_rows_directory(connection, like: str) -> list[dict]:
    filt = _employer_filter_sql(connection)
    rows = _fetch(
        connection,
        f"""
        WITH name_hits AS (
          SELECT DISTINCT employer_key FROM employer_names WHERE company_name ILIKE ?
        ),
        est_hits AS (
          SELECT DISTINCT ({filt}) AS employer_key
          FROM summary_rates
          WHERE establishment_name ILIKE ?
          UNION
          SELECT DISTINCT ({filt}) AS employer_key
          FROM case_labeled
          WHERE establishment_name ILIKE ?
        ),
        keys AS (
          SELECT employer_key FROM name_hits
          UNION
          SELECT employer_key FROM est_hits WHERE employer_key IS NOT NULL
        )
        SELECT
          a.employer_key,
          a.display_name AS company_name,
          a.ein,
          a.name_count,
          a.establishments,
          a.filings,
          a.cases
        FROM keys k
        INNER JOIN employer_accounts a ON k.employer_key = a.employer_key
        ORDER BY a.filings DESC, a.cases DESC, a.display_name, a.employer_key
        LIMIT 15
        """,
        [like, like, like],
    )
    return [_company_hit_payload(connection, row, like=like, preview=True) for row in rows]


def _find_company_rows(connection, text: str) -> list[dict]:
    like = _like(text)
    if _employer_directory_ready(connection):
        return _find_company_rows_directory(connection, like)
    return _find_company_rows_legacy(connection, like)


def _related_from_groups(groups: list[dict], employer_key: str, company_name: str | None) -> list[dict]:
    folded = _folded_company_name(company_name)
    if not folded:
        return []
    related = []
    for group in groups:
        if group["key"] == employer_key:
            continue
        if _folded_company_name(group.get("company_name")) != folded:
            continue
        related.append(
            {
                "key": group["key"],
                "company_name": group.get("company_name"),
                "ein": group.get("ein"),
                "filings": group.get("filings", 0),
                "cases": group.get("cases", 0),
            }
        )
    return related


def _related_for_key(connection, employer_key: str, company_name: str | None) -> list[dict]:
    if not company_name:
        return []
    return _related_from_groups(_find_company_rows(connection, company_name), employer_key, company_name)


def _load_company_profile(connection, employer_key: str, quality: str) -> dict:
    ok = QUALITY_SQL if quality == "basic" else "TRUE"
    employer_match = _employer_filter_sql(connection)
    rows = _fetch(
                connection,
                f"""
                WITH marked AS (
                  SELECT
                    'summary' AS src,
                    company_name,
                    establishment_id,
                    year_filing_for,
                    CASE WHEN {ok} THEN 1 ELSE 0 END AS ok,
                    CASE WHEN {ok} AND total_hours_worked > 0 THEN total_hours_worked ELSE 0 END AS hours,
                    CASE WHEN {ok} THEN COALESCE(total_deaths, 0) ELSE 0 END AS deaths,
                    CASE WHEN {ok} THEN COALESCE(total_dafw_cases, 0) ELSE 0 END AS dafw_cases,
                    CASE WHEN {ok} THEN COALESCE(total_djtr_cases, 0) ELSE 0 END AS djtr_cases,
                    CASE WHEN {ok} THEN COALESCE(total_other_cases, 0) ELSE 0 END AS other_cases,
                    CASE WHEN {ok} THEN COALESCE(recordable_cases, 0) ELSE 0 END AS recordable_cases,
                    CASE WHEN {ok} AND total_hours_worked > 0 THEN COALESCE(recordable_cases, 0) ELSE 0 END AS recordable_with_hours,
                    CASE WHEN {ok} THEN COALESCE(dart_cases, 0) ELSE 0 END AS dart_cases,
                    CASE WHEN {ok} AND total_hours_worked > 0 THEN COALESCE(dart_cases, 0) ELSE 0 END AS dart_with_hours,
                    CASE WHEN {ok} THEN COALESCE(total_dafw_days, 0) ELSE 0 END AS dafw_days
                  FROM summary_rates
                  WHERE ({employer_match}) = ?
                  UNION ALL
                  SELECT
                    'case', company_name, establishment_id, year_filing_for,
                    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
                  FROM case_labeled
                  WHERE ({employer_match}) = ?
                )
                SELECT
                  GROUPING(src) AS g_src,
                  GROUPING(company_name) AS g_name,
                  GROUPING(year_filing_for) AS g_year,
                  src,
                  company_name,
                  year_filing_for,
                  COUNT(*) AS n,
                  COUNT(DISTINCT establishment_id) AS establishments,
                  SUM(ok) AS ok_rows,
                  SUM(hours) AS hours,
                  SUM(deaths) AS deaths,
                  SUM(dafw_cases) AS dafw_cases,
                  SUM(djtr_cases) AS djtr_cases,
                  SUM(other_cases) AS other_cases,
                  SUM(recordable_cases) AS recordable_cases,
                  SUM(recordable_with_hours) AS recordable_with_hours,
                  SUM(dart_cases) AS dart_cases,
                  SUM(dart_with_hours) AS dart_with_hours,
                  SUM(dafw_days) AS dafw_days
                FROM marked
                GROUP BY GROUPING SETS ((), (src), (company_name), (src, year_filing_for))
                """,
                [employer_key, employer_key],
            )
    if not rows:
        raise ApiError(404, "not_found", "No employer has that key.")
    summary_ok = 0
    stored_filings = 0
    case_count = 0
    establishments = 0
    totals = None
    names: list[tuple[int, str]] = []
    summary_years: list[int] = []
    case_years: list[int] = []
    for row in rows:
        grouped_src = bool(int(row["g_src"]))
        grouped_name = bool(int(row["g_name"]))
        grouped_year = bool(int(row["g_year"]))
        if grouped_src and grouped_name and grouped_year:
            establishments = int(row["establishments"] or 0)
            totals = row
        elif not grouped_src and grouped_name and grouped_year:
            if row["src"] == "summary":
                stored_filings = int(row["n"] or 0)
                summary_ok = int(row["ok_rows"] or 0)
            elif row["src"] == "case":
                case_count = int(row["n"] or 0)
        elif grouped_src and not grouped_name and grouped_year and row["company_name"]:
            names.append((int(row["n"] or 0), row["company_name"]))
        elif not grouped_src and grouped_name and not grouped_year and row["year_filing_for"] is not None:
            year = int(row["year_filing_for"])
            if row["src"] == "summary" and int(row["ok_rows"] or 0) > 0:
                summary_years.append(year)
            elif row["src"] == "case":
                case_years.append(year)
    if stored_filings == 0 and case_count == 0:
        raise ApiError(404, "not_found", "No employer has that key.")
    names.sort(key=lambda item: (-item[0], item[1]))
    metrics = _metrics(totals or {})
    metrics["filings"] = summary_ok
    metrics["establishments"] = establishments
    display_name = names[0][1] if names else None
    name_count = len(names)
    name_schedule: list[dict] = []
    if _employer_directory_ready(connection):
        name_schedule, name_count = _employer_name_schedule(
            connection, employer_key, like=None, preview_limit=None
        )
        account = _fetch(
            connection,
            "SELECT display_name, name_count FROM employer_accounts WHERE employer_key = ?",
            [employer_key],
        )
        if account and account[0].get("display_name"):
            display_name = account[0]["display_name"]
        if account and account[0].get("name_count") is not None:
            name_count = int(account[0]["name_count"] or name_count)
    else:
        name_schedule = [
            {
                "company_name": label,
                "rows": int(count),
                "filings": None,
                "cases": None,
                "first_year": None,
                "last_year": None,
                "matched": False,
            }
            for count, label in names
        ]
    return {
        "key": employer_key,
        "company_name": display_name,
        "ein": _ein_from_key(employer_key),
        "establishments": establishments,
        "filings": summary_ok,
        "cases": case_count,
        "summary_years": sorted(set(summary_years)),
        "case_years": sorted(set(case_years)),
        "rates": metrics,
        "quality": quality,
        "name_count": name_count,
        "names": name_schedule,
    }


def _inner_company_cursor(cursor: dict | None) -> dict | None:
    if not cursor:
        return None
    if "nulls" in cursor:
        return {"nulls": cursor["nulls"]}
    if "year" in cursor:
        return {"year": cursor["year"], "id": cursor["id"]}
    return None


def _walk_company_keys(connection, table: str, keys: list[str], cursor: dict | None, limit: int, quality: str | None):
    index = int(cursor["i"]) if cursor and cursor.get("keys") else 0
    inner = _inner_company_cursor(cursor) if cursor and cursor.get("keys") else None
    rows: list[dict] = []
    while index < len(keys) and len(rows) < limit:
        page, nxt = _company_page(connection, table, keys[index], inner, limit - len(rows), quality)
        rows.extend(page)
        if nxt:
            return rows, {"keys": keys, "i": index, **nxt}
        index += 1
        inner = None
    if index < len(keys):
        return rows, {"keys": keys, "i": index}
    return rows, None


def _company_rows(connection, table: str, employer_key: str | None, cursor: dict | None, limit: int, quality: str | None, text: str | None):
    if cursor and cursor.get("keys"):
        keys = cursor["keys"]
        rows, nxt = _walk_company_keys(connection, table, keys, cursor, limit, quality)
        return _company_search_body(text, keys, rows, nxt, limit)
    if text:
        keys = [item["key"] for item in _find_company_rows(connection, text)]
        rows, nxt = _walk_company_keys(connection, table, keys, None, limit, quality)
        return _company_search_body(text, keys, rows, nxt, limit)
    rows, nxt = _company_page(connection, table, employer_key, _inner_company_cursor(cursor), limit, quality)
    return _company_page_body(employer_key, rows, nxt, limit)


def _company_page(connection, table: str, employer_key: str, cursor: dict | None, limit: int, quality: str | None):
    quality_clause = ""
    if quality == "basic":
        quality_clause = f" AND {QUALITY_SQL}"
    employer_match = _employer_filter_sql(connection)
    if cursor and "nulls" in cursor:
        rows = _fetch(
            connection,
            f"""
            SELECT * FROM {table}
            WHERE ({employer_match}) = ?
              AND (year_filing_for IS NULL OR id IS NULL)
              {quality_clause}
            ORDER BY establishment_id, source_file
            LIMIT ? OFFSET ?
            """,
            [employer_key, limit + 1, cursor["nulls"]],
        )
        page = rows[:limit]
        nxt = {"nulls": cursor["nulls"] + len(page)} if len(rows) > limit else None
        return page, nxt
    params: list = [employer_key]
    after = ""
    if cursor and "year" in cursor:
        after = " AND (year_filing_for, id) > (?, ?)"
        params.extend([cursor["year"], cursor["id"]])
    params.append(limit + 1)
    rows = _fetch(
        connection,
        f"""
        SELECT * FROM {table}
        WHERE ({employer_match}) = ?
          AND year_filing_for IS NOT NULL
          AND id IS NOT NULL
          {quality_clause}
          {after}
        ORDER BY year_filing_for, id
        LIMIT ?
        """,
        params,
    )
    if len(rows) > limit:
        page = rows[:limit]
        last = page[-1]
        return page, {"year": int(last["year_filing_for"]), "id": int(last["id"])}
    probe = _fetch(
        connection,
        f"""
        SELECT 1 AS present FROM {table}
        WHERE ({employer_match}) = ?
          AND (year_filing_for IS NULL OR id IS NULL)
          {quality_clause}
        LIMIT 1
        """,
        [employer_key],
    )
    if not probe:
        return rows, None
    room = limit - len(rows)
    if room == 0:
        return rows, {"nulls": 0}
    tail = _fetch(
        connection,
        f"""
        SELECT * FROM {table}
        WHERE ({employer_match}) = ?
          AND (year_filing_for IS NULL OR id IS NULL)
          {quality_clause}
        ORDER BY establishment_id, source_file
        LIMIT ?
        """,
        [employer_key, room + 1],
    )
    page = rows + tail[:room]
    nxt = {"nulls": len(tail[:room])} if len(tail) > room else None
    return page, nxt


def _company_page_body(employer_key: str, rows: list[dict], cursor: dict | None, limit: int) -> dict:
    return {
        "key": employer_key,
        "ein": _ein_from_key(employer_key),
        "data": rows,
        "next": encode_company_cursor(cursor),
        "page": {"limit": limit},
    }


def _company_search_body(text: str | None, keys: list[str], rows: list[dict], cursor: dict | None, limit: int) -> dict:
    return {
        "q": text,
        "keys": keys,
        "data": rows,
        "next": encode_company_cursor(cursor),
        "page": {"limit": limit},
    }


def json_token(pointer: dict | None) -> str:
    if not pointer:
        return "empty"
    return str(pointer.get("revision")) + "|" + str(pointer.get("built_at"))


def _page(rows: list[dict], limit: int, offset: int, total, ready: bool, filters: Filters) -> dict:
    return {
        "data": rows,
        "page": {"limit": limit, "offset": offset, "total": int(total or 0)},
        "ready": ready,
        "filters": filters.public(),
    }


def _aggregates(connection, filters: Filters, ready: bool) -> dict:
    where, params = filters.summary_clause(text=False, size=False, hours=False)
    grouped = _fetch(
        connection,
        f"""
        WITH base AS (
          SELECT
            year_filing_for AS filing_year,
            state AS state_code,
            substr(naics_code, 1, 2) AS naics2,
            establishment_id,
            total_hours_worked,
            total_deaths,
            total_dafw_cases,
            total_djtr_cases,
            total_other_cases,
            total_dafw_days,
            recordable_cases,
            dart_cases
          FROM summary_rates
          WHERE {where}
        )
        SELECT
          GROUPING(filing_year) AS g_year,
          GROUPING(state_code) AS g_state,
          GROUPING(naics2) AS g_naics,
          filing_year,
          state_code,
          naics2,
          COUNT(*) AS filings,
          COUNT(DISTINCT establishment_id) AS establishments,
          SUM(CASE WHEN total_hours_worked > 0 THEN total_hours_worked ELSE 0 END) AS hours,
          SUM(COALESCE(total_deaths, 0)) AS deaths,
          SUM(COALESCE(total_dafw_cases, 0)) AS dafw_cases,
          SUM(COALESCE(total_djtr_cases, 0)) AS djtr_cases,
          SUM(COALESCE(total_other_cases, 0)) AS other_cases,
          SUM(COALESCE(recordable_cases, 0)) AS recordable_cases,
          SUM(CASE WHEN total_hours_worked > 0 THEN COALESCE(recordable_cases, 0) ELSE 0 END) AS recordable_with_hours,
          SUM(COALESCE(dart_cases, 0)) AS dart_cases,
          SUM(CASE WHEN total_hours_worked > 0 THEN COALESCE(dart_cases, 0) ELSE 0 END) AS dart_with_hours,
          SUM(COALESCE(total_dafw_days, 0)) AS dafw_days
        FROM base
        GROUP BY GROUPING SETS ((), (filing_year), (state_code), (naics2))
        """,
        params,
    )
    case_where, case_params = filters.case_clause(text=False, outcome=False, dates=False)
    case_rows = _fetch(
        connection,
        f"""
        SELECT
          COUNT(*) AS case_rows,
          COUNT(*) FILTER (WHERE incident_outcome = '1') AS deaths,
          COUNT(*) FILTER (WHERE incident_outcome = '2') AS dafw,
          COUNT(*) FILTER (WHERE incident_outcome = '3') AS job_transfer,
          COUNT(*) FILTER (WHERE incident_outcome = '4') AS other
        FROM case_labeled
        WHERE {case_where}
        """,
        case_params,
    )
    overview = None
    by_year = []
    by_state = []
    by_industry = []
    for row in grouped:
        year_group = bool(int(row["g_year"]))
        state_group = bool(int(row["g_state"]))
        naics_group = bool(int(row["g_naics"]))
        if year_group and state_group and naics_group:
            overview = _metrics(row)
        elif not year_group and state_group and naics_group:
            item = _metrics(row)
            item["year"] = row["filing_year"]
            by_year.append(item)
        elif year_group and not state_group and naics_group and row["state_code"]:
            item = _metrics(row)
            item["state"] = row["state_code"]
            item["label"] = STATE_NAMES.get(row["state_code"], row["state_code"])
            by_state.append(item)
        elif year_group and state_group and not naics_group and row["naics2"]:
            item = _metrics(row)
            item["naics"] = row["naics2"]
            item["label"] = NAICS2.get(row["naics2"], f"NAICS {row['naics2']}")
            by_industry.append(item)
    by_year.sort(key=lambda item: item["year"] or 0)
    by_state.sort(key=lambda item: item["recordable_cases"], reverse=True)
    by_industry.sort(key=lambda item: item["recordable_cases"], reverse=True)
    cases = case_rows[0] if case_rows else {}
    return {
        "ready": ready,
        "filters": filters.public(),
        "overview": overview or _empty_metrics(),
        "by_year": by_year,
        "by_state": by_state,
        "by_industry": by_industry,
        "cases": {
            "rows": int(cases.get("case_rows") or 0),
            "deaths": int(cases.get("deaths") or 0),
            "dafw": int(cases.get("dafw") or 0),
            "job_transfer": int(cases.get("job_transfer") or 0),
            "other": int(cases.get("other") or 0),
        },
    }
