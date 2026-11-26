from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional


@dataclass(slots=True)
class ClusterInfo:
    cluster: str
    name: str = ""
    host: str = ""
    port: int = 1541

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster": self.cluster,
            "name": self.name,
            "host": self.host,
            "port": self.port,
        }


@dataclass(slots=True)
class InfobaseInfo:
    infobase: str
    name: str = ""
    descr: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "infobase": self.infobase,
            "name": self.name,
            "descr": self.descr,
        }


@dataclass(slots=True)
class SessionInfo:
    session: str
    session_id: int
    infobase: str
    user_name: str
    app_id: str
    started_at: datetime
    last_active_at: Optional[datetime] = None
    connection: str = ""
    process: str = ""
    host: str = ""
    client_ip: str = ""
    locale: str = ""
    hibernate: bool = False
    blocked_by_dbms: int = 0
    blocked_by_ls: int = 0
    duration_current: int = 0
    duration_current_dbms: int = 0
    memory_current: int = 0
    db_proc_info: str = ""
    raw: dict[str, str] = field(default_factory=dict, repr=False)

    def to_dict(self, infobase_name: str = "") -> dict[str, Any]:
        return {
            "session": self.session,
            "session_id": self.session_id,
            "infobase": self.infobase,
            "infobase_name": infobase_name or self.infobase,
            "connection": self.connection,
            "process": self.process,
            "user_name": self.user_name,
            "host": self.host,
            "client_ip": self.client_ip,
            "app_id": self.app_id,
            "locale": self.locale,
            "started_at": self.started_at.isoformat(),
            "last_active_at": self.last_active_at.isoformat() if self.last_active_at else None,
            "hibernate": self.hibernate,
            "blocked_by_dbms": self.blocked_by_dbms,
            "blocked_by_ls": self.blocked_by_ls,
            "duration_current": self.duration_current,
            "duration_current_dbms": self.duration_current_dbms,
            "memory_current": self.memory_current,
            "db_proc_info": self.db_proc_info,
        }


@dataclass(slots=True)
class TerminationAction:
    cluster_id: str
    cluster_name: str
    infobase_id: str
    infobase_name: str
    group_key: str
    session: SessionInfo
    kept_sessions: list[SessionInfo]
    action: str  # "terminate" | "dry_run" | "skipped" | "zombie_warning" | "error"
    reason: str
    executed: bool = False
    error: str = ""
    timestamp: Optional[datetime] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "cluster_id": self.cluster_id,
            "cluster_name": self.cluster_name,
            "infobase_id": self.infobase_id,
            "infobase_name": self.infobase_name,
            "group_key": self.group_key,
            "action": self.action,
            "executed": self.executed,
            "reason": self.reason,
            "error": self.error,
            "terminated_session": self.session.to_dict(self.infobase_name),
            "kept_sessions": [s.to_dict(self.infobase_name) for s in self.kept_sessions],
        }


@dataclass(slots=True)
class DuplicateGroup:
    cluster_id: str
    infobase_id: str
    infobase_name: str
    group_key: str
    user_name: str
    limit: int
    sessions: list[SessionInfo]  # sorted oldest -> newest
    keep: list[SessionInfo]
    candidates_to_terminate: list[SessionInfo]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "infobase_id": self.infobase_id,
            "infobase_name": self.infobase_name,
            "group_key": self.group_key,
            "user_name": self.user_name,
            "limit": self.limit,
            "total_count": len(self.sessions),
            "keep": [s.to_dict(self.infobase_name) for s in self.keep],
            "candidates_to_terminate": [
                s.to_dict(self.infobase_name) for s in self.candidates_to_terminate
            ],
        }


@dataclass(slots=True)
class CycleReport:
    started_at: datetime
    finished_at: datetime
    dry_run: bool
    clusters: list[ClusterInfo]
    infobases: dict[str, list[InfobaseInfo]]
    sessions_total: int
    sessions_eligible: int
    duplicate_groups: list[DuplicateGroup]
    actions: list[TerminationAction]
    zombie_sessions: list[SessionInfo]
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        ib_name_map: dict[str, str] = {}
        for ib_list in self.infobases.values():
            for ib in ib_list:
                ib_name_map[ib.infobase] = ib.name or ib.infobase

        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "duration_ms": int((self.finished_at - self.started_at).total_seconds() * 1000),
            "dry_run": self.dry_run,
            "clusters": [c.to_dict() for c in self.clusters],
            "infobases": {
                cid: [ib.to_dict() for ib in ibs] for cid, ibs in self.infobases.items()
            },
            "sessions_total": self.sessions_total,
            "sessions_eligible": self.sessions_eligible,
            "duplicate_groups": [g.to_dict() for g in self.duplicate_groups],
            "actions": [a.to_dict() for a in self.actions],
            "zombie_sessions": [
                s.to_dict(ib_name_map.get(s.infobase, "")) for s in self.zombie_sessions
            ],
            "errors": self.errors,
        }
