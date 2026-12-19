"""Paths, memory cap, and the API key."""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from risk_intel.errors import ConfigError


def find_root() -> Path:
    env = os.environ.get("RISK_INTEL_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    here = Path(__file__).resolve()
    candidate = here.parents[2]
    if (candidate / "pyproject.toml").is_file():
        return candidate
    cwd = Path.cwd().resolve()
    if (cwd / "pyproject.toml").is_file():
        return cwd
    return cwd


def _memory_limit(raw: str) -> str:
    match = re.fullmatch(r"(\d+)(MB|GB)", raw.strip().upper())
    if not match:
        raise ConfigError("RISK_INTEL_MEMORY must look like 1280MB or 2GB.")
    amount = int(match.group(1))
    unit = match.group(2)
    megabytes = amount * 1024 if unit == "GB" else amount
    if megabytes < 256 or megabytes > 4096:
        raise ConfigError("RISK_INTEL_MEMORY must stay between 256MB and 4096MB.")
    return f"{megabytes}MB"


def _port(raw: str) -> int:
    try:
        port = int(raw)
    except ValueError as exc:
        raise ConfigError("RISK_INTEL_PORT must be a number.") from exc
    if port < 1 or port > 65535:
        raise ConfigError("RISK_INTEL_PORT must be between 1 and 65535.")
    return port


def _threads(raw: str) -> int:
    try:
        threads = int(raw)
    except ValueError as exc:
        raise ConfigError("RISK_INTEL_THREADS must be a number.") from exc
    return min(3, max(1, threads))


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    warehouse: Path
    host: str
    port: int
    memory_limit: str
    threads: int
    page_max: int
    rate_per_min: int
    cors_origins: tuple[str, ...]
    api_key: str | None

    @classmethod
    def from_env(cls) -> Settings:
        root = find_root()
        data_dir = Path(os.environ.get("RISK_INTEL_DATA_DIR", root / "data")).expanduser()
        warehouse = Path(os.environ.get("RISK_INTEL_WAREHOUSE", root / "warehouse")).expanduser()
        if not data_dir.is_absolute():
            data_dir = root / data_dir
        if not warehouse.is_absolute():
            warehouse = root / warehouse
        origins = tuple(
            part.strip()
            for part in os.environ.get("RISK_INTEL_CORS", "").split(",")
            if part.strip()
        )
        key = os.environ.get("RISK_INTEL_API_KEY", "").strip() or None
        try:
            rate = int(os.environ.get("RISK_INTEL_RATE_PER_MIN", "180"))
        except ValueError as exc:
            raise ConfigError("RISK_INTEL_RATE_PER_MIN must be a number.") from exc
        rate = min(600, max(30, rate))
        return cls(
            root=root,
            data_dir=data_dir.resolve(),
            warehouse=warehouse.resolve(),
            host=os.environ.get("RISK_INTEL_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_port(os.environ.get("RISK_INTEL_PORT", "8080")),
            memory_limit=_memory_limit(os.environ.get("RISK_INTEL_MEMORY", "1280MB")),
            threads=_threads(os.environ.get("RISK_INTEL_THREADS", "2")),
            page_max=100,
            rate_per_min=rate,
            cors_origins=origins,
            api_key=key,
        )

    def ensure_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        path = self.warehouse / "api_key"
        if path.is_file():
            existing = path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        self.warehouse.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_urlsafe(24)
        path.write_text(generated + "\n", encoding="utf-8")
        return generated
