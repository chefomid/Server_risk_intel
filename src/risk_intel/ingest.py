"""Import CSV and ZIP files from the data folder without loading them into memory.

A second scan skips files whose size and modified time have not changed.
New files with the same columns are picked up from the header, including files
added in subfolders later.
"""

from __future__ import annotations

import codecs
import gc
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import duckdb

from risk_intel import catalog
from risk_intel.config import Settings
from risk_intel.errors import IngestBusy
from risk_intel.employer import (
    canonical_ein_sql,
    ein_digits_sql,
    employer_key_from_parts_sql,
    folded_company_sql,
    valid_ein_digits_sql,
)
from risk_intel.schema import DATASETS, GENERATED_COLUMNS
from risk_intel.util import ident, is_safe_ident, safe_piece, sql_string

log = logging.getLogger("risk_intel")

MAX_MEMBER_BYTES = 4 * 1024**3
DISK_HEADROOM = 1024**3
# delim and quote are pinned on purpose. With null_padding turned on, DuckDB's
# sniffer treats a fully quoted header ("id","company_name",...) as a single
# column, so 2018-2020 summaries and the 2024 case file never match a dataset.
CSV_OPTIONS = (
    "header=true, all_varchar=true, normalize_names=true, encoding='utf-8', "
    "strict_mode=false, ignore_errors=true, null_padding=true, parallel=false, "
    "delim=',', quote='\"', escape='\"', "
    "max_line_size=5000000, sample_size=2048"
)


@dataclass
class Payload:
    key: str
    archive: Path
    archive_rel: str
    member_name: str | None
    member_label: str | None
    size_bytes: int


@dataclass
class Report:
    converted: int = 0
    skipped: int = 0
    restored: int = 0
    unsupported: int = 0
    errors: int = 0
    messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "converted": self.converted,
            "skipped": self.skipped,
            "restored": self.restored,
            "unsupported": self.unsupported,
            "errors": self.errors,
            "messages": self.messages,
        }


def classify_columns(columns: set[str]) -> str | None:
    if "case_number" in columns:
        return "case_detail"
    if "total_dafw_cases" in columns or "no_injuries_illnesses" in columns:
        return "summary_300a"
    return None


def configure_duckdb(connection, settings: Settings) -> None:
    connection.execute(f"SET memory_limit='{settings.memory_limit}'")
    connection.execute(f"SET threads={int(settings.threads)}")
    connection.execute("SET preserve_insertion_order=false")
    connection.execute("SET enable_progress_bar=false")
    temporary = settings.warehouse / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    connection.execute(f"SET temp_directory={sql_string(temporary.as_posix())}")
    try:
        connection.execute("SET max_temp_directory_size='8GB'")
    except duckdb.Error:
        pass


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        access = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(access, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return ctypes.get_last_error() == 5
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class IngestLock:
    def __init__(self, path: Path):
        self.path = path
        self.held = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._stale():
                    try:
                        self.path.unlink()
                    except FileNotFoundError:
                        pass
                    continue
                raise IngestBusy("A scan is already running.")
            else:
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                self.held = True
                return

    def _stale(self) -> bool:
        try:
            pid = int(self.path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return True
        return not pid_alive(pid)

    def release(self) -> None:
        if not self.held:
            return
        try:
            current = int(self.path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            current = None
        if current == os.getpid():
            self.path.unlink(missing_ok=True)
        self.held = False


def _status_path(settings: Settings) -> Path:
    return settings.warehouse / "ingest_status.json"


def read_status(settings: Settings) -> dict:
    path = _status_path(settings)
    if not path.is_file():
        return {"state": "idle"}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"state": "idle"}


def write_status(settings: Settings, **values) -> None:
    current = read_status(settings)
    current.update(values)
    path = _status_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(current, indent=2), encoding="utf-8")
    temporary.replace(path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _signature(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def _rel(settings: Settings, path: Path) -> str:
    try:
        return path.resolve().relative_to(settings.root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def discover(settings: Settings) -> list[Payload]:
    data_dir = settings.data_dir.resolve()
    if not data_dir.is_dir():
        return []
    payloads: list[Payload] = []
    files = sorted(
        path
        for path in data_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in {".csv", ".zip"}
    )
    for path in files:
        resolved = path.resolve()
        try:
            resolved.relative_to(data_dir)
        except ValueError:
            continue
        relative_parts = resolved.relative_to(data_dir).parts
        if any(part.startswith(".") or part.startswith("~$") for part in relative_parts):
            continue
        if resolved.stat().st_size < 8:
            continue
        archive_rel = _rel(settings, resolved)
        if resolved.suffix.lower() == ".csv":
            payloads.append(
                Payload(archive_rel, resolved, archive_rel, None, None, resolved.stat().st_size)
            )
            continue
        payloads.extend(_zip_payloads(settings, resolved, archive_rel))
    return payloads


def _zip_payloads(settings: Settings, path: Path, archive_rel: str) -> list[Payload]:
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return [Payload(archive_rel, path, archive_rel, None, None, path.stat().st_size)]
    with archive:
        members = []
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("__MACOSX/") or "/__MACOSX/" in name:
                continue
            base = PurePosixPath(name).name
            if not base or base.startswith(".") or base.startswith("~$"):
                continue
            if not base.lower().endswith(".csv"):
                continue
            if info.file_size <= 0:
                continue
            members.append(info)
        if not members:
            return [Payload(archive_rel, path, archive_rel, None, None, path.stat().st_size)]
        names = [PurePosixPath(info.filename).name for info in members]
        totals: dict[str, int] = {}
        for name in names:
            totals[name] = totals.get(name, 0) + 1
        seen: dict[str, int] = {}
        payloads = []
        for info, base in zip(members, names):
            seen[base] = seen.get(base, 0) + 1
            label = base if totals[base] == 1 else f"{seen[base]}-{base}"
            payloads.append(
                Payload(
                    key=f"{archive_rel}#{label}",
                    archive=path,
                    archive_rel=archive_rel,
                    member_name=info.filename,
                    member_label=label,
                    size_bytes=info.file_size,
                )
            )
        return payloads


def _parquet_exists(row: dict | None) -> bool:
    if not row or not row.get("parquet_json"):
        return False
    paths = json.loads(row["parquet_json"])
    return bool(paths) and all(Path(item).is_file() for item in paths)


def _should_skip(prev: dict | None, signature: str, force: bool) -> bool:
    if force or not prev or prev.get("source_sig") != signature:
        return False
    if prev["status"] in {"unsupported", "error"}:
        return True
    if prev["status"] == "ingested" and _parquet_exists(prev):
        return True
    return False


def _bytes_unchanged(prev: dict | None, digest: str) -> bool:
    if not prev:
        return False
    if prev["status"] == "ingested" and prev.get("loaded_sha") == digest and _parquet_exists(prev):
        return True
    if prev.get("content_sha") == digest and prev["status"] in {"error", "unsupported"}:
        return True
    if (
        prev["status"] == "ingested"
        and prev.get("content_sha") == digest
        and prev.get("loaded_sha") not in (None, digest)
        and _parquet_exists(prev)
    ):
        return True
    return False


def run_ingest(settings: Settings, force: bool = False, clock=None) -> Report:
    lock = IngestLock(settings.warehouse / "ingest.lock")
    lock.acquire()
    report = Report()
    now = clock or (lambda: datetime.now(timezone.utc))
    staging = settings.warehouse / "staging"
    try:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        payloads = discover(settings)
        write_status(
            settings,
            state="running",
            started_at=_iso(now()),
            finished_at=None,
            files_total=len(payloads),
            files_done=0,
            current_file=None,
            message=None,
            errors=[],
        )
        log.info(
            "Scan started. %s file(s). Memory %s, %s thread(s).",
            len(payloads),
            settings.memory_limit,
            settings.threads,
        )
        seen: set[str] = set()
        grouped: dict[Path, list[Payload]] = {}
        for payload in payloads:
            grouped.setdefault(payload.archive, []).append(payload)
            seen.add(payload.key)

        done = 0
        for archive, group in grouped.items():
            signature = _signature(archive)
            if all(_should_skip(catalog.get_source(settings, item.key), signature, force) for item in group):
                report.skipped += len(group)
                done += len(group)
                write_status(settings, files_done=done, current_file=None)
                continue
            digest = _sha256(archive)
            for payload in group:
                done += 1
                write_status(settings, files_done=done, current_file=payload.key)
                _process_payload(
                    settings,
                    payload,
                    signature,
                    digest,
                    force,
                    now,
                    staging,
                    report,
                )
                gc.collect()

        removed = _mark_removed(settings, seen, now)
        if removed:
            report.messages.append(f"{removed} file(s) are no longer in the data folder.")
        _rebuild_if_needed(settings, force_rebuild=force)
        message = (
            f"Converted {report.converted}, skipped {report.skipped}, "
            f"restored {report.restored}, unsupported {report.unsupported}, "
            f"errors {report.errors}."
        )
        write_status(
            settings,
            state="done" if report.errors == 0 else "error",
            finished_at=_iso(now()),
            current_file=None,
            message=message,
            files_done=len(payloads),
        )
        log.info(message)
        return report
    except Exception as exc:
        log.exception("Scan failed")
        write_status(
            settings,
            state="error",
            finished_at=_iso(datetime.now(timezone.utc)),
            current_file=None,
            message=str(exc)[:500],
        )
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        lock.release()


def _process_payload(
    settings: Settings,
    payload: Payload,
    signature: str,
    digest: str,
    force: bool,
    now,
    staging: Path,
    report: Report,
) -> None:
    log.info("Reading %s", payload.key)
    prev = catalog.get_source(settings, payload.key)
    if not force and prev and prev["status"] == "missing":
        if prev.get("loaded_sha") == digest and _parquet_exists(prev):
            _save(
                settings,
                prev,
                signature=signature,
                content_sha=digest,
                loaded_sha=digest,
                status="ingested",
                message=None,
                ingested_at=_iso(now()),
            )
            report.restored += 1
            log.info("Restored %s", payload.key)
            return
    if _should_skip(prev, signature, force):
        report.skipped += 1
        return
    if not force and _bytes_unchanged(prev, digest):
        catalog.touch_signature(settings, payload.key, signature)
        report.skipped += 1
        log.info("Unchanged bytes, skipped %s", payload.key)
        return

    extracted: Path | None = None
    temporary: Path | None = None
    try:
        csv_path = payload.archive
        if payload.member_name is not None:
            extracted = _extract_member(settings, payload, staging)
            csv_path = extracted
        elif payload.archive.suffix.lower() == ".zip":
            raise RuntimeError("The zip file does not contain a CSV.")
        ready, temporary, replaced = _prepare_utf8(csv_path, staging)
        result = _convert_csv(
            settings,
            ready,
            payload,
            digest,
            _iso(now()),
        )
        if replaced:
            result.message = _join_message(result.message, "Some characters could not be decoded and were replaced.")
        old_paths = json.loads(prev["parquet_json"]) if prev and prev.get("parquet_json") else []
        for old in old_paths:
            if old not in result.paths:
                Path(old).unlink(missing_ok=True)
        _save(
            settings,
            prev,
            rel_path=payload.key,
            signature=signature,
            content_sha=digest,
            loaded_sha=digest,
            size_bytes=payload.size_bytes,
            dataset=result.dataset,
            status=result.status,
            message=result.message,
            row_count=result.rows,
            columns_json=json.dumps(result.columns),
            parquet_json=json.dumps(result.paths) if result.paths else None,
            ingested_at=_iso(now()) if result.status == "ingested" else (prev or {}).get("ingested_at"),
        )
        if result.status == "unsupported":
            report.unsupported += 1
            log.info("Unsupported layout %s", payload.key)
        else:
            report.converted += 1
            log.info("Imported %s (%s rows)", payload.key, result.rows)
    except Exception as exc:
        log.exception("Failed %s", payload.key)
        report.errors += 1
        message = str(exc)[:500]
        report.messages.append(f"{payload.key}: {message}")
        errors = read_status(settings).get("errors") or []
        errors.append({"file": payload.key, "message": message})
        write_status(settings, errors=errors)
        if prev and prev["status"] == "ingested" and _parquet_exists(prev):
            _save(
                settings,
                prev,
                signature=signature,
                content_sha=digest,
                status="ingested",
                message=f"Kept the previous import. The current file failed: {message}",
            )
        else:
            _save(
                settings,
                prev,
                rel_path=payload.key,
                signature=signature,
                content_sha=digest,
                loaded_sha=None,
                size_bytes=payload.size_bytes,
                dataset=None if not prev else prev.get("dataset"),
                status="error",
                message=message,
                row_count=None,
                columns_json=None,
                parquet_json=None,
                ingested_at=None,
            )
    finally:
        if extracted is not None:
            extracted.unlink(missing_ok=True)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _extract_member(settings: Settings, payload: Payload, staging: Path) -> Path:
    if payload.size_bytes > MAX_MEMBER_BYTES:
        raise RuntimeError("The CSV inside the zip is larger than 4 GB, so it was not unpacked.")
    free = shutil.disk_usage(settings.warehouse).free
    if free < payload.size_bytes + DISK_HEADROOM:
        raise RuntimeError("Not enough free disk space to unpack this file.")
    label = payload.member_label or "member.csv"
    if Path(label).name != label or payload.member_name is None:
        raise RuntimeError("Unsafe name inside the zip.")
    dest = staging / f"extract-{safe_piece(label, 50)}.csv"
    if not dest.resolve().is_relative_to(staging.resolve()):
        raise RuntimeError("Unsafe name inside the zip.")
    with zipfile.ZipFile(payload.archive) as archive:
        info = next(item for item in archive.infolist() if item.filename == payload.member_name)
        with archive.open(info, "r") as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out, length=1024 * 1024)
    return dest


def _prepare_utf8(path: Path, staging: Path) -> tuple[Path, Path | None, bool]:
    with path.open("rb") as handle:
        sample = handle.read(1024 * 1024)
    if sample.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        try:
            sample.decode("utf-8")
            return path, None, False
        except UnicodeDecodeError:
            encoding = "cp1252"
    free = shutil.disk_usage(staging).free
    if free < path.stat().st_size + DISK_HEADROOM:
        raise RuntimeError("Not enough free disk space to read this file's text encoding.")
    dest = staging / f"utf8-{safe_piece(path.name, 50)}.csv"
    replaced = False
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    try:
        with path.open("rb") as src, dest.open("w", encoding="utf-8", newline="") as out:
            while True:
                chunk = src.read(4 * 1024 * 1024)
                if not chunk:
                    out.write(decoder.decode(b"", final=True))
                    break
                out.write(decoder.decode(chunk))
    except UnicodeDecodeError:
        replaced = True
        decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        with path.open("rb") as src, dest.open("w", encoding="utf-8", newline="") as out:
            while True:
                chunk = src.read(4 * 1024 * 1024)
                if not chunk:
                    out.write(decoder.decode(b"", final=True))
                    break
                out.write(decoder.decode(chunk))
    return dest, dest, replaced


@dataclass
class Converted:
    dataset: str | None
    status: str
    rows: int | None
    columns: list[str]
    paths: list[str]
    message: str | None = None


def _convert_csv(settings: Settings, csv_path: Path, payload: Payload, digest: str, ingested_at: str) -> Converted:
    connection = duckdb.connect()
    out_path: Path | None = None
    try:
        configure_duckdb(connection, settings)
        columns = [
            row[0]
            for row in connection.execute(
                f"DESCRIBE SELECT * FROM read_csv({sql_string(csv_path.as_posix())}, {CSV_OPTIONS})"
            ).fetchall()
        ]
        dataset = classify_columns(set(columns))
        if dataset is None:
            return Converted(None, "unsupported", None, columns, [], "The columns do not match Form 300A or case detail, so this file was left out.")
        fields = DATASETS[dataset]
        select = _select_list(fields, set(columns), payload.key, ingested_at)
        stem = safe_piece(Path(payload.archive_rel).stem)
        member = safe_piece(payload.member_label, 30) if payload.member_label else ""
        name = f"{digest[:12]}_{stem}" + (f"_{member}" if member else "")
        out_dir = settings.warehouse / "parquet" / dataset
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{name}.parquet"
        copy_sql = (
            f"COPY (SELECT {select} FROM read_csv({sql_string(csv_path.as_posix())}, {CSV_OPTIONS})) "
            f"TO {sql_string(out_path.as_posix())} "
            "(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000)"
        )
        try:
            connection.execute(copy_sql)
        except duckdb.Error:
            if out_path.exists():
                out_path.unlink()
            raise
        rows = connection.execute(
            f"SELECT COUNT(*) FROM read_parquet({sql_string(out_path.as_posix())})"
        ).fetchone()[0]
        if not rows:
            out_path.unlink(missing_ok=True)
            raise RuntimeError("No rows were read. The file may be empty or every row was rejected.")
        message = None
        try:
            rejected = connection.execute("SELECT COUNT(*) FROM reject_errors").fetchone()
            if rejected and rejected[0]:
                message = f"{int(rejected[0])} malformed rows were skipped."
        except duckdb.Error:
            pass
        return Converted(dataset, "ingested", int(rows), columns, [out_path.resolve().as_posix()], message)
    except Exception:
        if out_path is not None and out_path.exists():
            out_path.unlink(missing_ok=True)
        raise
    finally:
        connection.close()


def _select_list(fields, columns: set[str], source_name: str, ingested_at: str) -> str:
    parts = [field_expr(item, columns) for item in fields if item.name not in {"source_file", "source_ingested_at"}]
    parts.append(f"{sql_string(source_name)} AS {ident('source_file')}")
    parts.append(f"CAST({sql_string(ingested_at)} AS TIMESTAMP) AS {ident('source_ingested_at')}")
    known = {item.name for item in fields} | {"year_of_filing"} | GENERATED_COLUMNS
    for name in sorted(columns - known):
        if is_safe_ident(name):
            parts.append(f"{_varchar_sql(name)} AS {ident(name)}")
    return ", ".join(parts)


def field_expr(field, columns: set[str]) -> str:
    if field.name == "year_filing_for":
        sources = [name for name in ("year_filing_for", "year_of_filing") if name in columns]
        if not sources:
            inner = "CAST(NULL AS BIGINT)"
        elif len(sources) == 1:
            inner = _numeric_sql(sources[0], "bigint")
        else:
            inner = f"COALESCE({_numeric_sql(sources[0], 'bigint')}, {_numeric_sql(sources[1], 'bigint')})"
        return f"{inner} AS {ident(field.name)}"
    if field.name not in columns:
        return f"CAST(NULL AS { _sql_type(field.kind) }) AS {ident(field.name)}"
    if field.name == "state":
        expr = _state_sql("state")
    elif field.kind == "varchar":
        expr = _varchar_sql(field.name)
    elif field.kind == "date":
        expr = _date_sql(field.name)
    elif field.kind in {"bigint", "double"}:
        expr = _numeric_sql(field.name, field.kind)
    else:
        expr = f"TRY_CAST({ident(field.name)} AS TIMESTAMP)"
    return f"{expr} AS {ident(field.name)}"


def _sql_type(kind: str) -> str:
    from risk_intel.schema import SQL_TYPE

    return SQL_TYPE[kind]


def _varchar_sql(column: str) -> str:
    # Some ITA text fields are published as """Name""", which is a real quote
    # wrapped around the value. Drop that outer pair after the CSV parse.
    bare = f"TRIM(BOTH '\"' FROM TRIM({ident(column)}))"
    return f"NULLIF(TRIM(regexp_replace({bare}, '\\s+', ' ', 'g')), '')"


def _state_sql(column: str) -> str:
    text = _varchar_sql(column)
    return f"CASE WHEN length({text}) = 2 THEN upper({text}) ELSE {text} END"


def _numeric_sql(column: str, kind: str) -> str:
    cast = "BIGINT" if kind == "bigint" else "DOUBLE"
    raw = f"NULLIF(TRIM(REPLACE({ident(column)}, ',', '')), '')"
    return f"TRY_CAST({raw} AS {cast})"


def _date_sql(column: str) -> str:
    text = f"NULLIF(TRIM({ident(column)}), '')"
    iso = r"'^[0-9]{4}-[0-9]{2}-[0-9]{2}$'"
    us = r"'^[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}$'"
    year = f"TRY_CAST(regexp_extract({text}, '/([0-9]{{4}})$', 1) AS INTEGER)"
    month = f"TRY_CAST(regexp_extract({text}, '^([0-9]{{1,2}})/', 1) AS INTEGER)"
    day = f"TRY_CAST(regexp_extract({text}, '/([0-9]{{1,2}})/', 1) AS INTEGER)"
    return (
        "TRY_CAST(CASE "
        f"WHEN regexp_matches({text}, {iso}) THEN {text} "
        f"WHEN regexp_matches({text}, {us}) THEN printf('%04d-%02d-%02d', {year}, {month}, {day}) "
        "ELSE NULL END AS DATE)"
    )


def _save(settings: Settings, prev: dict | None, **changes) -> None:
    base = {
        "rel_path": None,
        "source_sig": None,
        "content_sha": None,
        "loaded_sha": None,
        "size_bytes": None,
        "dataset": None,
        "status": "error",
        "message": None,
        "row_count": None,
        "columns_json": None,
        "parquet_json": None,
        "ingested_at": None,
        "updated_at": _iso(datetime.now(timezone.utc)),
    }
    if prev:
        for key in list(base):
            if key in prev:
                base[key] = prev[key]
    mapping = {
        "rel_path": "rel_path",
        "signature": "source_sig",
        "content_sha": "content_sha",
        "loaded_sha": "loaded_sha",
        "size_bytes": "size_bytes",
        "dataset": "dataset",
        "status": "status",
        "message": "message",
        "row_count": "row_count",
        "columns_json": "columns_json",
        "parquet_json": "parquet_json",
        "ingested_at": "ingested_at",
    }
    for key, value in changes.items():
        if key not in mapping:
            raise KeyError(key)
        base[mapping[key]] = value
    base["updated_at"] = _iso(datetime.now(timezone.utc))
    catalog.upsert_source(settings, base)


def _mark_removed(settings: Settings, seen: set[str], now) -> int:
    removed = 0
    for row in catalog.list_sources(settings):
        if row["rel_path"] in seen or row["status"] == "missing":
            continue
        catalog.mark_missing(settings, row["rel_path"], _iso(now()))
        removed += 1
        log.info("Missing %s", row["rel_path"])
    return removed


def _rebuild_if_needed(settings: Settings, force_rebuild: bool) -> None:
    rev = catalog.revision(settings)
    pointer = load_pointer(settings)
    if not force_rebuild and pointer and pointer.get("revision") == rev:
        log.info("Search tables are already current.")
        return
    log.info("Building search tables.")
    write_status(settings, current_file="Building search tables", message="Reading imported files into the search tables.")
    _rebuild(settings, rev)


def load_pointer(settings: Settings) -> dict | None:
    path = settings.warehouse / "serving" / "current.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _rebuild(settings: Settings, rev: str) -> None:
    serving = settings.warehouse / "serving"
    serving.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect()
    built: dict[str, dict | None] = {}
    try:
        configure_duckdb(connection, settings)
        interim: dict[str, dict | None] = {}
        for dataset in ("summary_300a", "case_detail"):
            paths = catalog.parquet_paths(settings, dataset)
            interim[dataset] = _write_serving(connection, serving, dataset, paths)
        built = _finalize_serving(connection, serving, interim)
    finally:
        connection.close()
    pointer = {
        "revision": rev,
        "built_at": _iso(datetime.now(timezone.utc)),
        "summary_300a": built.get("summary_300a"),
        "case_detail": built.get("case_detail"),
        "employer_accounts": built.get("employer_accounts"),
        "employer_names": built.get("employer_names"),
    }
    path = serving / "current.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(pointer, indent=2), encoding="utf-8")
    temporary.replace(path)
    keep = _serving_files_from_pointer(pointer)
    for old in serving.glob("*.parquet"):
        if old.name not in keep:
            try:
                old.unlink()
            except OSError:
                log.info("Left %s in place until the server releases it.", old.name)


def _serving_files_from_pointer(pointer: dict) -> set[str]:
    keep: set[str] = set()
    for key in ("summary_300a", "case_detail", "employer_accounts", "employer_names"):
        info = pointer.get(key)
        if info and info.get("file"):
            keep.add(info["file"])
    return keep


def _serving_path(serving: Path, info: dict | None) -> Path | None:
    if not info or not info.get("file"):
        return None
    path = serving / info["file"]
    return path if path.is_file() else None


def _all_ein_digits_cte(summary_path: Path | None, case_path: Path | None) -> str:
    parts: list[str] = []
    if summary_path is not None:
        parts.append(f"SELECT ein FROM read_parquet({sql_string(summary_path.as_posix())})")
    if case_path is not None:
        parts.append(f"SELECT ein FROM read_parquet({sql_string(case_path.as_posix())})")
    if not parts:
        return "SELECT CAST(NULL AS VARCHAR) AS d WHERE false"
    union = " UNION ALL ".join(parts)
    digits = ein_digits_sql("ein")
    valid = valid_ein_digits_sql(digits)
    return f"""
        SELECT DISTINCT {digits} AS d
        FROM ({union}) u
        WHERE {valid} AND length({digits}) BETWEEN 8 AND 9
    """


def _employer_key_expr() -> str:
    digits = ein_digits_sql("ein")
    folded = folded_company_sql("company_name")
    canonical = canonical_ein_sql(digits)
    return employer_key_from_parts_sql(canonical, folded)


def _copy_enriched_facts(
    connection,
    serving: Path,
    dataset: str,
    interim_path: Path,
    nine_cte: str,
) -> dict | None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest = serving / f"{dataset}-{stamp}.parquet"
    key_expr = _employer_key_expr()
    query = f"""
        COPY (
          WITH all_ein_digits AS (
            {nine_cte}
          ),
          src AS (
            SELECT * FROM read_parquet({sql_string(interim_path.as_posix())})
          )
          SELECT src.* EXCLUDE (employer_key), ({key_expr}) AS employer_key
          FROM src
        ) TO {sql_string(dest.as_posix())} (FORMAT PARQUET, COMPRESSION SNAPPY, ROW_GROUP_SIZE 100000)
    """
    connection.execute(query)
    rows = connection.execute(
        f"SELECT COUNT(*) FROM read_parquet({sql_string(dest.as_posix())})"
    ).fetchone()[0]
    if not rows:
        dest.unlink(missing_ok=True)
        return None
    return {"file": dest.name, "rows": int(rows)}


def _write_employer_directory(
    connection,
    serving: Path,
    summary_path: Path | None,
    case_path: Path | None,
) -> tuple[dict | None, dict | None]:
    parts: list[str] = []
    if summary_path is not None:
        parts.append(
            f"""
            SELECT employer_key, company_name, establishment_id, year_filing_for, 'summary' AS src
            FROM read_parquet({sql_string(summary_path.as_posix())})
            """
        )
    if case_path is not None:
        parts.append(
            f"""
            SELECT employer_key, company_name, establishment_id, year_filing_for, 'case' AS src
            FROM read_parquet({sql_string(case_path.as_posix())})
            """
        )
    if not parts:
        return None, None
    combined = " UNION ALL ".join(parts)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    names_dest = serving / f"employer_names-{stamp}.parquet"
    accounts_dest = serving / f"employer_accounts-{stamp}.parquet"
    names_sql = f"""
        COPY (
          WITH combined AS (
            {combined}
          )
          SELECT
            employer_key,
            company_name,
            COUNT(*) AS rows,
            COUNT(*) FILTER (WHERE src = 'summary') AS filings,
            COUNT(*) FILTER (WHERE src = 'case') AS cases,
            MIN(year_filing_for) AS first_year,
            MAX(year_filing_for) AS last_year
          FROM combined
          WHERE company_name IS NOT NULL AND trim(company_name) <> ''
          GROUP BY employer_key, company_name
        ) TO {sql_string(names_dest.as_posix())}
        (FORMAT PARQUET, COMPRESSION SNAPPY, ROW_GROUP_SIZE 100000)
    """
    connection.execute(names_sql)
    accounts_sql = f"""
        COPY (
          WITH combined AS (
            {combined}
          ),
          name_stats AS (
            SELECT
              employer_key,
              company_name,
              COUNT(*) AS rows
            FROM combined
            WHERE company_name IS NOT NULL AND trim(company_name) <> ''
            GROUP BY employer_key, company_name
          ),
          display AS (
            SELECT employer_key, arg_max(company_name, rows) AS display_name
            FROM name_stats
            GROUP BY employer_key
          )
          SELECT
            c.employer_key,
            CASE WHEN c.employer_key LIKE 'ein:%' THEN substr(c.employer_key, 5) ELSE NULL END AS ein,
            d.display_name,
            COALESCE((SELECT COUNT(*) FROM name_stats ns WHERE ns.employer_key = c.employer_key), 0) AS name_count,
            COUNT(DISTINCT c.establishment_id) AS establishments,
            COUNT(*) FILTER (WHERE c.src = 'summary') AS filings,
            COUNT(*) FILTER (WHERE c.src = 'case') AS cases,
            MIN(c.year_filing_for) FILTER (WHERE c.src = 'summary') AS summary_year_min,
            MAX(c.year_filing_for) FILTER (WHERE c.src = 'summary') AS summary_year_max,
            MIN(c.year_filing_for) FILTER (WHERE c.src = 'case') AS case_year_min,
            MAX(c.year_filing_for) FILTER (WHERE c.src = 'case') AS case_year_max
          FROM combined c
          LEFT JOIN display d ON c.employer_key = d.employer_key
          GROUP BY c.employer_key, d.display_name
        ) TO {sql_string(accounts_dest.as_posix())}
        (FORMAT PARQUET, COMPRESSION SNAPPY, ROW_GROUP_SIZE 100000)
    """
    connection.execute(accounts_sql)
    names_rows = connection.execute(
        f"SELECT COUNT(*) FROM read_parquet({sql_string(names_dest.as_posix())})"
    ).fetchone()[0]
    accounts_rows = connection.execute(
        f"SELECT COUNT(*) FROM read_parquet({sql_string(accounts_dest.as_posix())})"
    ).fetchone()[0]
    if not names_rows or not accounts_rows:
        names_dest.unlink(missing_ok=True)
        accounts_dest.unlink(missing_ok=True)
        return None, None
    return (
        {"file": accounts_dest.name, "rows": int(accounts_rows)},
        {"file": names_dest.name, "rows": int(names_rows)},
    )


def _finalize_serving(
    connection,
    serving: Path,
    interim: dict[str, dict | None],
) -> dict[str, dict | None]:
    summary_interim = _serving_path(serving, interim.get("summary_300a"))
    case_interim = _serving_path(serving, interim.get("case_detail"))
    if summary_interim is None and case_interim is None:
        return {
            "summary_300a": None,
            "case_detail": None,
            "employer_accounts": None,
            "employer_names": None,
        }
    nine_cte = _all_ein_digits_cte(summary_interim, case_interim)
    out: dict[str, dict | None] = {
        "summary_300a": None,
        "case_detail": None,
        "employer_accounts": None,
        "employer_names": None,
    }
    summary_final: Path | None = None
    case_final: Path | None = None
    if summary_interim is not None:
        info = _copy_enriched_facts(connection, serving, "summary_300a", summary_interim, nine_cte)
        out["summary_300a"] = info
        if info:
            summary_final = serving / info["file"]
    else:
        out["summary_300a"] = interim.get("summary_300a")
    if case_interim is not None:
        info = _copy_enriched_facts(connection, serving, "case_detail", case_interim, nine_cte)
        out["case_detail"] = info
        if info:
            case_final = serving / info["file"]
    else:
        out["case_detail"] = interim.get("case_detail")
    for path in (summary_interim, case_interim):
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    accounts, names = _write_employer_directory(connection, serving, summary_final, case_final)
    out["employer_accounts"] = accounts
    out["employer_names"] = names
    return out


def _write_serving(connection, serving: Path, dataset: str, paths: list[str]) -> dict | None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest = serving / f"{dataset}-{stamp}.parquet"
    if not paths:
        return None
    listed = ", ".join(sql_string(path) for path in paths)
    query = f"""
        WITH raw AS (
          SELECT * FROM read_parquet([{listed}], union_by_name = true)
        ),
        ranked AS (
          SELECT *, ROW_NUMBER() OVER (
            PARTITION BY id, year_filing_for
            ORDER BY source_ingested_at DESC NULLS LAST, source_file DESC
          ) AS _rn
          FROM raw
          WHERE id IS NOT NULL
        )
        SELECT * EXCLUDE (_rn) FROM ranked WHERE _rn = 1
        UNION ALL BY NAME
        SELECT * FROM raw WHERE id IS NULL
    """
    connection.execute(
        f"COPY ({query}) TO {sql_string(dest.as_posix())} (FORMAT PARQUET, COMPRESSION SNAPPY, ROW_GROUP_SIZE 100000)"
    )
    rows = connection.execute(
        f"SELECT COUNT(*) FROM read_parquet({sql_string(dest.as_posix())})"
    ).fetchone()[0]
    if not rows:
        dest.unlink(missing_ok=True)
        return None
    return {"file": dest.name, "rows": int(rows)}


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _join_message(left: str | None, right: str) -> str:
    if left:
        return f"{left} {right}"
    return right


def spawn_ingest(settings: Settings, force: bool = False) -> str:
    lock_path = settings.warehouse / "ingest.lock"
    probe = IngestLock(lock_path)
    if lock_path.exists() and not probe._stale():
        return "already_running"
    if not settings.data_dir.is_dir():
        raise FileNotFoundError(settings.data_dir)
    settings.warehouse.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["RISK_INTEL_ROOT"] = str(settings.root)
    env["RISK_INTEL_DATA_DIR"] = str(settings.data_dir)
    env["RISK_INTEL_WAREHOUSE"] = str(settings.warehouse)
    env["RISK_INTEL_MEMORY"] = settings.memory_limit
    env["RISK_INTEL_THREADS"] = str(settings.threads)
    env["PYTHONIOENCODING"] = "utf-8"
    if settings.api_key:
        env["RISK_INTEL_API_KEY"] = settings.api_key
    command = [sys.executable, "-m", "risk_intel", "ingest"]
    if force:
        command.append("--force")
    log_path = settings.warehouse / "ingest.log"
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(f"\n--- scan {datetime.now().isoformat()} ---\n")
        handle.flush()
        process = subprocess.Popen(
            command,
            cwd=str(settings.root),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    _SCANS[:] = [item for item in _SCANS if item.poll() is None]
    _SCANS.append(process)
    return "started"


_SCANS: list[subprocess.Popen] = []
