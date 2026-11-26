from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
from pathlib import Path
from typing import Optional

from .config import AppConfig
from .monitor import SessionMonitor
from .rac_client import BaseRacClient, MockRacClient, RacClient
from .web import WebDashboardServer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="death-1c",
        description=(
            "Отслеживание продублированных сеансов 1С:Предприятие через RAS/RAC "
            "и автоматическое завершение более ранних сеансов."
        ),
    )
    parser.add_argument("--config", "-c", help="Путь к JSON-файлу конфигурации")
    parser.add_argument("--rac-path", help="Путь к бинарнику rac / rac.exe")
    parser.add_argument("--ras", dest="ras_address", help="Адрес RAS, например localhost:1545")
    parser.add_argument("--cluster", dest="cluster_id", help="UUID кластера (иначе автопоиск)")
    parser.add_argument("--cluster-user", help="Администратор кластера 1С")
    parser.add_argument("--cluster-pwd", help="Пароль администратора кластера 1С")
    parser.add_argument("--interval", type=int, dest="poll_interval_sec", help="Интервал опроса (сек)")
    parser.add_argument(
        "--group-by",
        choices=["infobase_user", "infobase_user_app", "infobase_user_host"],
        help="Ключ группировки дубликатов",
    )
    parser.add_argument("--max-sessions", type=int, dest="max_sessions_per_user", help="Макс. сеансов на пользователя")
    parser.add_argument("--only-hibernated", action="store_true", help="Завершать ранние дубликаты только если они в спящем режиме (hibernate=yes)")
    parser.add_argument("--protect-active-dbms", action="store_true", help="Не завершать ранний сеанс, пока в нем выполняется активный запрос СУБД")
    parser.add_argument("--dry-run", action="store_true", help="Только логировать без вызова rac session terminate")
    parser.add_argument("--once", action="store_true", help="Выполнить один цикл проверки и завершиться")
    parser.add_argument("--json", action="store_true", dest="json_output", help="В режиме --once вывести полный JSON-отчет")
    parser.add_argument("--demo", action="store_true", help="Запуск на встроенном симуляторе кластера 1С")
    parser.add_argument("--web", action="store_true", dest="web_enabled", help="Включить встроенный веб-интерфейс")
    parser.add_argument("--web-host", help="Хост веб-интерфейса (по умолчанию 0.0.0.0)")
    parser.add_argument("--web-port", type=int, help="Порт веб-интерфейса (по умолчанию 8080)")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="Уровень логирования")
    return parser


def apply_cli_overrides(cfg: AppConfig, args: argparse.Namespace) -> AppConfig:
    for attr in (
        "rac_path",
        "ras_address",
        "cluster_id",
        "cluster_user",
        "cluster_pwd",
        "poll_interval_sec",
        "group_by",
        "max_sessions_per_user",
        "web_host",
        "web_port",
        "log_level",
    ):
        val = getattr(args, attr, None)
        if val is not None:
            setattr(cfg, attr, val)

    for flag in ("dry_run", "demo", "web_enabled", "only_hibernated", "protect_active_dbms"):
        if getattr(args, flag, False):
            setattr(cfg, flag, True)

    cfg.validate()
    return cfg


def configure_logging(level_name: str) -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    logging.basicConfig(
        level=getattr(logging, level_name.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def create_client(cfg: AppConfig) -> BaseRacClient:
    if cfg.demo:
        return MockRacClient()
    return RacClient(
        rac_path=cfg.rac_path,
        ras_address=cfg.ras_address,
        cluster_user=cfg.cluster_user,
        cluster_pwd=cfg.cluster_pwd,
        timeout_sec=cfg.rac_timeout_sec,
    )


def discover_default_config_path() -> Optional[str]:
    candidates = [Path.cwd() / "config.json"]
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "config.json")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config_path = args.config or discover_default_config_path()
    try:
        cfg = AppConfig.load(config_path)
        cfg = apply_cli_overrides(cfg, args)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    configure_logging(cfg.log_level)
    client = create_client(cfg)
    monitor = SessionMonitor(config=cfg, client=client)

    if args.once:
        report = monitor.run_once()
        if args.json_output:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(
                f"Clusters: {len(report.clusters)} | "
                f"Sessions total: {report.sessions_total} | "
                f"Monitored: {report.sessions_eligible} | "
                f"Duplicate groups: {len(report.duplicate_groups)} | "
                f"Actions: {len(report.actions)} | "
                f"Zombies: {len(report.zombie_sessions)}"
            )
            for act in report.actions:
                print(
                    f"  - [{act.action.upper()}] user={act.session.user_name!r} "
                    f"ib={act.infobase_name!r} session-id={act.session.session_id} "
                    f"started={act.session.started_at.isoformat()} -> {act.reason}"
                )
        return 1 if report.errors else 0

    web_server: Optional[WebDashboardServer] = None
    if cfg.web_enabled:
        web_server = WebDashboardServer(monitor, host=cfg.web_host, port=cfg.web_port)
        web_server.start()

    def _handle_signal(signum: int, _frame: object) -> None:
        logging.getLogger(__name__).info("Received signal %s, stopping…", signum)
        monitor.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        monitor.run_forever()
    finally:
        if web_server is not None:
            web_server.stop()

    return 0
