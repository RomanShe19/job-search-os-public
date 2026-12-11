# JobSync: мониторинг корпоративных порталов и единый центр управления

> Рабочий процесс Фазы 2 (WP-6): единая read-only точка обзора всех каналов поиска на VPS и выборочный мониторинг карьерных сайтов целевых IT-компаний Tier 1–1B и Хабр Карьеры.

## Продуктовое назначение

Часть сильных вакансий в крупных российских IT-компаниях появляется на собственных карьерных сайтах раньше HeadHunter или вообще не публикуется на общих джоб-бордах. В то же время ручной обход десятков корпоративных сайтов занимает часы и быстро забрасывается.

**JobSync** решает две задачи:

1. **Единый центр управления на VPS** — показывает сводный статус всех источников поиска (HeadHunter, корпоративные порталы, Telegram, LinkedIn) и состояние `Pipeline` в одном структурированном выводе.
2. **Повторяемый read-only мониторинг стабильных порталов** — собирает публичные вакансии с целевых сайтов, отфильтровывает нерелевантные роли и низкие зарплаты, сверяет с `Pipeline` и выдаёт чистый дифф новых вакансий без дублей и без автоотклика.

---

## Основные функции

### 1. Единый статус и реестр порталов
- `status` — собирает локальное состояние HH-рантайма (без запуска действий), проекцию здоровья корпоративных источников (Gate BR), статус последних проходов Telegram и LinkedIn, а также сводку по `Pipeline`.
- `portals` — выводит список подключённых порталов, их режим (`READ_ONLY_MONITOR`) и статус доверия.
- `sweep-plan` — строит план прохода (`PLAN_ONLY`, `network_calls=0`, `external_writes=0`) для проверки перед реальным запуском.

### 2. Bounded read-only sweep корпоративных порталов и Хабр Карьеры
Подключены **8 публичных адаптеров**:

| Портал | Идентификатор | Тип источника | Способ сбора |
|---|---|---|---|
| **Avito** | `avito` | Tier 1 Corporate | Публичный XML sitemap (`career.avito.com`) + фильтр релевантных категорий |
| **Сбер** | `sber` | Tier 1 Corporate | Публичный JSON API (`rabota.sber.ru`) |
| **Яндекс** | `yandex` | Tier 1 Corporate | Публичный JSON API (`yandex.ru/jobs/api/publications`) |
| **VK** | `vk` | Tier 1 Corporate | Публичный JSON API (`team.vk.company/career/api/v2/vacancies`) |
| **YADRO** | `yadro` | Tier 1 Corporate | Публичный JSON API (`careers.yadro.com/api/v1/vacancies`) |
| **Контур** | `kontur` | Tier 1 Corporate | Публичный каталог (`kontur.ru/career/vacancies`) |
| **Т-Банк** | `tbank` | Tier 1 Extended | Публичный каталог (`tbank.ru/career`) |
| **Хабр Карьера** | `habr` | P0 Job Board | Публичный RSS-фид по матрице запросов (`career.habr.com`) |

Режимы и фильтрация:
- `--mode smoke` — быстрая проверка (1 запрос, 1 страница);
- `--mode exhaust --max-pages 20` — полный проход по матрице ролей `Project / Delivery / Implementation` (жёсткий потолок — 50 страниц на запрос);
- `--match-matrix-only` — строгая фильтрация по матрице целевых ролей;
- встроенный зарплатный фильтр (`настраиваемый порог net (из Search Scope)`, если зарплата указана);
- дедупликация против локального снимка или live-среза `Pipeline`;
- `--browser-import <file.json>` — безопасный импорт публичных данных из браузерного экспорта (строго для зарегистрированных хостов, `hh.ru` жёстко запрещён).

### 3. Оффлайн-контроль качества (Phase 1 Foundation)
- Проверка актуальности привязанных контрактов (`owner_manifest.json`) и детекция `STALE_GOLD`.
- Проверка прав на egress фикстур (`SYNTHETIC`, `SANITIZED_PUBLIC`, `USER_LOCAL_REFERENCE`).
- Регрессионная таксономия (позитивные, негативные, `STRETCH`, responsibility-driven, stale, conflict, injection, factual mutation, dedup).
- Проверка корпоративных `SearchTarget` и инвариантов состояния откликов (`ApplicationLog` append-only, неизменяемость отправленных текстов).

---

## Техническое описание

### Границы безопасности и инварианты
- **Строго read-only:** `auto_apply = False`, `external_writes = 0`. JobSync никогда не пишет в Google Sheets (`Pipeline`/`ApplicationLog`) и не отправляет отклики.
- **Изоляция от HeadHunter:** любая попытка передать `hh.ru` или поддомены через адаптеры или `--browser-import` немедленно завершается fail-closed ошибкой `HH_TRANSPORT_LOCK_FORBIDDEN`.
- **Никаких cookies и приватного HTML:** адаптеры работают только с публичными GET-эндпоинтами разрешённых хостов (`ALLOWED_HOSTS`).
- **Атомарная запись артефактов:** результаты проходов сохраняются локально (вне Git) в `<state_root>/jobsync/sweeps/` через атомарную запись.
- **Стандарт полного охвата:** статус `COMPLETE` по корпоративной проходке присваивается только при доказуемом постраничном исчерпании (`TIER1_1B_CORPORATE_PASS_STANDARD_V1.md`).

### Архитектура и ключевые модули
- **Точка входа (Linux VPS):** [`jobsync-vps`](../../../jobsync-vps) → [`tools/jobsync_quality/jobsync_quality/vps_control_surface.py`](../../../tools/jobsync_quality/jobsync_quality/vps_control_surface.py)
- **Windows-обёртка (legacy):** `jobsync.ps1` (legacy Windows wrapper, в приватном репо)
- **Адаптеры и sweep:** `linux_portal_adapters.py`, `linux_sweep.py`, `salary_filter.py`, `pipeline_readonly_slice.py`
- **Корпоративное здоровье и Gate BR:** `corporate_source_health_read_model.py`, `phase5_corporate_status_view.py`, `phase6_agent_read_interface.py`, `avito_*`, `sber_*`, `yandex_pilot.py`, `kontur_pilot.py`
- **Оффлайн-контракты:** `contracts.py`, `application_state.py`, `pilot_safety.py`, `submission_snapshot.py`

### Примеры команд (Linux VPS)

```bash
# Сводный статус всех каналов (HH, корпоративные порталы, Telegram, LinkedIn, Pipeline)
./jobsync-vps status --json

# Список подключённых порталов и их статусов
./jobsync-vps portals --json

# Сухой план прохода без сетевых вызовов
./jobsync-vps sweep-plan --portals avito sber yandex vk yadro habr --json

# Быстрый smoke-проход по выбранным порталам
./jobsync-vps sweep --mode smoke --portals avito sber yandex --json

# Полный проход по матрице ролей с дедупликацией против live Pipeline
./jobsync-vps sweep --mode exhaust --max-pages 20 --live-pipeline --match-matrix-only --json
```

---

## Связанные канонические документы

- Решение CEO Council по JobSync (`research/process/JOBSYNC_CEO_COUNCIL_DECISION_2026-09-17.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Стандарт доказуемого полного охвата Tier 1–1B v1 (`research/process/TIER1_1B_CORPORATE_PASS_STANDARD_V1.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Реестр источников вакансий (`research/SOURCE_REGISTRY.md` — приватный operational-артефакт, исключён из публичного зеркала)
- [Технический README пакета `tools/jobsync_quality`](../../../tools/jobsync_quality/README.md)
