from __future__ import annotations

import json
import os
import platform
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_TARGET_APP_IDS = ["1CV8C", "1CV8", "WebClient"]
DEFAULT_IGNORE_USERS = ["", "DefUser"]
DEFAULT_ERROR_MESSAGE = (
    "Сеанс завершен автоматически: обнаружен более новый дублирующий сеанс."
)


def discover_rac_binary() -> str:
    """Attempt to locate the 1C `rac` utility on Linux or Windows."""
    in_path = shutil.which("rac")
    if in_path:
        return in_path

    system = platform.system().lower()
    candidates: list[Path] = []
    if system == "windows":
        for base in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "1cv8",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "1cv8",
        ):
            if base.exists():
                candidates.extend(sorted(base.glob("8.3.*/bin/rac.exe"), reverse=True))
    else:
        for base in (Path("/opt/1cv8/x86_64"), Path("/opt/1C/v8.3/x86_64")):
            if base.exists():
                current = base / "current" / "rac"
                if current.exists():
                    candidates.append(current)
                candidates.extend(sorted(base.glob("8.3.*/rac"), reverse=True))
                direct = base / "rac"
                if direct.exists():
                    candidates.append(direct)

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return "rac"


@dataclass
class AppConfig:
    rac_path: str = field(default_factory=discover_rac_binary)
    ras_address: str = "localhost:1545"
    cluster_id: str = ""
    cluster_user: str = ""
    cluster_pwd: str = ""
    rac_timeout_sec: int = 30

    poll_interval_sec: int = 15
    dry_run: bool = False
    demo: bool = False

    # Deduplication rules
    target_app_ids: list[str] = field(default_factory=lambda: list(DEFAULT_TARGET_APP_IDS))
    ignore_users: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_USERS))
    include_infobases: list[str] = field(default_factory=list)  # UUIDs or names; empty = all
    exclude_infobases: list[str] = field(default_factory=list)  # UUIDs or names
    group_by: str = "infobase_user"  # "infobase_user" | "infobase_user_app" | "infobase_user_host"
    max_sessions_per_user: int = 1
    user_limits: dict[str, int] = field(default_factory=dict)

    # Safety guards
    min_newest_age_sec: int = 0
    only_hibernated: bool = False
    protect_active_dbms: bool = False
    zombie_after_sec: int = 60

    error_message: str = DEFAULT_ERROR_MESSAGE
    audit_log_path: str = "logs/terminations.jsonl"
    log_level: str = "INFO"

    # Web dashboard
    web_enabled: bool = False
    web_host: str = "0.0.0.0"
    web_port: int = 8080

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        cfg = cls()
        for key, value in data.items():
            if hasattr(cfg, key) and value is not None:
                setattr(cfg, key, value)
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: str | Path | None = None) -> "AppConfig":
        data: dict[str, Any] = {}
        if path is not None:
            p = Path(path)
            if not p.exists():
                raise FileNotFoundError(f"Config file not found: {p}")
            with p.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if not isinstance(loaded, dict):
                raise ValueError("Configuration JSON root must be an object")
            data.update(loaded)

        # Environment variable overrides (convenient for systemd/Docker)
        env_map: dict[str, tuple[str, Any]] = {
            "DEATH1C_RAC_PATH": ("rac_path", str),
            "DEATH1C_RAS_ADDRESS": ("ras_address", str),
            "DEATH1C_CLUSTER_ID": ("cluster_id", str),
            "DEATH1C_CLUSTER_USER": ("cluster_user", str),
            "DEATH1C_CLUSTER_PWD": ("cluster_pwd", str),
            "DEATH1C_POLL_INTERVAL": ("poll_interval_sec", int),
            "DEATH1C_DRY_RUN": ("dry_run", lambda v: v.lower() in ("1", "true", "yes", "on")),
            "DEATH1C_AUDIT_LOG": ("audit_log_path", str),
            "DEATH1C_LOG_LEVEL": ("log_level", str),
            "DEATH1C_WEB_HOST": ("web_host", str),
            "DEATH1C_WEB_PORT": ("web_port", int),
        }
        for env_key, (field_name, caster) in env_map.items():
            raw = os.environ.get(env_key)
            if raw is not None and raw != "":
                data[field_name] = caster(raw)

        return cls.from_dict(data)

    def validate(self) -> None:
        if self.group_by not in ("infobase_user", "infobase_user_app", "infobase_user_host"):
            raise ValueError(
                f"Unsupported group_by={self.group_by!r}; expected "
                "'infobase_user', 'infobase_user_app', or 'infobase_user_host'"
            )
        if self.max_sessions_per_user < 1:
            raise ValueError("max_sessions_per_user must be >= 1")
        if self.poll_interval_sec < 1:
            raise ValueError("poll_interval_sec must be >= 1")
        if self.rac_timeout_sec < 1:
            raise ValueError("rac_timeout_sec must be >= 1")
        if self.min_newest_age_sec < 0:
            raise ValueError("min_newest_age_sec must be >= 0")
        if self.zombie_after_sec < 1:
            raise ValueError("zombie_after_sec must be >= 1")
        for user, limit in self.user_limits.items():
            if int(limit) < 1:
                raise ValueError(f"user_limits[{user!r}] must be >= 1")

    def public_summary(self) -> dict[str, Any]:
        return {
            "rac_path": self.rac_path,
            "ras_address": self.ras_address,
            "cluster_id": self.cluster_id or "(auto-discover)",
            "cluster_user": self.cluster_user or "(none)",
            "poll_interval_sec": self.poll_interval_sec,
            "dry_run": self.dry_run,
            "demo": self.demo,
            "target_app_ids": self.target_app_ids,
            "ignore_users": self.ignore_users,
            "include_infobases": self.include_infobases,
            "exclude_infobases": self.exclude_infobases,
            "group_by": self.group_by,
            "max_sessions_per_user": self.max_sessions_per_user,
            "user_limits": self.user_limits,
            "min_newest_age_sec": self.min_newest_age_sec,
            "only_hibernated": self.only_hibernated,
            "protect_active_dbms": self.protect_active_dbms,
            "zombie_after_sec": self.zombie_after_sec,
            "audit_log_path": self.audit_log_path,
        }
