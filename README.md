# Death-1C

Приложение на Python (без внешних зависимостей, только стандартная библиотека) для **отслеживания продублированных сеансов пользователей на сервере 1С:Предприятие 8.3** и **автоматического завершения более ранних сеансов** через официальную службу администрирования кластера **RAS / RAC**.

Подробный разбор архитектуры сервера 1С (`ragent`, `rmngr`, `rphost`, `ras`, `rac`), механики открытия сеансов, спящего режима (`hibernate`), причин зависаний и дублирования вынесен в отдельную документацию: **[docs/1C_SERVER_MECHANICS.md](docs/1C_SERVER_MECHANICS.md)**.

---

## Возможности

- **Работа с живым кластером 1С через `rac` / `ras`** (кроссплатформенно: Linux и Windows, автопоиск `rac`/`rac.exe`).
- **Детерминированный выбор завершаемых сеансов**:
  - группировка по `(информационная база, пользователь)` (или с учётом `app-id` / `host`);
  - сортировка по времени создания **`started-at`** (при совпадении — по `session-id`);
  - **новейший** сеанс сохраняется, **все более ранние** принудительно завершаются через `rac session terminate`.
- **Защита от случайного завершения критичных сеансов**:
  - по умолчанию отслеживаются только интерактивные клиентские приложения (`1CV8C`, `1CV8`, `WebClient`);
  - `BackgroundJob` (фоновые задания), `COMConnection`, `WebServerExtension`, `Designer` (Конфигуратор), пустые пользователи и `DefUser` не затрагиваются;
  - настраиваемые лимиты на пользователя (`user_limits`), фильтры баз (`include_infobases` / `exclude_infobases`), режим `dry-run`, `only_hibernated`, `protect_active_dbms`, `min_newest_age_sec`.
- **Детектор «зависших» (Zombie) сеансов**:
  - если после вызова `rac session terminate` сеанс не исчезает дольше `zombie_after_sec`, приложение помечает его как зависший и выводит диагностику (`process`, `blocked-by-dbms`, `db-proc-info`).
- **Аудит-лог в формате JSONL** (`logs/terminations.jsonl`) и **встроенный веб-интерфейс** (живой мониторинг, ручной скан, переключение Dry-Run).
- **Встроенный `--demo`-режим** (симулятор кластера 1С) — можно сразу протестировать логику и веб-панель без подключения к боевому серверу 1С.

---

## Быстрый старт

### 1. Запуск на встроенном симуляторе (`--demo`)

Однократная проверка в режиме просмотра (`--dry-run`):
```bash
python3 main.py --demo --once --dry-run
```

Однократная проверка с завершением более ранних дубликатов:
```bash
python3 main.py --demo --once
```

Непрерывный мониторинг + веб-дашборд на порту `8080`:
```bash
python3 main.py --demo --web --web-port 8080
```

### 2. Подключение к реальному серверу 1С

На сервере 1С должна быть запущена служба **RAS** (порт по умолчанию `1545`), например на Linux:
```bash
/opt/1cv8/x86_64/current/ras cluster --daemon --port=1545 localhost:1540
```

Скопируйте пример конфигурации и укажите параметры вашего сервера:
```bash
cp config.example.json config.json
```

Сначала рекомендуется запустить в безопасном режиме `--dry-run`:
```bash
python3 main.py --config config.json --dry-run --once
```

Запуск в постоянном режиме с веб-панелью:
```bash
python3 main.py --config config.json
```

---

## Основные параметры конфигурации (`config.example.json`)

| Параметр | По умолчанию | Описание |
|---|---|---|
| `rac_path` | автопоиск `rac` | Путь к утилите `rac` / `rac.exe` |
| `ras_address` | `localhost:1545` | Адрес и порт службы RAS |
| `cluster_id` | `""` | UUID кластера (если пусто — опрашиваются все кластеры) |
| `cluster_user` / `cluster_pwd` | `""` | Учётные данные администратора кластера (если заданы в кластере) |
| `poll_interval_sec` | `15` | Интервал проверки в секундах |
| `dry_run` | `false` | Если `true`, дубликаты только логируются без вызова `terminate` |
| `target_app_ids` | `["1CV8C", "1CV8", "WebClient"]` | Типы клиентских приложений, участвующие в дедупликации |
| `ignore_users` | `["", "DefUser"]` | Пользователи-исключения |
| `group_by` | `"infobase_user"` | Ключ группировки: `infobase_user`, `infobase_user_app`, `infobase_user_host` |
| `max_sessions_per_user` | `1` | Сколько новейших сеансов оставлять |
| `user_limits` | `{}` | Индивидуальные лимиты по логинам, например `{"ГлавныйБухгалтер": 2}` |
| `min_newest_age_sec` | `0` | Задержка (сек) после старта нового сеанса перед завершением старого |
| `only_hibernated` | `false` | Завершать ранние сеансы только если они в спящем режиме (`hibernate = yes`) |
| `protect_active_dbms` | `false` | Не завершать ранний сеанс, пока в нём идёт активный запрос СУБД |
| `zombie_after_sec` | `60` | Через сколько секунд неумирающий сеанс помечается как Zombie |
| `web_enabled` / `web_port` | `false` / `8080` | Встроенный HTTP-дашборд |

Поддерживаются также переменные окружения: `DEATH1C_RAC_PATH`, `DEATH1C_RAS_ADDRESS`, `DEATH1C_CLUSTER_ID`, `DEATH1C_CLUSTER_USER`, `DEATH1C_CLUSTER_PWD`, `DEATH1C_POLL_INTERVAL`, `DEATH1C_DRY_RUN`, `DEATH1C_AUDIT_LOG`, `DEATH1C_LOG_LEVEL`, `DEATH1C_WEB_HOST`, `DEATH1C_WEB_PORT`.

---

## Развёртывание как службы

- **Linux (`systemd`)**: пример юнита в [`deploy/death-1c.service`](deploy/death-1c.service).
- **Windows (`Task Scheduler`)**: пример PowerShell-скрипта в [`deploy/install-windows-task.ps1`](deploy/install-windows-task.ps1).

---

## Запуск тестов

```bash
python3 -m unittest discover -s tests -v
```
