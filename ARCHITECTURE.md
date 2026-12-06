# Архитектура RIP-Fleet

## Роли и вход

PC01 содержит панель, Coordinator и локальный агент. [main.py](main.py) выбирает классическую панель или оболочку R.I.P.-Panel с флагом `--rip-panel`, а также обрабатывает headless-режимы `--fleet-coordinator` и `--fleet-agent`. [panel/rip/](panel/rip/) содержит страницы новой оболочки. [FleetHost](modules/fleet_agent/host.py) связывает состояние и операции флота с приложением.

PC02, PC03 и PC04 используют `main.py --fleet-agent` в своих независимых деревьях. В архиве PC02 есть часть UI и ресурсы, оставшиеся в дереве общего приложения. Архивы PC03 и PC04 содержат headless-деревья. В них `main.py` по-прежнему содержит запасную GUI-ветку с импортом `panel.app`, которого в этих архивах нет. Headless-ветка возвращается раньше этого импорта.

## Обмен и выполнение команд

[Coordinator](core/wingman_fleet/coordinator.py) принимает наблюдения и ACK, проверяет протокол и выдаёт команды. [models.py](core/wingman_fleet/models.py) задаёт модели сообщений. [run_fsm.py](core/wingman_fleet/run_fsm.py), [assignments.py](core/wingman_fleet/assignments.py) и [store.py](core/wingman_fleet/store.py) содержат переходы состояния, назначения и SQLite-хранилище.

[FleetServer](core/wingman_fleet/server.py) обслуживает HTTP API с поддержкой TLS. [HttpTransport](modules/fleet_agent/transport.py) отправляет heartbeat на `/v1/heartbeat`. `InProcessTransport` передаёт сообщения координатору внутри процесса. Параметры LAN и TLS задаются при запуске через FleetHost.

В каждом снимке [AgentService PC01](modules/fleet_agent/service.py) и соответствующий `modules/fleet_agent/service.py` агента обрабатывают команды и возвращают состояние. `journal.py` ведёт локальный журнал команд, `live.py` использует Windows-бэкенд, `core/wingman_fleet/console_diag.py` разбирает консольные события, а `resources/ui_nav/wingman_fleet.yaml` задаёт часть параметров наблюдения и управления UI.

## Отличия снимков

- PC02 и PC03 содержат ветку `CANCEL_SEARCH` с `operation_id` в Windows-бэкенде. PC04 в архиве содержит собственную ветку отмены. Номер протокола у всех равен 4.
- В [PC03 `service.py`](agents/PC03/modules/fleet_agent/service.py) есть `_receive_operator_stops`. Он принимает операторскую отмену из успешного heartbeat до необязательных задач, при этом срочные глобальные команды сохраняют приоритет. Вложенный payload из `PC03_STOP_PATCH.py` побайтно совпадает с активным `service.py` архива.
- Снимок PC02 сохраняет фактические ресурсы и минимальный локальный модуль Steam TOTP с его лицензией. Архив PC02 не содержит отдельного списка Python-зависимостей, тестов или файлов за пределами `app`. PC03 и PC04 содержат свои `requirements.txt`, тесты, графические метки меню и инструменты проверки.
- [config/paths.py](config/paths.py) PC01 разделяет исходники и изменяемые данные. По умолчанию конфиг, vault, roster, БД и журналы находятся в `data/`; путь можно переопределить через `FARM_PANEL_DATA_DIR`. Операторские значения и доверенные сертификаты остаются локальными.

Перед обновлением сравнивайте обе стороны heartbeat и ACK и проверяйте повторную доставку, устаревшие сообщения и STOP. Фактические различия отслеживайте по хешам в [сводке](docs/fleet/BASELINE-2026-12-06.md).
