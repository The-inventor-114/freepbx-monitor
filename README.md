# FreePBX Monitor

[![CI](https://github.com/The-inventor-114/freepbx-monitor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/The-inventor-114/freepbx-monitor/actions/workflows/ci.yml)

Панель наблюдения за одной FreePBX: транки, внутренние номера и состояние сервера.
Размещается на отдельном сервере и используется через LAN/VPN.
Управление звонками и настройками АТС не предусмотрено.

**Стадия:** локальный прототип на вымышленных данных. Подключения приложения к АТС пока нет.
Целевая установка: FreePBX 17.0.33.4 / Asterisk 22.12.0.

## Документы

- [Требования, экраны и показатели](PRD.md).
- [Архитектура и сбор данных](ARCHITECTURE.md).
- [Задачи первой версии и приёмка](TASKS.md).
- [Выбор способа сбора](docs/decisions/ADR-001-collection.md).
- [Как ведём работу в GitHub](CONTRIBUTING.md).
- [Безопасность и сообщения об уязвимостях](SECURITY.md).
- [Изменения](CHANGELOG.md).

## Процесс

Issue описывает задачу и критерии готовности. Ветка `codex/<описание>` содержит её изменения.
Pull Request связывает задачу, diff и результаты проверок. В `main` попадают проверенные изменения.
Прогресс: [доска проекта](https://github.com/users/The-inventor-114/projects/3/views/2),
[задачи](https://github.com/The-inventor-114/freepbx-monitor/issues),
[этапы](https://github.com/The-inventor-114/freepbx-monitor/milestones),
[проверки](https://github.com/The-inventor-114/freepbx-monitor/actions).
Вопросы и идеи можно обсуждать в [Discussions](https://github.com/The-inventor-114/freepbx-monitor/discussions).

Сначала обследуем среду, затем сделаем прототип на тестовых данных, подключим источники,
соберём экраны и проведём приёмку. Подробности — в [плане](TASKS.md).
Подготовлен локальный прототип на вымышленных данных для
[TASK-002](https://github.com/The-inventor-114/freepbx-monitor/issues/3).

## Запустить прототип

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install --only-binary=:all: -r requirements.txt
.venv/Scripts/python.exe run_demo.py
```

Открыть <http://127.0.0.1:8765>. На Linux путь Python — `.venv/bin/python`.
Ctrl+C останавливает оба процесса. Настройки АТС не нужны; доступ только с этого ПК.
Подробности: [запуск и сценарии отказов](docs/prototype.md),
[контракт телеметрии](docs/telemetry.md).

Для TASK-003 добавлен [AMI-клиент и локальная диагностика](docs/ami-adapter.md).
Проверки пока используют тестовый AMI-сервер; подключение приложения к АТС не выполнялось.
Добавлен [автоматический источник реестра FreePBX](docs/freepbx-inventory.md),
который отдельно проверяется на синтетических метаданных и в тестовой MariaDB.
Наблюдатель поддерживает [события поверх полного снимка](docs/ami-events.md)
с периодической сверкой и восстановлением после обрыва.

## Локальная проверка документации

Нужен Node.js 22 или новее:

```sh
npx --yes markdownlint-cli2@0.24.2
```

Это проверка оформления Markdown. В CI также запускаются Ruff, pytest на Python
3.11/3.13 и синтаксическая проверка JavaScript. Это не проверка живой FreePBX.

## Публичные данные

Репозиторий предназначен для публичной разработки. Пароли, адреса боевой инфраструктуры,
дампы БД, записи разговоров и необезличенные диагностические материалы сюда не добавляются.
Лицензия на распространение кода пока не выбрана владельцем.
