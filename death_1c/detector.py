from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional

from .config import AppConfig
from .models import (
    ClusterInfo,
    DuplicateGroup,
    InfobaseInfo,
    SessionInfo,
    TerminationAction,
)


class DuplicateDetector:
    """Detects duplicate 1C user sessions and marks earlier-created ones for termination."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._first_terminate_attempt: dict[str, datetime] = {}

    def _is_infobase_allowed(self, ib: Optional[InfobaseInfo], ib_id: str) -> bool:
        ib_name = ib.name if ib else ""
        candidates = {ib_id.lower()}
        if ib_name:
            candidates.add(ib_name.strip().lower())

        if self.config.include_infobases:
            allowed = {x.strip().lower() for x in self.config.include_infobases if x.strip()}
            if not (candidates & allowed):
                return False

        if self.config.exclude_infobases:
            denied = {x.strip().lower() for x in self.config.exclude_infobases if x.strip()}
            if candidates & denied:
                return False

        return True

    def _is_session_eligible(
        self, session: SessionInfo, ib_map: dict[str, InfobaseInfo]
    ) -> bool:
        if not self._is_infobase_allowed(ib_map.get(session.infobase), session.infobase):
            return False

        target_apps = {a.strip().lower() for a in self.config.target_app_ids if a.strip()}
        if target_apps and session.app_id.strip().lower() not in target_apps:
            return False

        ignored_users = {u.strip().lower() for u in self.config.ignore_users}
        user_norm = session.user_name.strip().lower()
        if user_norm in ignored_users:
            return False
        if not user_norm:
            return False

        return True

    def _group_key(self, cluster_id: str, session: SessionInfo) -> str:
        user_norm = session.user_name.strip().lower()
        if self.config.group_by == "infobase_user_app":
            return f"{cluster_id}|{session.infobase}|{user_norm}|{session.app_id.strip().lower()}"
        if self.config.group_by == "infobase_user_host":
            return f"{cluster_id}|{session.infobase}|{user_norm}|{session.host.strip().lower()}"
        return f"{cluster_id}|{session.infobase}|{user_norm}"

    def _limit_for_user(self, user_name: str) -> int:
        stripped = user_name.strip()
        if stripped in self.config.user_limits:
            return int(self.config.user_limits[stripped])
        lowered = stripped.lower()
        for k, v in self.config.user_limits.items():
            if k.strip().lower() == lowered:
                return int(v)
        return self.config.max_sessions_per_user

    def analyze_cluster(
        self,
        cluster: ClusterInfo,
        infobases: list[InfobaseInfo],
        sessions: list[SessionInfo],
        now: Optional[datetime] = None,
    ) -> tuple[int, list[DuplicateGroup], list[TerminationAction], list[SessionInfo]]:
        now = now or datetime.now().replace(microsecond=0)
        ib_map = {ib.infobase: ib for ib in infobases}

        eligible = [s for s in sessions if self._is_session_eligible(s, ib_map)]
        grouped: dict[str, list[SessionInfo]] = defaultdict(list)
        for s in eligible:
            grouped[self._group_key(cluster.cluster, s)].append(s)

        duplicate_groups: list[DuplicateGroup] = []
        planned_actions: list[TerminationAction] = []
        zombie_sessions: list[SessionInfo] = []

        for key, group_sessions in grouped.items():
            if len(group_sessions) <= 1:
                continue

            # Sort chronologically: oldest created first, newest created last
            ordered = sorted(
                group_sessions,
                key=lambda s: (s.started_at, s.session_id, s.session),
            )
            limit = self._limit_for_user(ordered[-1].user_name)
            if len(ordered) <= limit:
                continue

            keep = ordered[-limit:]
            candidates = ordered[:-limit]
            ib_obj = ib_map.get(ordered[0].infobase)
            ib_name = ib_obj.name if ib_obj and ib_obj.name else ordered[0].infobase

            duplicate_groups.append(
                DuplicateGroup(
                    cluster_id=cluster.cluster,
                    infobase_id=ordered[0].infobase,
                    infobase_name=ib_name,
                    group_key=key,
                    user_name=ordered[-1].user_name,
                    limit=limit,
                    sessions=ordered,
                    keep=keep,
                    candidates_to_terminate=candidates,
                )
            )

            newest_kept = keep[-1]
            newest_age_sec = (now - newest_kept.started_at).total_seconds()

            for candidate in candidates:
                skip_reason = ""
                if (
                    self.config.min_newest_age_sec > 0
                    and newest_age_sec < self.config.min_newest_age_sec
                ):
                    skip_reason = (
                        f"Ожидание инициализации нового сеанса "
                        f"({int(newest_age_sec)}с < {self.config.min_newest_age_sec}с)"
                    )
                elif self.config.only_hibernated and not candidate.hibernate:
                    skip_reason = "Пропущено: включен режим only_hibernated, сеанс активен"
                elif self.config.protect_active_dbms and candidate.duration_current_dbms > 0:
                    skip_reason = (
                        f"Пропущено: активен запрос СУБД ({candidate.duration_current_dbms}с)"
                    )

                if skip_reason:
                    planned_actions.append(
                        TerminationAction(
                            cluster_id=cluster.cluster,
                            cluster_name=cluster.name or cluster.cluster,
                            infobase_id=candidate.infobase,
                            infobase_name=ib_name,
                            group_key=key,
                            session=candidate,
                            kept_sessions=keep,
                            action="skipped",
                            reason=skip_reason,
                            executed=False,
                            timestamp=now,
                        )
                    )
                    continue

                first_seen = self._first_terminate_attempt.get(candidate.session)
                if first_seen is not None:
                    stuck_for = (now - first_seen).total_seconds()
                    if stuck_for >= self.config.zombie_after_sec:
                        zombie_sessions.append(candidate)

                reason = (
                    f"Дубликат сеанса пользователя {candidate.user_name!r} в ИБ {ib_name!r}: "
                    f"более ранний сеанс (started={candidate.started_at.isoformat()}, "
                    f"session-id={candidate.session_id}) завершается; сохранен новый "
                    f"(started={newest_kept.started_at.isoformat()}, "
                    f"session-id={newest_kept.session_id})."
                )
                planned_actions.append(
                    TerminationAction(
                        cluster_id=cluster.cluster,
                        cluster_name=cluster.name or cluster.cluster,
                        infobase_id=candidate.infobase,
                        infobase_name=ib_name,
                        group_key=key,
                        session=candidate,
                        kept_sessions=keep,
                        action="dry_run" if self.config.dry_run else "terminate",
                        reason=reason,
                        executed=False,
                        timestamp=now,
                    )
                )

        return len(eligible), duplicate_groups, planned_actions, zombie_sessions

    def mark_terminate_attempted(self, session_uuid: str, at: datetime) -> None:
        self._first_terminate_attempt.setdefault(session_uuid, at)

    def prune_disappeared_sessions(self, all_active_session_uuids: set[str]) -> None:
        for sid in list(self._first_terminate_attempt):
            if sid not in all_active_session_uuids:
                del self._first_terminate_attempt[sid]
