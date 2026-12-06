# Подключение PC-02 к координатору по локальной сети

> Архивная инструкция для одного из этапов внедрения. Для актуальных каталогов и правил импорта см. README в корне.

Это порядок действий для Windows PowerShell. Сам по себе этот файл ничего не запускает: Coordinator не стартовал, брандмауэр не менялся, файлы `data\` на компьютерах не переписывались.

Порт 8790 в интернет не открывается. Обычный HTTP снаружи localhost не стартует. Агент проверяет сертификат по файлу CA и не умеет отключать эту проверку. Общий токен флота и токен агента идут только внутри уже проверенного HTTPS.

На этой копии репозитория `wingman_fleet_transport` сейчас `localhost_development`, `wingman_fleet_agent_id` пустой, `wingman_fleet_autostart` выключен, файла `data\wingman_fleet.json` нет. Слот PC-02 ещё не записан.

## Что должно совпасть

| Поле | PC-01 | PC-02 |
|---|---|---|
| `wingman_fleet_role` | `coordinator` | `agent` |
| `wingman_fleet_transport` | `secure_lan` | `secure_lan` |
| `wingman_fleet_url` | `https://192.0.2.10:8790` | `https://192.0.2.10:8790` |
| `wingman_fleet_port` | `8790` | `8790` |
| `wingman_fleet_token` | один и тот же уже существующий токен | тот же токен, не пустой |
| `wingman_fleet_agent_id` | можно оставить пустым | тот же id, что у слота 2 |
| `wingman_fleet_autostart` | `false` | `false` |
| `wingman_fleet_tls_ca` | путь к `ca.pem` | путь к копии `ca.pem` |
| `wingman_fleet_tls_cert` | путь к `server.pem` | пусто |
| `wingman_fleet_tls_key` | путь к `server.key` | пусто |

Пустой токен на PC-02 взял бы секрет из местного состава, и он не совпадёт с PC-01. Значение токена в эту инструкцию не вписывается.

В панели слот 2 — ведомый пары 1, карточка аккаунта подписана `PC-02`. В поле `agent_id` этого слота и в `wingman_fleet_agent_id` на PC-02 должна быть одна и та же строка. Пока состав пуст, для обоих мест подойдёт `pc2`.

Закрытые ключи — это `ca.key` и `server.key`. Они остаются на PC-01. В диагностические строки, архив PC-02 и журналы они не входят. Доступ к папке сертификатов после выпуска есть только у текущей учётной записи и у SYSTEM.

Повторный выпуск в ту же папку не выполняется: программа останавливается, если любой из четырёх файлов уже есть. Так старая пара не смешивается с новой. Если запись оборвалась и в папке лежит неполный набор, всю папку переименовывают и выпускают заново. Недокачанный набор не дописывают.

## 1. Выпуск сертификатов на PC-01

Сначала резервная копия. Её делают до любой правки `data\config.yaml`.

```powershell
Set-Location C:\Users\Operator\Downloads\R.I.P.-Panel
Copy-Item -LiteralPath data\config.yaml -Destination data\config.yaml.bak-stage36
```

Если файл состава уже есть:

```powershell
Copy-Item -LiteralPath data\wingman_fleet.json -Destination data\wingman_fleet.json.bak-stage36
```

Выпуск. Команда `--help` проверена в этом репозитории. Сам выпуск на `C:\FSM_Research\FLEET_TLS` отсюда не запускался.

```powershell
Set-Location C:\Users\Operator\Downloads\R.I.P.-Panel
.\.venv\Scripts\python.exe -m modules.fleet_agent.tls_cert --ip 192.0.2.10 --out C:\FSM_Research\FLEET_TLS
```

Появятся `ca.pem`, `ca.key`, `server.pem`, `server.key`. Сертификат сервера годен около 90 дней и содержит адрес `192.0.2.10`. Координатор не стартует, если адрес в сертификате не совпадает с адресом в `wingman_fleet_url`, ключ не соответствует сертификату, срок вышел, нет назначения TLS-сервера или подпись принадлежит другому CA.

Проверка, что ключ закрыт от остальных учётных записей:

```powershell
icacls C:\FSM_Research\FLEET_TLS\server.key
```

В списке должны быть только текущий пользователь и SYSTEM. Строк Everyone, Все и Пользователи быть не должно.

## 2. Настройка Coordinator

На PC-01 во вкладке Wingman выставить роль координатора, транспорт `secure_lan`, URL `https://192.0.2.10:8790`, порт `8790`, автозапуск выключен. Указать три пути:

- CA: `C:\FSM_Research\FLEET_TLS\ca.pem`
- сертификат: `C:\FSM_Research\FLEET_TLS\server.pem`
- ключ: `C:\FSM_Research\FLEET_TLS\server.key`

Общий токен флота оставить уже существующим. Если состав пуст, у слота 2 записать `agent_id` `pc2` и сохранить. Кнопку «Старт цикла» не нажимать.

## 3. Правило брандмауэра только для PC-02

Синтаксис `netsh` проверен, правило не создавалось.

```powershell
netsh advfirewall firewall add rule name="R.I.P. Fleet 8790" dir=in action=allow protocol=TCP localport=8790 remoteip=192.0.2.20
```

Не указывать `remoteip=any`. На роутере порт 8790 наружу не пробрасывать.

## 4. Запуск Coordinator

```powershell
Set-Location C:\Users\Operator\Downloads\R.I.P.-Panel
.\.venv\Scripts\python.exe .\main.py --fleet-coordinator
```

Либо вкладка Wingman, кнопка «Координатор». Окно не закрывать. В строке запуска будет `https://192.0.2.10:8790`. Токен в этой строке не печатается.

## 5. Проверка HTTPS

На PC-01, во втором окне PowerShell. `curl` без `.exe` в PowerShell — это другой командлет, поэтому нужна именно `curl.exe`. Этот вызов на адресе `192.0.2.10` отсюда не выполнялся.

```powershell
curl.exe --cacert C:\FSM_Research\FLEET_TLS\ca.pem https://192.0.2.10:8790/v1/health
```

Ожидается `"ok": true`. Без файла CA или с чужим CA запрос должен завершиться ошибкой. Ключ `-k` не использовать.

## 6. Обновление комплекта PC-02

Комплект лежит в `C:\FSM_Research\AGENT_PC02_DEPLOY_STAGE36`. Его переносят на PC-02 целиком, без папки сертификатов PC-01. На PC-02:

```powershell
Set-Location C:\FSM_Research\AGENT_PC02_DEPLOY_STAGE36
powershell -NoProfile -ExecutionPolicy Bypass -File .\Update-PC02.ps1
```

Скрипт обновляет код в `C:\CS2_Agent_PC02` и не трогает `data\`, журналы, `config.yaml`, состав и `.venv`. Прежние `main.py`, `config`, `core` и `modules` копируются в `C:\CS2_Agent_PC02\backup-<дата>\previous`.

Затем проверка, ещё до регистрации:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Check-PC02Config.ps1
```

Скрипт печатает роль, транспорт, URL, порт, id агента и автозапуск. Про токен он говорит только «задан» или «не задан» и не показывает само значение. `ca.pem` должен существовать, а пути ключей на PC-02 должны быть пустыми.

## 7. Передача только публичного CA

На PC-01 копируют один файл. Папку `FLEET_TLS` целиком не копировать: в ней лежат закрытые ключи.

```powershell
Copy-Item -LiteralPath C:\FSM_Research\FLEET_TLS\ca.pem -Destination <съёмный-диск-или-папка>\ca.pem
```

На PC-02 положить этот файл, например, в `C:\CS2_Agent_PC02\ca.pem`, и записать этот путь в `wingman_fleet_tls_ca`. Поля сертификата и ключа на PC-02 оставить пустыми. Транспорт `secure_lan`, URL `https://192.0.2.10:8790`, общий токен тот же, что на PC-01, `wingman_fleet_agent_id` равен id слота 2.

## 8. Безопасная регистрация PC-02

На PC-01, пока координатор уже запущен, во втором окне:

```powershell
Set-Location C:\Users\Operator\Downloads\R.I.P.-Panel
.\.venv\Scripts\python.exe .\main.py --fleet-issue-code
```

Код печатается один раз на экран. Его нет в аргументах процесса и в журнале. В панели то же самое делает кнопка «Код» у слота 2. Код действует 300 секунд.

На PC-02 код копируют в буфер обмена и сразу запускают регистрацию. Вставка через Ctrl+V в режим `getpass` на Windows передаёт один управляющий символ, поэтому для буфера есть отдельный режим. Код не попадает в аргументы, переменные окружения и адрес запроса. Перед HTTPS проверяется формат: ровно 32 символа, только `0-9` и `a-f`. После чтения очищается текущий буфер. История буфера Windows при этом не стирается.

```powershell
Set-Location C:\FSM_Research\PC02_ENROLL_HOTFIX
powershell -NoProfile -ExecutionPolicy Bypass -File .\Enroll-PC02.ps1
```

Режим клавиатуры сохранён и по-прежнему не принимает код аргументом:

```powershell
Set-Location C:\CS2_Agent_PC02
.\.venv\Scripts\python.exe .\main.py --fleet-enroll
```

Токен агента записывается через DPAPI (`CryptProtectData`, флаг без окна) в `data\fleet\credentials\<agent_id>.bin` и читается только этой учётной записью Windows. Повторный ввод того же кода отклоняется.

Если агент уже зарегистрирован, новый код не выдаётся, пока на PC-01 регистрацию слота не отзовут. После отзыва выпускают новый код и снова выполняют `--fleet-enroll`. Старый токен после этого не принимается.

## 9. Запуск пассивного наблюдения

На PC-02, после регистрации. Скрипт включает датчик, не сохраняет снимки и не даёт агенту выполнять действия в CS2:

```powershell
Set-Location C:\FSM_Research\AGENT_PC02_DEPLOY_STAGE36
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-Observer.ps1
```

Тот же запуск вручную:

```powershell
Set-Location C:\CS2_Agent_PC02
$env:CS2_INVITE_SENSOR_ENABLED = "true"
$env:CS2_INVITE_SENSOR_SAVE_FRAMES = "false"
$env:CS2_INVITE_OBSERVER_TEST = "true"
.\.venv\Scripts\python.exe .\main.py --fleet-agent
```

`CS2_INVITE_OBSERVER_TEST` отклоняет команды, которые управляли бы игрой. Обычный агент без этой переменной ведёт себя как раньше. Кнопку «Старт цикла» не нажимать.

## 10. Проверка передачи состояний на PC-01

Вкладка Wingman, текстовое поле. У агента PC-02 строка «Приглашение обнаружено» показывает:

- `визуальный признак COMPACT_INVITE_HINT, отправитель не подтверждён`
- или то же с `EXPANDED_INVITE_HINT`
- `нет`, когда приглашения не видно
- `не определено`, когда кадр ненадёжен

Это не SteamID64 и не состав лобби. Подсказка старше 15 секунд перестаёт быть свежей. По сети уходит состояние, рамка, причина и отметка процесса. Снимок экрана не передаётся. Координатор из-за этой строки ничего не нажимает.

## 11. Остановка и откат

Остановить просмотр: Ctrl+C в окне координатора и в окне агента. Кнопка «Стоп» останавливает цикл матча, а не этот просмотр.

Удалить правило брандмауэра:

```powershell
netsh advfirewall firewall delete rule name="R.I.P. Fleet 8790"
```

Вернуть прежние настройки на том компьютере, где делалась копия:

```powershell
Set-Location C:\Users\Operator\Downloads\R.I.P.-Panel
Copy-Item -LiteralPath data\config.yaml.bak-stage36 -Destination data\config.yaml -Force
```

Состав возвращают только если его копия была сделана:

```powershell
Copy-Item -LiteralPath data\wingman_fleet.json.bak-stage36 -Destination data\wingman_fleet.json -Force
```

На PC-02 прежний код агента возвращает скрипт комплекта. Он не трогает `data\`:

```powershell
Set-Location C:\FSM_Research\AGENT_PC02_DEPLOY_STAGE36
powershell -NoProfile -ExecutionPolicy Bypass -File .\Rollback-PC02.ps1
```

Папку `C:\FSM_Research\FLEET_TLS` можно оставить на PC-01. На PC-02 удалить скопированный `ca.pem`, если соединение больше не нужно.

## Перевыпуск сертификата

1. Остановить координатор.
2. Переименовать папку, не удаляя её сразу:

```powershell
Rename-Item -LiteralPath C:\FSM_Research\FLEET_TLS -NewName FLEET_TLS_old
```

3. Выполнить выпуск из шага 1 ещё раз в `C:\FSM_Research\FLEET_TLS`.
4. Пути в настройках PC-01 уже указывают на эту папку, менять их не нужно.
5. На PC-02 заменить только `ca.pem`. Старый CA новую подпись не примет.
6. Токен агента от сертификата не зависит. Пока регистрацию не отзывали, заново вводить код не нужно.
7. `ca.key` и `server.key` по-прежнему остаются на PC-01.
