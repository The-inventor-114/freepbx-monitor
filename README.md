# FreePBX Monitor

[![CI](https://github.com/The-inventor-114/freepbx-monitor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/The-inventor-114/freepbx-monitor/actions/workflows/ci.yml)

Панель наблюдения за одной FreePBX: транки, внутренние номера и состояние сервера.
Размещается на отдельном сервере и используется через LAN/VPN.
Управление звонками и настройками АТС не предусмотрено.

**Стадия:** проектирование. Рабочего приложения пока нет, подключение к АТС не выполнено.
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
Ближайшая задача — [обследование установки, TASK-001](https://github.com/The-inventor-114/freepbx-monitor/issues/2).

## Локальная проверка документации

Нужен Node.js 22 или новее:

```sh
npx --yes markdownlint-cli2@0.24.2
```

Это проверка оформления Markdown, не тесты приложения или доступности FreePBX.
С появлением кода в CI добавляются его линтеры, тесты и сборка.

## Публичные данные

Репозиторий предназначен для публичной разработки. Пароли, адреса боевой инфраструктуры,
дампы БД, записи разговоров и необезличенные диагностические материалы сюда не добавляются.
Лицензия на распространение кода пока не выбрана владельцем.
