# Мониторинг Telegram-каналов с вакансиями

> Автоматизированный read-only сбор свежих вакансий из курируемых IT-каналов Telegram с фильтрацией по матрице ролей, зарплате и дедупликацией против `Pipeline`.

## Продуктовое назначение

Профильные Telegram-каналы — важный P0-источник вакансий, где нередко публикуются прямые контакты нанимающих менеджеров и роли, не дошедшие до HeadHunter. Однако ежедневный ручной просмотр 15+ каналов создаёт информационный шум и отнимает много времени.

Workflow **Telegram Sourcing** решает эту задачу:
- регулярно собирает свежие посты только из проверенного реестра каналов;
- автоматически отсекает нерелевантные специальности и вакансии с зарплатой ниже порога;
- убирает уже известные вакансии через сверку с `Pipeline`;
- складывает структурированный список новых лидов для последующей ручной/семантической квалификации.

---

## Основные функции

- **Три уровня курируемых каналов (`TIERS`):**
  - `core` (5 каналов): `jobs_project_managers`, `workayte`, `forproducts`, `jobs_pm`, `careerstation_pm`;
  - `test` (9 каналов): `jobs_in_it_remoute`, `it_vakansii_jobs`, `workfortop_pro`, `product_jobs`, `projects_jobs_feed`, `aiproductjobs`, `hcareers_jobs`, `agile_jobs`, `itsmjob`;
  - `optional` (3 канала): `zarubezhom_jobs`, `forchiefs`, `rfoundersjobs`;
  - также поддерживается выбор `all` или ручной список через `--channels`.
- **Ограничение глубины и свежести:** настраиваемое окно свежести (`--days`, по умолчанию `14`) и лимит страниц на канал (`--max-pages`, по умолчанию `2`).
- **Фильтрация по Search Scope:**
  - проверка по матрице ролей `Project / Delivery / Implementation` (`--match-matrix-only`);
  - встроенный зарплатный фильтр (`настраиваемый порог net (из Search Scope)`, если зарплата указана).
- **Извлечение ссылок и дедупликация:** выделяет внешние URL из текста постов, дедуплицирует между каналами и против `Pipeline` (`--pipeline-snapshot` или `--live-pipeline`).
- **Интеграция с центром управления:** последний результат (`telegram_latest.json`) отображается в общей сводке `./jobsync-vps status`.

---

## Техническое описание

### Безопасность и fail-closed границы
- **Только публичный доступ:** парсинг открытой веб-версии `https://t.me/s/<channel>` через стандартный `urllib` с запретом редиректов (`NoRedirect`), без cookies, без авторизации Telegram-аккаунта и без сторонних MTProto-клиентов.
- **Ограничения чтения:** жёсткий лимит размера ответа (`4 000 000` байт), таймаут `25` секунд, разрешённые хосты ограничены (`t.me`).
- **Fail-closed:** при HTTP-ошибке, редиректе, сетевом сбое, превышении лимита тела или обнаружении authwall/CAPTCHA обработка канала останавливается с явным кодом (`FAILED_CLOSED_*`).
- **Zero writes:** сбор носит исключительно discovery-характер — в Google Sheets ничего не пишется, статус `READY` и права на отправку не выдаются.

### Ключевые модули
- **CLI-вход:** [`jobsync-vps`](../../../jobsync-vps) (`telegram-sweep`) → [`tools/jobsync_quality/jobsync_quality/vps_control_surface.py`](../../../tools/jobsync_quality/jobsync_quality/vps_control_surface.py)
- **Реализация:** [`tools/jobsync_quality/jobsync_quality/telegram_monitor.py`](../../../tools/jobsync_quality/jobsync_quality/telegram_monitor.py)
- **Общие компоненты:** `linux_portal_adapters.py` (`matches_role_matrix`), `salary_filter.py`, `pipeline_readonly_slice.py`, `linux_sweep.py` (`atomic_json`, `default_state_root`).
- **Локальное хранилище артефактов:** `<state_root>/jobsync/telegram_latest.json` (вне Git).

### Примеры команд (Linux VPS)

```bash
# Сухой прогон (0 сетевых запросов)
./jobsync-vps telegram-sweep --dry-run --json

# Сбор по основным каналам (core) за последние 14 дней с дедупликацией против live Pipeline
./jobsync-vps telegram-sweep --tier core --days 14 --live-pipeline --match-matrix-only --json

# Точечный проход по выбранным каналам
./jobsync-vps telegram-sweep --channels jobs_project_managers workayte --days 7 --json
```

---

## Связанные канонические документы

- Реестр источников вакансий (`research/SOURCE_REGISTRY.md` — приватный operational-артефакт, исключён из публичного зеркала)
- [JobSync: корпоративные порталы и центр управления](../jobsync-corporate-portals/README.md)
- [Sourcing v2.1 и воронка Pipeline](../sourcing-and-pipeline/README.md)
