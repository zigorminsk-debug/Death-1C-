from __future__ import annotations

import logging
import subprocess
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import Optional

from .models import ClusterInfo, InfobaseInfo, SessionInfo

logger = logging.getLogger(__name__)


class RacError(RuntimeError):
    """Raised when `rac` invocation fails or returns an error."""


def _strip_quotes(value: str) -> str:
    val = value.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return val[1:-1].replace('\\"', '"')
    return val


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("yes", "true", "1", "on", "да")


def _parse_int(value: str, default: int = 0) -> int:
    val = value.strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _parse_datetime(value: str) -> Optional[datetime]:
    val = _strip_quotes(value)
    if not val:
        return None
    # Handle standard ISO-8601 output from rac: e.g. 2026-11-26T09:15:00 or with Z / offset / ms
    normalized = val.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S"):
        try:
            return datetime.strptime(val, fmt)
        except ValueError:
            continue
    return None


class RacParser:
    """Parses block-formatted `key : value` output produced by 1C `rac`."""

    @staticmethod
    def parse_blocks(text: str) -> list[dict[str, str]]:
        blocks: list[dict[str, str]] = []
        current: dict[str, str] = {}

        for raw_line in text.replace("\r\n", "\n").split("\n"):
            line = raw_line.strip()
            if not line:
                if current:
                    blocks.append(current)
                    current = {}
                continue
            if ":" not in line:
                continue
            key, _, val = line.partition(":")
            current[key.strip().lower()] = _strip_quotes(val)

        if current:
            blocks.append(current)
        return blocks

    @classmethod
    def parse_clusters(cls, text: str) -> list[ClusterInfo]:
        clusters: list[ClusterInfo] = []
        for item in cls.parse_blocks(text):
            cid = item.get("cluster", "")
            if not cid:
                continue
            clusters.append(
                ClusterInfo(
                    cluster=cid,
                    name=item.get("name", ""),
                    host=item.get("host", ""),
                    port=_parse_int(item.get("port", ""), 1541),
                )
            )
        return clusters

    @classmethod
    def parse_infobases(cls, text: str) -> list[InfobaseInfo]:
        infobases: list[InfobaseInfo] = []
        for item in cls.parse_blocks(text):
            ibid = item.get("infobase", "")
            if not ibid:
                continue
            infobases.append(
                InfobaseInfo(
                    infobase=ibid,
                    name=item.get("name", ""),
                    descr=item.get("descr", ""),
                )
            )
        return infobases

    @classmethod
    def parse_sessions(cls, text: str) -> list[SessionInfo]:
        sessions: list[SessionInfo] = []
        for item in cls.parse_blocks(text):
            sid = item.get("session", "")
            if not sid:
                continue
            started = _parse_datetime(item.get("started-at", "")) or datetime.min
            last_active = _parse_datetime(item.get("last-active-at", ""))
            sessions.append(
                SessionInfo(
                    session=sid,
                    session_id=_parse_int(item.get("session-id", ""), 0),
                    infobase=item.get("infobase", ""),
                    connection=item.get("connection", ""),
                    process=item.get("process", ""),
                    user_name=item.get("user-name", ""),
                    host=item.get("host", ""),
                    client_ip=item.get("client-ip", ""),
                    app_id=item.get("app-id", ""),
                    locale=item.get("locale", ""),
                    started_at=started,
                    last_active_at=last_active,
                    hibernate=_parse_bool(item.get("hibernate", "")),
                    blocked_by_dbms=_parse_int(item.get("blocked-by-dbms", ""), 0),
                    blocked_by_ls=_parse_int(item.get("blocked-by-ls", ""), 0),
                    duration_current=_parse_int(item.get("duration-current", ""), 0),
                    duration_current_dbms=_parse_int(item.get("duration-current-dbms", ""), 0),
                    memory_current=_parse_int(item.get("memory-current", ""), 0),
                    db_proc_info=item.get("db-proc-info", ""),
                    raw=item,
                )
            )
        return sessions


class BaseRacClient(ABC):
    @abstractmethod
    def list_clusters(self) -> list[ClusterInfo]:
        raise NotImplementedError

    @abstractmethod
    def list_infobases(self, cluster_id: str) -> list[InfobaseInfo]:
        raise NotImplementedError

    @abstractmethod
    def list_sessions(
        self, cluster_id: str, infobase_id: Optional[str] = None
    ) -> list[SessionInfo]:
        raise NotImplementedError

    @abstractmethod
    def terminate_session(
        self, cluster_id: str, session_id: str, error_message: str = ""
    ) -> None:
        raise NotImplementedError


class RacClient(BaseRacClient):
    """Real 1C `rac` CLI wrapper communicating with `ras`."""

    def __init__(
        self,
        rac_path: str = "rac",
        ras_address: str = "localhost:1545",
        cluster_user: str = "",
        cluster_pwd: str = "",
        timeout_sec: int = 30,
    ) -> None:
        self.rac_path = rac_path
        self.ras_address = ras_address
        self.cluster_user = cluster_user
        self.cluster_pwd = cluster_pwd
        self.timeout_sec = timeout_sec

    @staticmethod
    def _cyrillic_score(text: str) -> int:
        score = 0
        for ch in text:
            code = ord(ch)
            # Standard Russian Cyrillic: А-Я, а-я, Ё, ё
            if 0x0410 <= code <= 0x044F or code in (0x0401, 0x0451):
                score += 3
            elif ch in " .,:-_()[]{}/\\'\"\n\r\t0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ":
                score += 1
            # Penalize box-drawing (cp1251 read as cp866) and non-Russian cp1251 glyphs/soft-hyphens (cp866 read as cp1251)
            elif 0x2500 <= code <= 0x259F or code in (0x00A0, 0x00AD, 0x00AE, 0x00A9, 0x00AC, 0x00A4, 0x00A7) or 0x0402 <= code <= 0x040F or 0x0452 <= code <= 0x045F or 0x0490 <= code <= 0x0491:
                score -= 5
        return score

    @classmethod
    def _decode_output(cls, data: bytes) -> str:
        if not data:
            return ""
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            pass

        candidates: list[tuple[int, str]] = []
        for encoding in ("cp866", "cp1251"):
            try:
                decoded = data.decode(encoding)
                candidates.append((cls._cyrillic_score(decoded), decoded))
            except UnicodeDecodeError:
                continue

        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return candidates[0][1]
        return data.decode("utf-8", errors="replace")

    def _run(self, args: list[str]) -> str:
        cmd = [self.rac_path, *args]
        if self.ras_address:
            cmd.append(self.ras_address)

        logger.debug("Executing rac: %s", self._mask_cmd(cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=self.timeout_sec,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RacError(
                f"1C `rac` binary not found at {self.rac_path!r}. "
                "Specify `rac_path` in config or run with `--demo`."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise RacError(f"`rac` command timed out after {self.timeout_sec}s") from exc

        stdout = self._decode_output(proc.stdout)
        stderr = self._decode_output(proc.stderr)
        if proc.returncode != 0:
            code = proc.returncode
            # Normalize unsigned 32-bit exit codes on Windows (e.g. 4294967295 -> -1)
            signed_code = code - 0x100000000 if code > 0x7FFFFFFF else code
            msg = stderr.strip() or stdout.strip() or f"exit code {signed_code}"
            hint = ""
            lower_msg = msg.lower()
            if (
                signed_code == -1
                or "отверг запрос на подключение" in lower_msg
                or "connection refused" in lower_msg
                or "ошибка соединения" in lower_msg
            ):
                hint = (
                    f" | Подсказка: служба RAS ({self.ras_address}) недоступна. "
                    "Убедитесь, что на сервере 1С запущена служба `ras` на порту 1545, "
                    "и укажите адрес сервера в `config.json` (`ras_address`) или через `--ras <IP>:1545` "
                    "(для теста без 1С запустите с `--demo`)."
                )
            raise RacError(f"`rac` failed ({signed_code}): {msg}{hint}")
        return stdout

    @staticmethod
    def _mask_cmd(cmd: list[str]) -> str:
        masked: list[str] = []
        for part in cmd:
            if part.startswith("--cluster-pwd="):
                masked.append("--cluster-pwd=***")
            else:
                masked.append(part)
        return " ".join(masked)

    def _auth_args(self) -> list[str]:
        args: list[str] = []
        if self.cluster_user:
            args.append(f"--cluster-user={self.cluster_user}")
            if self.cluster_pwd:
                args.append(f"--cluster-pwd={self.cluster_pwd}")
        return args

    def list_clusters(self) -> list[ClusterInfo]:
        out = self._run(["cluster", "list"])
        return RacParser.parse_clusters(out)

    def list_infobases(self, cluster_id: str) -> list[InfobaseInfo]:
        out = self._run(
            ["infobase", "summary", "list", f"--cluster={cluster_id}", *self._auth_args()]
        )
        return RacParser.parse_infobases(out)

    def list_sessions(
        self, cluster_id: str, infobase_id: Optional[str] = None
    ) -> list[SessionInfo]:
        args = ["session", "list", f"--cluster={cluster_id}", *self._auth_args()]
        if infobase_id:
            args.append(f"--infobase={infobase_id}")
        out = self._run(args)
        return RacParser.parse_sessions(out)

    def terminate_session(
        self, cluster_id: str, session_id: str, error_message: str = ""
    ) -> None:
        args = [
            "session",
            "terminate",
            f"--cluster={cluster_id}",
            f"--session={session_id}",
            *self._auth_args(),
        ]
        if error_message:
            args.append(f"--error-message={error_message}")
        self._run(args)


class MockRacClient(BaseRacClient):
    """In-memory 1C cluster simulator for `--demo` mode and automated tests."""

    def __init__(
        self,
        now: Optional[datetime] = None,
        seed_default: bool = True,
        zombie_session_ids: Optional[set[str]] = None,
    ) -> None:
        self.clusters: list[ClusterInfo] = []
        self.infobases: dict[str, list[InfobaseInfo]] = {}
        self.sessions: dict[str, list[SessionInfo]] = {}
        self.terminated_history: list[tuple[str, str, str]] = []
        self.zombie_session_ids: set[str] = set(zombie_session_ids or set())
        self._next_numeric_id = 100

        if seed_default:
            self._seed(now or datetime.now().replace(microsecond=0))

    def _seed(self, base_now: datetime) -> None:
        cluster_id = "2dbd2cce-fddc-11e8-a982-2c4d544cf050"
        ib_erp = "e9a18f23-3b12-4c8d-90ab-123456789001"
        ib_buh = "e9a18f23-3b12-4c8d-90ab-123456789002"

        self.clusters = [
            ClusterInfo(cluster=cluster_id, name="Локальный кластер 1С", host="srv-1c-01", port=1541)
        ]
        self.infobases = {
            cluster_id: [
                InfobaseInfo(infobase=ib_erp, name="ERP_Prod", descr="1C:ERP Управление предприятием"),
                InfobaseInfo(infobase=ib_buh, name="Buh_Corp", descr="Бухгалтерия предприятия КОРП"),
            ]
        }
        self.sessions = {
            cluster_id: [
                # Дубликат #1: Иванов (3 сеанса в ERP_Prod — 2 старых, 1 свежий)
                SessionInfo(
                    session="11111111-0001-4000-8000-000000000001",
                    session_id=11,
                    infobase=ib_erp,
                    connection="c1111111-0001-4000-8000-000000000001",
                    process="p0000001-0000-4000-8000-000000000001",
                    user_name="Иванов И.И.",
                    host="RDP-SRV-01",
                    client_ip="10.10.1.24",
                    app_id="1CV8C",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=5),
                    last_active_at=base_now - timedelta(hours=4, minutes=10),
                    hibernate=True,
                    memory_current=142_000_000,
                ),
                SessionInfo(
                    session="11111111-0001-4000-8000-000000000002",
                    session_id=18,
                    infobase=ib_erp,
                    connection="c1111111-0001-4000-8000-000000000002",
                    process="p0000001-0000-4000-8000-000000000001",
                    user_name="Иванов И.И.",
                    host="WS-IVANOV",
                    client_ip="10.10.2.15",
                    app_id="1CV8C",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=2),
                    last_active_at=base_now - timedelta(minutes=35),
                    hibernate=False,
                    memory_current=215_000_000,
                ),
                SessionInfo(
                    session="11111111-0001-4000-8000-000000000003",
                    session_id=29,
                    infobase=ib_erp,
                    connection="c1111111-0001-4000-8000-000000000003",
                    process="p0000001-0000-4000-8000-000000000002",
                    user_name="Иванов И.И.",
                    host="WS-IVANOV",
                    client_ip="10.10.2.15",
                    app_id="1CV8C",
                    locale="ru_RU",
                    started_at=base_now - timedelta(minutes=4),
                    last_active_at=base_now - timedelta(seconds=12),
                    hibernate=False,
                    memory_current=98_000_000,
                ),
                # Дубликат #2: Петрова (2 сеанса в Buh_Corp: старый 1CV8 + новый WebClient)
                SessionInfo(
                    session="22222222-0002-4000-8000-000000000001",
                    session_id=14,
                    infobase=ib_buh,
                    connection="c2222222-0002-4000-8000-000000000001",
                    process="p0000001-0000-4000-8000-000000000002",
                    user_name="Петрова А.С.",
                    host="BUH-PC-03",
                    client_ip="10.10.3.11",
                    app_id="1CV8",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=3),
                    last_active_at=base_now - timedelta(hours=1),
                    hibernate=True,
                    memory_current=184_000_000,
                ),
                SessionInfo(
                    session="22222222-0002-4000-8000-000000000002",
                    session_id=31,
                    infobase=ib_buh,
                    connection="c2222222-0002-4000-8000-000000000002",
                    process="p0000001-0000-4000-8000-000000000002",
                    user_name="Петрова А.С.",
                    host="web-gateway",
                    client_ip="10.10.3.11",
                    app_id="WebClient",
                    locale="ru_RU",
                    started_at=base_now - timedelta(minutes=8),
                    last_active_at=base_now - timedelta(seconds=5),
                    hibernate=False,
                    memory_current=64_000_000,
                ),
                # Одиночный сеанс: Сидоров (не дубликат)
                SessionInfo(
                    session="33333333-0003-4000-8000-000000000001",
                    session_id=22,
                    infobase=ib_erp,
                    connection="c3333333-0003-4000-8000-000000000001",
                    process="p0000001-0000-4000-8000-000000000001",
                    user_name="Сидоров К.В.",
                    host="WS-SIDOROV",
                    client_ip="10.10.4.8",
                    app_id="1CV8C",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=1),
                    last_active_at=base_now - timedelta(seconds=20),
                    hibernate=False,
                    memory_current=112_000_000,
                ),
                # Системные / неинтерактивные сеансы (НЕ должны завершаться как дубликаты!)
                SessionInfo(
                    session="44444444-0004-4000-8000-000000000001",
                    session_id=25,
                    infobase=ib_erp,
                    connection="c4444444-0004-4000-8000-000000000001",
                    process="p0000001-0000-4000-8000-000000000001",
                    user_name="Иванов И.И.",
                    host="srv-1c-01",
                    app_id="BackgroundJob",
                    locale="ru_RU",
                    started_at=base_now - timedelta(minutes=15),
                    last_active_at=base_now - timedelta(seconds=2),
                    hibernate=False,
                    memory_current=75_000_000,
                ),
                SessionInfo(
                    session="44444444-0004-4000-8000-000000000002",
                    session_id=26,
                    infobase=ib_erp,
                    connection="c4444444-0004-4000-8000-000000000002",
                    process="p0000001-0000-4000-8000-000000000001",
                    user_name="Иванов И.И.",
                    host="srv-1c-01",
                    app_id="Designer",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=4),
                    last_active_at=base_now - timedelta(minutes=10),
                    hibernate=False,
                    memory_current=195_000_000,
                ),
                SessionInfo(
                    session="55555555-0005-4000-8000-000000000001",
                    session_id=27,
                    infobase=ib_erp,
                    connection="c5555555-0005-4000-8000-000000000001",
                    process="p0000001-0000-4000-8000-000000000002",
                    user_name="ExchangeService",
                    host="integration-01",
                    app_id="COMConnection",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=6),
                    last_active_at=base_now - timedelta(seconds=1),
                    hibernate=False,
                    memory_current=88_000_000,
                ),
                SessionInfo(
                    session="55555555-0005-4000-8000-000000000002",
                    session_id=28,
                    infobase=ib_erp,
                    connection="c5555555-0005-4000-8000-000000000002",
                    process="p0000001-0000-4000-8000-000000000002",
                    user_name="ExchangeService",
                    host="integration-01",
                    app_id="COMConnection",
                    locale="ru_RU",
                    started_at=base_now - timedelta(hours=1),
                    last_active_at=base_now - timedelta(seconds=3),
                    hibernate=False,
                    memory_current=90_000_000,
                ),
            ]
        }

    def list_clusters(self) -> list[ClusterInfo]:
        return list(self.clusters)

    def list_infobases(self, cluster_id: str) -> list[InfobaseInfo]:
        return list(self.infobases.get(cluster_id, []))

    def list_sessions(
        self, cluster_id: str, infobase_id: Optional[str] = None
    ) -> list[SessionInfo]:
        items = self.sessions.get(cluster_id, [])
        if infobase_id:
            return [s for s in items if s.infobase == infobase_id]
        return list(items)

    def terminate_session(
        self, cluster_id: str, session_id: str, error_message: str = ""
    ) -> None:
        self.terminated_history.append((cluster_id, session_id, error_message))
        if session_id in self.zombie_session_ids:
            # Simulate a stuck/zombie session that refuses to disappear immediately
            return
        current = self.sessions.get(cluster_id, [])
        self.sessions[cluster_id] = [s for s in current if s.session != session_id]

    def spawn_duplicate_session(
        self,
        user_name: str = "Сидоров К.В.",
        infobase_index: int = 0,
        app_id: str = "1CV8C",
        host: str = "RDP-SRV-02",
        make_existing_zombie: bool = False,
    ) -> SessionInfo:
        """Demo helper: open a brand-new session for an existing user."""
        cluster = self.clusters[0]
        ibs = self.infobases[cluster.cluster]
        ib = ibs[infobase_index % len(ibs)]
        now = datetime.now().replace(microsecond=0)

        if make_existing_zombie:
            for s in self.sessions[cluster.cluster]:
                if s.infobase == ib.infobase and s.user_name == user_name and s.app_id in ("1CV8C", "1CV8", "WebClient"):
                    self.zombie_session_ids.add(s.session)
                    s.duration_current_dbms = 945
                    s.blocked_by_dbms = 12
                    s.db_proc_info = "SELECT ... FOR UPDATE (PostgreSQL PID 14258)"

        self._next_numeric_id += 1
        new_session = SessionInfo(
            session=str(uuid.uuid4()),
            session_id=self._next_numeric_id,
            infobase=ib.infobase,
            connection=str(uuid.uuid4()),
            process="p0000001-0000-4000-8000-000000000002",
            user_name=user_name,
            host=host,
            client_ip="10.10.4.99",
            app_id=app_id,
            locale="ru_RU",
            started_at=now,
            last_active_at=now,
            hibernate=False,
            memory_current=86_000_000,
        )
        self.sessions.setdefault(cluster.cluster, []).append(new_session)
        return new_session
