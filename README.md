
# Config Manager / Reconfiguration Execution Engine

## 📌 Описание

`Config Manager` — подсистема выполнения сетевой реконфигурации в проекте адаптивной реконфигурации VLAN.

Сервис выполняет роль **Reconfiguration Execution Engine**:

- получает план изменений из Kafka;
- валидирует внешний task-формат от Decision Engine;
- разбивает внешний task на batch'и по устройствам;
- выполняет batch'и параллельно;
- выполняет actions внутри одного batch строго последовательно;
- при ошибке выполняет rollback текущего batch;
- учитывает criticality batch'ей;
- публикует результат выполнения каждого batch в Kafka.

Сервис **не занимается**:

- расчётом новой конфигурации;
- принятием решений;
- анализом метрик;
- хранением полной модели сети;
- API Gateway / Web UI.

---

## 🧠 Роль сервиса в общей системе

Актуальная схема взаимодействия:

```text
Kafka topic: reconfig.tasks
        ↓
KafkaTaskConsumer
        ↓
TaskWorker
        ↓
ExternalTaskAdapter
        ↓
TaskService
        ↓
ExecutionService
        ↓
Action-классы
        ↓
DeviceConnector
        ├── FakeDeviceConnector
        ├── SSHDeviceConnector / Netmiko
        └── будущий DryRunCiscoConnector
        ↓
RollbackService
        ↓
Kafka topic: results.reconfig
````

---

## 🗂️ Структура проекта

```text
app/
├── domain/
│   └── actions.py              # Command-классы реконфигурации
├── integrations/
│   ├── connector_factory.py    # выбор DeviceConnector по CONNECTOR_TYPE
│   ├── device_connector.py     # базовый интерфейс устройства
│   ├── fake_connector.py       # локальная fake-реализация устройства
│   ├── fake_message_bus.py     # fake message bus для локального режима
│   ├── kafka_consumer.py       # Kafka consumer
│   ├── kafka_message_bus.py    # Kafka producer
│   ├── message_bus.py          # базовый интерфейс message bus
│   └── ssh_connector.py        # SSH/Netmiko connector для Cisco IOS
├── repositories/
│   └── task_repository.py      # доступ к данным задач
├── schemas/
│   ├── common.py               # внутренние Pydantic-схемы
│   ├── external.py             # внешний контракт от Decision Engine
│   └── messages.py             # сообщения результата
├── services/
│   ├── execution_service.py    # выполнение task/batch/action
│   ├── external_task_adapter.py# внешний task → внутренние task
│   ├── rollback_service.py     # rollback выполненных actions
│   └── task_service.py         # создание и запуск task
├── workers/
│   └── task_worker.py          # основной worker обработки сообщений
├── config.py                   # настройки приложения
├── db.py                       # подключение к БД
├── enums.py                    # статусы, типы actions, connector types
├── exceptions.py               # доменные исключения
├── main_worker.py              # entrypoint worker-процесса
└── models.py                   # SQLAlchemy ORM-модели
```

API-слой удалён: сервис больше не содержит FastAPI endpoints, потому что API Gateway относится к другой подсистеме проекта.

---

## 🔄 Жизненный цикл обработки task

### 1. Получение внешнего сообщения

Worker получает сообщение из Kafka topic:

```text
reconfig.tasks
```

Ожидаемый внешний формат:

```json
{
  "id": "external-task-id",
  "batches": [
    {
      "id": "external-batch-id",
      "criticality": "CRITICAL",
      "actions": [
        {
          "id": "external-action-id",
          "device_id": "device-id",
          "action_type": "ADD_VLAN",
          "params": {
            "vlan_id": 20,
            "vlan_name": "users-20"
          },
          "previous_state": {},
          "target_state": {}
        }
      ]
    }
  ]
}
```

---

### 2. Валидация внешнего контракта

Входной JSON валидируется через схемы:

```text
ExternalReconfigurationTaskMessage
ExternalBatchMessage
ExternalActionMessage
```

Дополнительно проверяется, что все actions внутри одного batch относятся к одному устройству.

---

### 3. Адаптация внешнего task

Внешняя модель:

```text
1 external task = N batch'ей
1 batch = 1 устройство
```

Текущая внутренняя модель:

```text
1 internal task = 1 устройство
```

Поэтому используется `ExternalTaskAdapter`:

```text
1 external task → N internal task
```

Каждый внешний batch преобразуется в отдельный внутренний task.

Служебные поля сохраняются в `params` action'а:

```text
_external_task_id
_external_batch_id
_external_action_id
_criticality
_previous_state
_target_state
```

---

### 4. Параллельное выполнение batch'ей

`TaskWorker` выполняет batch'и через `ThreadPoolExecutor`.

Правило выполнения:

```text
batch'и разных устройств → параллельно
actions внутри одного batch → последовательно
```

Каждый batch выполняется в отдельной SQLAlchemy-сессии.

---

### 5. Последовательное выполнение actions

Внутри каждого internal task работает `ExecutionService`.

Он выполняет actions по `sequence`:

```text
Action 1 → Action 2 → Action 3
```

Каждый action:

* переводится в доменный action-класс через `build_action`;
* выполняется через `DeviceConnector`;
* сохраняет `result_payload`;
* сохраняет `rollback_data`;
* обновляет статус выполнения.

---

### 6. Ошибка и rollback

Если action падает, текущий batch откатывается.

Rollback выполняется в обратном порядке уже успешно выполненных actions:

```text
Action 3 rollback
Action 2 rollback
Action 1 rollback
```

Приоритетный источник rollback:

```text
previous_state от Decision Engine
```

Если `previous_state` отсутствует или пустой, используется fallback `rollback_data`, сформированный во время выполнения.

---

### 7. Публикация результата

После завершения каждого batch публикуется короткое сообщение в Kafka topic:

```text
results.reconfig
```

Формат результата:

```json
{
  "task_id": "external-task-id",
  "batch_id": "external-batch-id",
  "status": "SUCCESS",
  "error_reason": null,
  "applied_at": "2026-05-11T19:39:54.992Z"
}
```

Результат публикуется **по одному сообщению на batch**.

CLI-команды, `rollback_data` и подробный вывод устройства наружу не отправляются.

---

## ⚠️ Criticality

Поддерживаются три уровня criticality:

| Criticality | Порядок запуска | Поведение при ошибке |
| ----------- | --------------- | -------------------- |
| `CRITICAL`  | Выполняются первыми. Внутри уровня допускается параллельное выполнение. | Откатить текущий batch. Если хотя бы один CRITICAL batch завершился неуспешно, `NORMAL` и `OPTIONAL` batch'и не стартуют. По ним отправляется `FAILED`. |
| `NORMAL`    | Запускаются только после успешного завершения всех `CRITICAL` batch'ей. Внутри уровня допускается параллельное выполнение. | Откатить текущий batch. Остальные `NORMAL`/`OPTIONAL` batch'и продолжают выполняться. |
| `OPTIONAL`  | Запускаются после завершения `NORMAL` batch'ей. Внутри уровня допускается параллельное выполнение. | Откатить текущий batch. Ошибка фиксируется в логах и result-message, но не блокирует другие batch'и. |

Итоговая политика запуска:

```text
CRITICAL → NORMAL → OPTIONAL
```

Это сделано специально, чтобы batch'и с меньшим приоритетом не успевали примениться до результата критических изменений.

---

## 🧩 Поддерживаемые action_type

На уровне доменной логики и fake-connector поддерживаются:

```text
ADD_VLAN
DELETE_VLAN
SET_ACCESS
SET_TRUNK
SWITCH_VLAN
CREATE_SUBINTERFACE
DELETE_SUBINTERFACE
```

Также сохранена совместимость со старыми внутренними action names:

```text
CREATE_VLAN
ASSIGN_ACCESS_VLAN
ALLOW_VLAN_ON_TRUNK
```

---

## 🧱 Основные компоненты

### ExternalTaskAdapter

Преобразует внешний контракт от Decision Engine во внутренние `TaskCreateRequest`.

Главная задача:

```text
external task with N batches → N internal tasks
```

---

### TaskWorker

Основная точка обработки сообщений.

Функции:

* валидирует входной JSON;
* вызывает `ExternalTaskAdapter`;
* запускает batch'и параллельно;
* соблюдает criticality-логику;
* публикует результат каждого batch.

---

### ExecutionService

Исполнитель внутреннего task.

Функции:

* создаёт checkpoint;
* выполняет batch;
* выполняет actions строго последовательно;
* фиксирует статусы;
* логирует выполнение;
* инициирует rollback при ошибке.

---

### RollbackService

Откатывает успешно выполненные actions в обратном порядке.

Использует:

* `previous_state`, если он передан;
* `rollback_data`, если `previous_state` отсутствует.

---

### DeviceConnector

Абстракция взаимодействия с сетевым устройством.

Текущие реализации:

```text
FakeDeviceConnector
SSHDeviceConnector
DryRunCiscoConnector
```

---

### FakeDeviceConnector

Локальный эмулятор сетевого устройства.

Используется для:

* локальной разработки;
* проверки бизнес-логики;
* проверки rollback;
* проверки parallel execution;
* проверки criticality;
* запуска demo без реальной инфраструктуры.

---

### SSHDeviceConnector

Заготовка реального connector через Netmiko для Cisco IOS.

Используется для будущей интеграции с EVE-NG или реальными коммутаторами.

Требует:

* PostgreSQL с таблицей `network_device`;
* `mgmt_ip` устройства;
* доступность устройства по сети;
* включённый SSH;
* username/password;
* enable secret при необходимости.

В локальном режиме без стенда использовать `CONNECTOR_TYPE=NETMIKO` не нужно.

---

## ⚙️ Настройки окружения

Пример локального `.env`:

```env
APP_NAME=config-manager
APP_VERSION=0.1.0
DEBUG=true
LOG_LEVEL=INFO

DATABASE_URL=sqlite:///./config_manager.db
DB_ECHO=false
DB_POOL_PRE_PING=true

KAFKA_ENABLED=false
KAFKA_BOOTSTRAP_SERVERS=localhost:9092
KAFKA_REQUEST_TOPIC=reconfig.tasks
KAFKA_RESULT_TOPIC=results.reconfig
KAFKA_GROUP_ID=config-manager

CONNECTOR_TYPE=FAKE

MAX_PARALLEL_BATCHES=4

SSH_DEFAULT_USERNAME=
SSH_DEFAULT_PASSWORD=
SSH_ENABLE_SECRET=
SSH_DEVICE_TYPE=cisco_ios
SSH_CONNECT_TIMEOUT_SECONDS=10
SSH_GLOBAL_DELAY_FACTOR=1
SSH_SAVE_CONFIG=false
```

Для локальной разработки использовать:

```env
CONNECTOR_TYPE=FAKE
KAFKA_ENABLED=false
DATABASE_URL=sqlite:///./config_manager.db
```

Для будущего реального стенда:

```env
CONNECTOR_TYPE=NETMIKO
DATABASE_URL=postgresql+psycopg2://postgres:postgres@postgres:5432/admin_panel
KAFKA_ENABLED=true
```

---

## ▶️ Запуск worker

Локальный запуск worker-процесса:

```bash
python -m app.main_worker
```

Важно: worker — это долгоживущий процесс. Он не должен завершаться сам.

Если `KAFKA_ENABLED=false`, worker будет просто выполнять пустой `poll()` в цикле.

---

## 🧪 Локальное тестирование

Основной локальный demo-скрипт:

```bash
python run_external_demo.py
```

Он проверяет:

```text
1. ADD_VLAN + SET_ACCESS CASE
2. FAIL + ROLLBACK CASE
3. CRITICAL FAIL CASE
4. OPTIONAL FAIL CASE
5. SET_TRUNK CASE
6. SWITCH_VLAN CASE
7. CREATE_SUBINTERFACE CASE
8. DELETE_SUBINTERFACE + DELETE_VLAN CASE
```

Ожидаемые результаты:

```text
ADD_VLAN + SET_ACCESS CASE              → SUCCESS
FAIL + ROLLBACK CASE                    → ROLLED_BACK
CRITICAL FAIL CASE                      → ROLLED_BACK / FAILED для незапущенных
OPTIONAL FAIL CASE                      → ROLLED_BACK + SUCCESS следующего batch
SET_TRUNK CASE                          → SUCCESS
SWITCH_VLAN CASE                        → SUCCESS
CREATE_SUBINTERFACE CASE                → SUCCESS
DELETE_SUBINTERFACE + DELETE_VLAN CASE  → SUCCESS
```

Пример результата:

```json
[
  {
    "task_id": "external-task-success-001",
    "batch_id": "batch-success-sw-1",
    "status": "SUCCESS",
    "error_reason": null,
    "applied_at": "2026-05-11T19:39:54.992Z"
  }
]
```

---

## 🔌 Kafka

При включённом Kafka-режиме:

```env
KAFKA_ENABLED=true
```

Consumer читает из:

```text
reconfig.tasks
```

Producer публикует в:

```text
results.reconfig
```

Docker Compose должен передавать:

```yaml
KAFKA_ENABLED: "true"
KAFKA_BOOTSTRAP_SERVERS: kafka:9092
KAFKA_REQUEST_TOPIC: reconfig.tasks
KAFKA_RESULT_TOPIC: results.reconfig
KAFKA_GROUP_ID: config-manager
CONNECTOR_TYPE: FAKE
MAX_PARALLEL_BATCHES: 4
```

## Approval statuses and DB constraint

When `APPROVAL_REQUIRED=true`, the worker uses task-level statuses
`AWAITING_CONFIRMATION` and `CONFIRMED` in `reconfiguration_task_status`.

If PostgreSQL check constraint still allows only:
`IN_PROGRESS`, `SUCCESS`, `FAILED`, `ROLLED_BACK`, `CANCEL`,
you must extend the migration constraint accordingly; otherwise INSERT will fail
with a status constraint violation at runtime.


---

## 🧾 Логирование и audit trail

В проект добавлено двухуровневое логирование:

1. **Консольные structured logs** через стандартный модуль `logging`.
2. **Персистентный журнал выполнения** в таблице `execution_logs`.

Основные события:

```text
EXTERNAL_TASK_RECEIVED
BATCH_JOBS_BUILT
BATCH_JOB_SUBMITTED
BATCH_JOB_STARTED
TASK_STARTED
CHECKPOINT_CREATED
BATCH_STARTED
ACTION_STARTED
ACTION_SUCCESS
ACTION_FAILED
BATCH_SUCCESS
BATCH_FAILED
ROLLBACK_STARTED
ACTION_ROLLBACK_STARTED
ACTION_ROLLBACK_SUCCESS
ACTION_ROLLBACK_FAILED
ROLLBACK_SUCCESS
ROLLBACK_FAILED
BATCH_RESULT_PUBLISHED
EXTERNAL_TASK_FINISHED
```

Пример консольного лога:

```text
2026-05-14 15:46:19 | INFO | app.services.execution_service | ACTION_SUCCESS: Action CREATE_SUBINTERFACE completed. {"action_type": "CREATE_SUBINTERFACE", "device_id": "sw-1"}
```

Уровень логирования задаётся через `.env`:

```env
LOG_LEVEL=INFO
```

Для просмотра сохранённых логов в SQLite можно выполнить:

```sql
SELECT created_at, level, message, context_json
FROM execution_logs
ORDER BY created_at DESC
LIMIT 50;
```

Проверить логирование отдельно:

```bash
python run_logging_demo.py
```

Скрипт выполняет demo-task и выводит два слоя журналирования:

- structured logs в консоль;
- сохранённые записи из таблицы `execution_logs`.

---

## 🗄️ База данных

Сервис хранит локальное состояние выполнения:

```text
reconfiguration_tasks
batches
action_executions
checkpoints
execution_logs
```

Эти таблицы нужны для:

* трассировки выполнения;
* фиксации статусов;
* хранения rollback data;
* хранения checkpoint;
* отладки и демонстрации.

Для будущего реального SSH-режима используется внешняя таблица общей БД:

```text
network_device
```

Минимально необходимые поля:

```text
id
hostname
mgmt_ip
status
```

Планируемый lookup:

```sql
SELECT mgmt_ip
FROM network_device
WHERE id = :device_id
  AND status = 'ACTIVE';
```

---

## 🧪 Режимы connector'ов

### FAKE

```env
CONNECTOR_TYPE=FAKE
```

Используется сейчас.

Назначение:

* локальная разработка;
* проверка бизнес-логики;
* проверка rollback;
* проверка criticality;
* проверка параллельности.

---

### NETMIKO

```env
CONNECTOR_TYPE=NETMIKO
```

Будущий режим для реальных устройств или EVE-NG.

Назначение:

* подключение по SSH;
* отправка Cisco IOS CLI-команд;
* выполнение реальной реконфигурации.

Локально без PostgreSQL и сетевых устройств этот режим не использовать.

---

### DRY_RUN_CISCO

Режим безопасной демонстрации Cisco IOS команд без SSH-подключения.

```env
CONNECTOR_TYPE=DRY_RUN_CISCO
```

Назначение:

* локально генерировать Cisco IOS команды;
* не подключаться к устройствам;
* безопасно демонстрировать, какие команды были бы отправлены.

Быстрая проверка генерации команд:

```bash
python run_dry_run_demo.py
```

---

## ✅ Текущий статус разработки

Готово:

```text
✅ внешний контракт от Decision Engine
✅ adapter external task → internal tasks
✅ параллельное выполнение batch'ей
✅ последовательное выполнение actions внутри batch
✅ criticality CRITICAL / NORMAL / OPTIONAL
✅ rollback текущего batch
✅ result-message по каждому batch
✅ Kafka topics reconfig.tasks / results.reconfig
✅ fake-инфраструктура
✅ поддержка всех необходимых action_type на fake layer
✅ UTC/Z applied_at
✅ заготовка SSH/Netmiko connector
✅ удалён API-слой
```

---

## ⚠️ Текущие ограничения

```text
- Netmiko connector не проверен на реальном устройстве.
- В локальной разработке нет PostgreSQL network_device и реальных коммутаторов.
- Credentials пока берутся из .env.
- DryRunCiscoConnector реализован: генерирует Cisco IOS команды без SSH.
- target_state пока не верифицируется после выполнения.
- retry/idempotency пока не реализованы.
- previous_state пока хранится внутри params, а не в отдельной колонке БД.
```

---

## 🚀 План развития

Ближайшие задачи:

```text
1. Добавить pytest-тесты для adapter, worker, rollback, action factory.
2. Подготовить README/документацию к защите.
3. Проверить Netmiko connector на EVE-NG/реальных устройствах при появлении инфраструктуры.
4. Добавить верификацию target_state после выполнения action.
5. Добавить retry/idempotency для повторной обработки сообщений.
```

Интеграционные задачи:

```text
1. Подключить PostgreSQL network_device lookup.
2. Проверить SSHDeviceConnector на EVE-NG или реальном Cisco IOS.
3. Проверить ADD_VLAN / DELETE_VLAN через Netmiko.
4. Проверить SET_ACCESS / SET_TRUNK через Netmiko.
5. Проверить rollback через previous_state.commands.
6. Настроить credentials storage совместно с командой.
```

---

## 💡 Ключевая идея проекта

Система представляет собой execution engine для сетевой реконфигурации VLAN.

Ключевые свойства:

```text
- message-driven architecture;
- adapter для внешнего контракта Decision Engine;
- Command Pattern для action'ов;
- параллельное выполнение batch'ей на разных устройствах;
- последовательное выполнение actions внутри batch;
- rollback на основе previous_state;
- обработка criticality;
- публикация результата в Kafka;
- трассируемость выполнения через БД и execution logs;
- расширяемость через DeviceConnector.
```

Краткая формулировка:

```text
Config Manager получает план реконфигурации из Kafka, параллельно применяет batch'и на разных устройствах, последовательно выполняет actions внутри каждого batch, выполняет rollback при ошибках и публикует результат каждого batch в Kafka topic results.reconfig.
