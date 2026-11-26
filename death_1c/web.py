from __future__ import annotations

import json
import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

from .monitor import SessionMonitor
from .rac_client import MockRacClient

logger = logging.getLogger(__name__)

DASHBOARD_HTML = r"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Death-1C — Монитор дубликатов и зависших сеансов 1С</title>
  <style>
    :root {
      --bg: #0f172a;
      --panel: #1e293b;
      --panel-2: #162032;
      --border: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --green: #22c55e;
      --amber: #f59e0b;
      --red: #ef4444;
      --purple: #a855f7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 16px 24px;
      background: var(--panel-2);
      border-bottom: 1px solid var(--border);
    }
    .brand { display: flex; align-items: center; gap: 12px; }
    .brand h1 { margin: 0; font-size: 18px; font-weight: 700; }
    .brand small { color: var(--muted); display: block; font-size: 12px; }
    .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    button {
      border: 1px solid var(--border);
      background: var(--panel);
      color: var(--text);
      padding: 8px 13px;
      border-radius: 8px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: background .15s, border-color .15s;
    }
    button:hover { background: #263449; border-color: var(--accent); }
    button.primary { background: #0284c7; border-color: #0ea5e9; color: #fff; }
    button.primary:hover { background: #0369a1; }
    button.warn { background: #92400e; border-color: #f59e0b; color: #fff; }
    button.danger { background: #7f1d1d; border-color: #ef4444; color: #fff; }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: .02em;
    }
    .b-blue { background: rgba(56,189,248,.16); color: #7dd3fc; border: 1px solid rgba(56,189,248,.35); }
    .b-green { background: rgba(34,197,94,.16); color: #86efac; border: 1px solid rgba(34,197,94,.35); }
    .b-amber { background: rgba(245,158,11,.16); color: #fcd34d; border: 1px solid rgba(245,158,11,.35); }
    .b-red { background: rgba(239,68,68,.18); color: #fca5a5; border: 1px solid rgba(239,68,68,.4); }
    .b-gray { background: rgba(148,163,184,.14); color: #cbd5e1; border: 1px solid rgba(148,163,184,.25); }
    .b-purple { background: rgba(168,85,247,.16); color: #d8b4fe; border: 1px solid rgba(168,85,247,.35); }
    main { max-width: 1400px; margin: 0 auto; padding: 20px 24px 48px; }
    .kpis {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }
    .kpi {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
    }
    .kpi .label { font-size: 12px; color: var(--muted); }
    .kpi .value { font-size: 26px; font-weight: 700; margin-top: 4px; }
    section {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      margin-bottom: 20px;
      overflow: hidden;
    }
    section h2 {
      margin: 0;
      padding: 13px 16px;
      font-size: 14px;
      font-weight: 700;
      background: var(--panel-2);
      border-bottom: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .table-wrap { overflow-x: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td {
      padding: 9px 12px;
      border-bottom: 1px solid rgba(51,65,85,.65);
      text-align: left;
      white-space: nowrap;
    }
    th { color: var(--muted); font-weight: 600; font-size: 12px; background: rgba(15,23,42,.35); }
    tr:hover td { background: rgba(56,189,248,.05); }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
    .wrap { white-space: normal; max-width: 420px; }
    .empty { padding: 18px; color: var(--muted); font-size: 13px; }
    .banner {
      padding: 10px 14px;
      border-radius: 8px;
      margin-bottom: 16px;
      font-size: 13px;
      border: 1px solid;
      display: none;
    }
    .banner.show { display: block; }
    .banner.zombie { background: rgba(239,68,68,.12); border-color: var(--red); color: #fecaca; }
    .banner.info { background: rgba(56,189,248,.12); border-color: var(--accent); color: #bae6fd; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <div>
        <h1>Death-1C · Контроль дубликатов сеансов 1С</h1>
        <small id="subtitle">Загрузка состояния кластера…</small>
      </div>
    </div>
    <div class="controls">
      <span id="mode-badges"></span>
      <button class="primary" onclick="scanNow()">Сканировать сейчас</button>
      <button id="btn-dryrun" onclick="toggleDryRun()">Dry-Run</button>
      <button id="btn-demo-dup" style="display:none" onclick="spawnDuplicate(false)">+ Дубликат (Сидоров)</button>
      <button id="btn-demo-zombie" class="danger" style="display:none" onclick="spawnDuplicate(true)">+ Зависший дубликат (Zombie)</button>
    </div>
  </header>

  <main>
    <div id="zombie-banner" class="banner zombie"></div>
    <div id="err-banner" class="banner info"></div>

    <div class="kpis">
      <div class="kpi"><div class="label">Всего сеансов в кластере</div><div class="value" id="k-total">—</div></div>
      <div class="kpi"><div class="label">Под контролем (клиенты)</div><div class="value" id="k-elig">—</div></div>
      <div class="kpi"><div class="label">Завершено более ранних</div><div class="value" id="k-term">—</div></div>
      <div class="kpi"><div class="label">Dry-Run срабатываний</div><div class="value" id="k-dry">—</div></div>
      <div class="kpi"><div class="label">Зависших (Zombie)</div><div class="value" id="k-zomb">—</div></div>
      <div class="kpi"><div class="label">Циклов проверки</div><div class="value" id="k-cyc">—</div></div>
    </div>

    <section>
      <h2>
        <span>Активные сеансы кластера</span>
        <span class="badge b-gray" id="sess-count">0</span>
      </h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>ИБ</th>
              <th>Пользователь</th>
              <th>Приложение</th>
              <th>Хост / IP</th>
              <th>Создан (started-at)</th>
              <th>Активность</th>
              <th>Статус</th>
              <th>СУБД / Память</th>
              <th>UUID сеанса</th>
            </tr>
          </thead>
          <tbody id="sessions-body"></tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>
        <span>Журнал обнаружений и завершений ранних сеансов</span>
        <span class="badge b-gray" id="hist-count">0</span>
      </h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Время</th>
              <th>Действие</th>
              <th>ИБ</th>
              <th>Пользователь</th>
              <th>Завершаемый (более ранний)</th>
              <th>Сохранённый (новейший)</th>
              <th>Причина</th>
            </tr>
          </thead>
          <tbody id="history-body"></tbody>
        </table>
      </div>
    </section>
  </main>

  <script>
    let currentDryRun = false;

    function esc(s) {
      return String(s ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;");
    }

    function fmtTime(iso) {
      if (!iso) return "—";
      return iso.replace("T", " ").slice(0, 19);
    }

    function fmtMem(bytes) {
      if (!bytes) return "0 МБ";
      return (bytes / (1024 * 1024)).toFixed(1) + " МБ";
    }

    function actionBadge(act) {
      if (act === "terminate") return '<span class="badge b-red">ЗАВЕРШЁН</span>';
      if (act === "dry_run") return '<span class="badge b-amber">DRY-RUN</span>';
      if (act === "skipped") return '<span class="badge b-gray">ПРОПУЩЕН</span>';
      if (act === "error") return '<span class="badge b-red">ОШИБКА</span>';
      return '<span class="badge b-blue">' + esc(act) + '</span>';
    }

    async function fetchStatus() {
      const resp = await fetch("/api/status");
      const data = await resp.json();
      render(data);
    }

    async function scanNow() {
      await fetch("/api/scan", { method: "POST" });
      await fetchStatus();
    }

    async function toggleDryRun() {
      await fetch("/api/dry-run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dry_run: !currentDryRun })
      });
      await fetchStatus();
    }

    async function spawnDuplicate(zombie) {
      await fetch("/api/demo/spawn-duplicate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ zombie })
      });
      await fetchStatus();
    }

    function render(data) {
      const cfg = data.config || {};
      const stats = data.stats || {};
      const rep = data.last_report || {};
      currentDryRun = !!cfg.dry_run;

      document.getElementById("subtitle").textContent =
        `RAS: ${cfg.ras_address} · Интервал: ${cfg.poll_interval_sec}с · Группировка: ${cfg.group_by} · Обновлено: ${fmtTime(data.server_time)}`;

      const badges = [];
      badges.push(cfg.demo ? '<span class="badge b-purple">DEMO КЛАСТЕР</span>' : '<span class="badge b-blue">LIVE RAC</span>');
      badges.push(cfg.dry_run ? '<span class="badge b-amber">DRY-RUN (без убийства)</span>' : '<span class="badge b-green">АВТОЗАВЕРШЕНИЕ ВКЛ</span>');
      document.getElementById("mode-badges").innerHTML = badges.join(" ");

      const dryBtn = document.getElementById("btn-dryrun");
      dryBtn.textContent = cfg.dry_run ? "Выключить Dry-Run" : "Включить Dry-Run";
      dryBtn.className = cfg.dry_run ? "warn" : "";

      document.getElementById("btn-demo-dup").style.display = cfg.demo ? "inline-block" : "none";
      document.getElementById("btn-demo-zombie").style.display = cfg.demo ? "inline-block" : "none";

      document.getElementById("k-total").textContent = rep.sessions_total ?? 0;
      document.getElementById("k-elig").textContent = rep.sessions_eligible ?? 0;
      document.getElementById("k-term").textContent = stats.terminated ?? 0;
      document.getElementById("k-dry").textContent = stats.dry_run_hits ?? 0;
      const zombies = rep.zombie_sessions || [];
      document.getElementById("k-zomb").textContent = zombies.length;
      document.getElementById("k-cyc").textContent = stats.cycles ?? 0;

      const zBanner = document.getElementById("zombie-banner");
      if (zombies.length > 0) {
        zBanner.className = "banner zombie show";
        zBanner.innerHTML = `<strong>Обнаружены зависшие (Zombie) сеансы (${zombies.length}):</strong> ` +
          zombies.map(z => `${esc(z.user_name)} [session-id=${z.session_id}, process=${esc(z.process)}, ${esc(z.db_proc_info || "нет данных СУБД")}]`).join("; ");
      } else {
        zBanner.className = "banner zombie";
      }

      const errs = rep.errors || [];
      const eBanner = document.getElementById("err-banner");
      if (errs.length > 0) {
        eBanner.className = "banner info show";
        eBanner.textContent = "Предупреждения цикла: " + errs.join(" | ");
      } else {
        eBanner.className = "banner info";
      }

      const sessions = data.sessions || [];
      document.getElementById("sess-count").textContent = sessions.length;
      const sBody = document.getElementById("sessions-body");
      if (sessions.length === 0) {
        sBody.innerHTML = '<tr><td colspan="10" class="empty">Сеансы отсутствуют</td></tr>';
      } else {
        sBody.innerHTML = sessions.map(s => {
          const statusTags = [];
          if (s.is_zombie) statusTags.push('<span class="badge b-red">ZOMBIE</span>');
          if (s.hibernate) statusTags.push('<span class="badge b-amber">Спящий</span>');
          else statusTags.push('<span class="badge b-green">Активен</span>');
          if (!s.monitored) statusTags.push('<span class="badge b-gray">Исключён</span>');

          const dbms = s.duration_current_dbms > 0 || s.blocked_by_dbms > 0
            ? `DBMS: ${s.duration_current_dbms}с (blk ${s.blocked_by_dbms})`
            : fmtMem(s.memory_current);

          return `<tr>
            <td class="mono">${esc(s.session_id)}</td>
            <td><strong>${esc(s.infobase_name)}</strong></td>
            <td>${esc(s.user_name || "(пусто)")}</td>
            <td><span class="badge b-blue">${esc(s.app_id)}</span></td>
            <td>${esc(s.host)} ${s.client_ip ? `<span class="mono">(${esc(s.client_ip)})</span>` : ""}</td>
            <td class="mono">${fmtTime(s.started_at)}</td>
            <td class="mono">${fmtTime(s.last_active_at)}</td>
            <td>${statusTags.join(" ")}</td>
            <td class="mono">${esc(dbms)}</td>
            <td class="mono">${esc(s.session)}</td>
          </tr>`;
        }).join("");
      }

      const history = data.history || [];
      document.getElementById("hist-count").textContent = history.length;
      const hBody = document.getElementById("history-body");
      if (history.length === 0) {
        hBody.innerHTML = '<tr><td colspan="7" class="empty">Дублирующиеся сеансы ещё не фиксировались</td></tr>';
      } else {
        hBody.innerHTML = history.map(h => {
          const term = h.terminated_session || {};
          const kept = (h.kept_sessions || [])[0] || {};
          return `<tr>
            <td class="mono">${fmtTime(h.timestamp)}</td>
            <td>${actionBadge(h.action)}</td>
            <td>${esc(h.infobase_name)}</td>
            <td><strong>${esc(term.user_name)}</strong></td>
            <td class="mono">#${esc(term.session_id)} · ${fmtTime(term.started_at)} (${esc(term.app_id)})</td>
            <td class="mono">#${esc(kept.session_id)} · ${fmtTime(kept.started_at)} (${esc(kept.app_id)})</td>
            <td class="wrap">${esc(h.reason)}${h.error ? ` <br><span class="badge b-red">${esc(h.error)}</span>` : ""}</td>
          </tr>`;
        }).join("");
      }
    }

    fetchStatus();
    setInterval(fetchStatus, 3000);
  </script>
</body>
</html>
"""


class WebDashboardServer:
    def __init__(
        self,
        monitor: SessionMonitor,
        host: str = "0.0.0.0",
        port: int = 8080,
    ) -> None:
        self.monitor = monitor
        self.host = host
        self.port = port
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        monitor = self.monitor

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                logger.debug("Web %s - %s", self.address_string(), format % args)

            def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, html: str, status: int = HTTPStatus.OK) -> None:
                body = html.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                    return parsed if isinstance(parsed, dict) else {}
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return {}

            def do_GET(self) -> None:
                if self.path in ("/", "/index.html"):
                    self._send_html(DASHBOARD_HTML)
                    return
                if self.path == "/api/status":
                    self._send_json(monitor.get_snapshot())
                    return
                if self.path == "/healthz":
                    self._send_json({"ok": True})
                    return
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:
                if self.path == "/api/scan":
                    report = monitor.run_once()
                    self._send_json({"ok": True, "report": report.to_dict()})
                    return
                if self.path == "/api/dry-run":
                    body = self._read_json_body()
                    monitor.set_dry_run(bool(body.get("dry_run", False)))
                    self._send_json({"ok": True, "dry_run": monitor.config.dry_run})
                    return
                if self.path == "/api/demo/spawn-duplicate":
                    if not isinstance(monitor.client, MockRacClient):
                        self._send_json(
                            {"error": "Available only in --demo mode"},
                            status=HTTPStatus.BAD_REQUEST,
                        )
                        return
                    body = self._read_json_body()
                    zombie = bool(body.get("zombie", False))
                    created = monitor.client.spawn_duplicate_session(
                        user_name=str(body.get("user_name") or "Сидоров К.В."),
                        make_existing_zombie=zombie,
                    )
                    self._send_json({"ok": True, "spawned_session": created.session})
                    return
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        actual_port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="death-1c-web",
            daemon=True,
        )
        self._thread.start()
        logger.info("Web dashboard listening on http://%s:%s", self.host, actual_port)
        return actual_port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
