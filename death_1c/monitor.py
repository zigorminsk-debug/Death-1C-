from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig
from .detector import DuplicateDetector
from .models import (
    ClusterInfo,
    CycleReport,
    DuplicateGroup,
    InfobaseInfo,
    SessionInfo,
    TerminationAction,
)
from .rac_client import BaseRacClient, RacError

logger = logging.getLogger(__name__)


class SessionMonitor:
    """Runs duplicate detection cycles, executes terminations, and records audit logs."""

    def __init__(
        self,
        config: AppConfig,
        client: BaseRacClient,
        detector: Optional[DuplicateDetector] = None,
    ) -> None:
        self.config = config
        self.client = client
        self.detector = detector or DuplicateDetector(config)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._last_report: Optional[CycleReport] = None
        self._last_sessions_by_cluster: dict[str, list[SessionInfo]] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=200)
        self._stats: dict[str, int] = {
            "cycles": 0,
            "terminated": 0,
            "dry_run_hits": 0,
            "skipped": 0,
            "errors": 0,
        }

    def _append_audit_log(self, action: TerminationAction) -> None:
        if not self.config.audit_log_path:
            return
        try:
            path = Path(self.config.audit_log_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(action.to_dict(), ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning("Failed to write audit log %s: %s", self.config.audit_log_path, exc)

    def run_once(self, now: Optional[datetime] = None) -> CycleReport:
        with self._lock:
            started_at = now or datetime.now().replace(microsecond=0)
            errors: list[str] = []
            clusters: list[ClusterInfo] = []
            infobases: dict[str, list[InfobaseInfo]] = {}
            all_sessions_by_cluster: dict[str, list[SessionInfo]] = {}
            all_active_uuids: set[str] = set()

            total_sessions = 0
            eligible_sessions = 0
            duplicate_groups: list[DuplicateGroup] = []
            actions: list[TerminationAction] = []
            zombies: list[SessionInfo] = []

            try:
                discovered_clusters = self.client.list_clusters()
                if self.config.cluster_id:
                    clusters = [
                        c for c in discovered_clusters if c.cluster == self.config.cluster_id
                    ]
                    if not clusters:
                        clusters = [ClusterInfo(cluster=self.config.cluster_id)]
                else:
                    clusters = discovered_clusters
            except RacError as exc:
                msg = f"Ошибка получения списка кластеров: {exc}"
                logger.error(msg)
                errors.append(msg)

            for cluster in clusters:
                try:
                    ibs = self.client.list_infobases(cluster.cluster)
                    sessions = self.client.list_sessions(cluster.cluster)
                except RacError as exc:
                    msg = f"Ошибка опроса кластера {cluster.cluster}: {exc}"
                    logger.error(msg)
                    errors.append(msg)
                    continue

                infobases[cluster.cluster] = ibs
                all_sessions_by_cluster[cluster.cluster] = sessions
                total_sessions += len(sessions)
                all_active_uuids.update(s.session for s in sessions)

                elig_cnt, groups, planned, cluster_zombies = self.detector.analyze_cluster(
                    cluster=cluster,
                    infobases=ibs,
                    sessions=sessions,
                    now=started_at,
                )
                eligible_sessions += elig_cnt
                duplicate_groups.extend(groups)
                zombies.extend(cluster_zombies)

                for action in planned:
                    if action.action == "terminate":
                        self.detector.mark_terminate_attempted(action.session.session, started_at)
                        try:
                            self.client.terminate_session(
                                cluster_id=action.cluster_id,
                                session_id=action.session.session,
                                error_message=self.config.error_message,
                            )
                            action.executed = True
                            self._stats["terminated"] += 1
                            logger.warning(
                                "TERMINATED earlier duplicate session %s (id=%s, user=%s, ib=%s, started=%s)",
                                action.session.session,
                                action.session.session_id,
                                action.session.user_name,
                                action.infobase_name,
                                action.session.started_at.isoformat(),
                            )
                        except RacError as exc:
                            action.action = "error"
                            action.error = str(exc)
                            self._stats["errors"] += 1
                            errors.append(
                                f"Не удалось завершить сеанс {action.session.session}: {exc}"
                            )
                            logger.error(
                                "Failed to terminate session %s: %s",
                                action.session.session,
                                exc,
                            )
                    elif action.action == "dry_run":
                        self._stats["dry_run_hits"] += 1
                        logger.info(
                            "[DRY-RUN] Would terminate earlier session %s (id=%s, user=%s, ib=%s, started=%s)",
                            action.session.session,
                            action.session.session_id,
                            action.session.user_name,
                            action.infobase_name,
                            action.session.started_at.isoformat(),
                        )
                    elif action.action == "skipped":
                        self._stats["skipped"] += 1
                        logger.info(
                            "Skipped session %s (%s): %s",
                            action.session.session,
                            action.session.user_name,
                            action.reason,
                        )

                    actions.append(action)
                    self._history.appendleft(action.to_dict())
                    self._append_audit_log(action)

                for z in cluster_zombies:
                    logger.error(
                        "ZOMBIE SESSION DETECTED: session=%s (id=%s, user=%s, process=%s, blocked_by_dbms=%s, db_proc=%s)",
                        z.session,
                        z.session_id,
                        z.user_name,
                        z.process,
                        z.blocked_by_dbms,
                        z.db_proc_info,
                    )

            self.detector.prune_disappeared_sessions(all_active_uuids)
            self._stats["cycles"] += 1
            if errors:
                self._stats["errors"] += len(errors)

            finished_at = datetime.now().replace(microsecond=0)
            report = CycleReport(
                started_at=started_at,
                finished_at=finished_at,
                dry_run=self.config.dry_run,
                clusters=clusters,
                infobases=infobases,
                sessions_total=total_sessions,
                sessions_eligible=eligible_sessions,
                duplicate_groups=duplicate_groups,
                actions=actions,
                zombie_sessions=zombies,
                errors=errors,
            )
            self._last_report = report
            self._last_sessions_by_cluster = all_sessions_by_cluster
            return report

    def run_forever(self) -> None:
        logger.info(
            "Starting Death-1C monitor (ras=%s, interval=%ss, dry_run=%s, demo=%s)",
            self.config.ras_address,
            self.config.poll_interval_sec,
            self.config.dry_run,
            self.config.demo,
        )
        while not self._stop_event.is_set():
            self.run_once()
            self._stop_event.wait(self.config.poll_interval_sec)

    def stop(self) -> None:
        self._stop_event.set()

    def set_dry_run(self, enabled: bool) -> None:
        with self._lock:
            self.config.dry_run = enabled

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            report = self._last_report
            ib_name_map: dict[str, str] = {}
            if report:
                for ib_list in report.infobases.values():
                    for ib in ib_list:
                        ib_name_map[ib.infobase] = ib.name or ib.infobase

            sessions_flat: list[dict[str, Any]] = []
            target_apps = {a.strip().lower() for a in self.config.target_app_ids if a.strip()}
            ignored_users = {u.strip().lower() for u in self.config.ignore_users}
            zombie_ids = {z.session for z in report.zombie_sessions} if report else set()

            for cid, sess_list in self._last_sessions_by_cluster.items():
                for s in sess_list:
                    d = s.to_dict(ib_name_map.get(s.infobase, ""))
                    d["cluster_id"] = cid
                    is_target_app = not target_apps or s.app_id.strip().lower() in target_apps
                    is_ignored_user = not s.user_name.strip() or s.user_name.strip().lower() in ignored_users
                    d["monitored"] = bool(is_target_app and not is_ignored_user)
                    d["is_zombie"] = s.session in zombie_ids
                    sessions_flat.append(d)

            sessions_flat.sort(key=lambda item: item["started_at"], reverse=True)

            return {
                "config": self.config.public_summary(),
                "stats": dict(self._stats),
                "last_report": report.to_dict() if report else None,
                "sessions": sessions_flat,
                "history": list(self._history),
                "server_time": datetime.now().replace(microsecond=0).isoformat(),
            }
