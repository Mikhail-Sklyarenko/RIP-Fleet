# Архитектура PC01

Описание опирается на снимок PC01. Исходники работающих PC02, PC03 и PC04 ожидаются.

## Вход и управление

- [main.py](main.py) запускает классическую панель или оболочку R.I.P.-Panel с флагом `--rip-panel`. Там же реализованы отдельные режимы `--fleet-coordinator`, `--fleet-agent` и регистрации.
- [panel/app.py](panel/app.py) подключает UI и контроллер. Новая оболочка и её страницы расположены в [panel/rip/](panel/rip/). [FleetHost](modules/fleet_agent/host.py) связывает состояние и операции флота с приложением, запускает Coordinator и локальный агент.
- [Coordinator](core/wingman_fleet/coordinator.py) принимает наблюдения и ACK, проверяет протокол и выдаёт команды. [models.py](core/wingman_fleet/models.py) задаёт модели сообщений. [run_fsm.py](core/wingman_fleet/run_fsm.py), [assignments.py](core/wingman_fleet/assignments.py) и [store.py](core/wingman_fleet/store.py) содержат переходы состояния, назначения и SQLite-хранилище.

## Обмен и выполнение команд

[FleetServer](core/wingman_fleet/server.py) обслуживает HTTP API с поддержкой TLS. [HttpTransport](modules/fleet_agent/transport.py) отправляет heartbeat на `/v1/heartbeat`. В том же модуле `InProcessTransport` передаёт сообщения координатору внутри процесса. Параметры LAN и TLS задаются при запуске через FleetHost.

[AgentService](modules/fleet_agent/service.py) обрабатывает команды и возвращает состояние. [journal.py](modules/fleet_agent/journal.py) ведёт журнал команд, а [live.py](modules/fleet_agent/live.py) содержит Windows-бэкенд. Наблюдение за игрой, приглашения и поиск вынесены в модули в `modules/fleet_agent/`. Логика запуска Steam и CS2 находится в `modules/launcher/`; конфигурация интерфейса и ресурсы наблюдения — в `resources/`.

[config/paths.py](config/paths.py) разделяет корень приложения и изменяемые данные. По умолчанию данные располагаются в `data/`, с возможностью переопределить путь через `FARM_PANEL_DATA_DIR`. К ним относятся конфиг, vault, roster, БД Coordinator, журналы и учётные данные агентов. Публичный снимок содержит схемы и загрузчики, а рабочие значения хранятся на компьютерах.

## Совместимость

`APP_VERSION` берётся из [core/startup_checks.py](core/startup_checks.py), `PROTOCOL_VERSION` — из [core/wingman_fleet/__init__.py](core/wingman_fleet/__init__.py). Один номер версии может соответствовать нескольким снимкам, поэтому сверяйте манифесты и различия файлов. Для изменения протокола или команд проверьте обе стороны обмена и порядок обновления. Перед развёртыванием проверяйте повторную доставку, устаревшие сообщения, STOP при активном поиске и после завершения сессии.
