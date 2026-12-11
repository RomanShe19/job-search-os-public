# LinkedIn: поиск вакансий, рекрутерская сеть и очередь аутрича

> Модульный рабочий процесс для LinkedIn (P1): публичный поиск вакансий, исследование контактов, расширение сети рекрутеров, контролируемый аутрич по активным вакансиям, post-rejection networking и разведка перед интервью.

## Продуктовое назначение

LinkedIn в Job Search OS используется не для холодного спама, а как точечный усилитель основной воронки в целевых компаниях Tier 1–1B:
- находить дополнительные IT PM / Delivery / Implementation вакансии;
- заранее собирать пассивную сеть рекрутеров и Talent Acquisition в целевых компаниях (Connection Pool);
- выходить на рекрутера по **уже квалифицированной** вакансии с коротким, фактологичным сообщением;
- аккуратно поддерживать контакт с рекрутерами Tier 1–1B после отказа (не оспаривая решение, а сохраняя связь на будущие роли);
- собирать профессиональный контекст об интервьюере перед назначенным собеседованием.

---

## Основные функции

### 1. Публичный сбор вакансий (`linkedin-sweep`)
- Guest-поиск публичных карточек вакансий LinkedIn по матрице запросов (`Project Manager`, `Delivery Manager`, `Implementation Manager`) и локации (`--location Russia`) с паузой между запросами (`--delay-seconds`).
- Фильтрация по матрице ролей (`--match-matrix-only`), зарплатный фильтр (`настраиваемый порог net (из Search Scope)`), дедупликация против `Pipeline`.
- Поддержка `--browser-import` для безопасного импорта публичных карточек из браузера.

### 2. Детерминированная проверка аутрича (`linkedin-outreach-check`)
- Проверяет подготовленный пакет аутрича на соответствие жёстким правилам модуля `research/linkedin/` до любой ручной отправки: наличие квалифицированной вакансии/контекста, корректный класс контакта, отсутствие дублирования активного адресата, соответствие формату и ограничениям.

### 3. Очередь черновиков аутрича (`linkedin-draft-queue`)
- Строит приоритизированную очередь черновиков сообщений на основе актуального `Pipeline`:
  - режимы: `all`, `active` (под активные вакансии), `post-rejection` (networking после отказа в Tier 1–1B);
  - фильтр по тирам компаний: `tier1`, `tier1-1b` (по умолчанию), `all`;
  - ограничение нагрузки на одну компанию (`--max-per-company`, по умолчанию `1`) и общий лимит (`--limit`, по умолчанию `10`);
  - автоматическая генерация поисковых ссылок для подбора рекрутеров в нужной компании и вывод в JSON или готовый Markdown (`--markdown`).

### 4. Продуктовые регламенты (`research/linkedin/`)
- **People Research (`PEOPLE_RESEARCH.md`)** — классификация контактов без ложных допущений (сотрудник ≠ referral, рекрутер в компании ≠ владелец конкретной вакансии).
- **Connection Pool (`CONNECTION_POOL.md`)** — пассивное расширение пула рекрутеров (до 3–10 контактов в крупных компаниях Tier 1–1B).
- **Substantive Outreach (`OUTREACH.md`)** — не более одного активного адресата на вакансию/цель одновременно; эскалация к другому контакту только последовательно; сверка текста с `.agents/redpolitika.md`.
- **Post-Rejection Networking (`POST_REJECTION_NETWORKING.md`)** — отказ по вакансии всегда финален; контакт используется только для будущих независимо квалифицированных ролей.
- **Interview Intelligence (`INTERVIEW_INTELLIGENCE.md`)** — ограниченное исследование подтверждённого интервьюера перед назначенной встречей.
- **Own Profile (`PROFILE.md`, `PROFILE_UPDATE_GUIDE.md`)** — синхронизация собственного профиля LinkedIn с Master CV (только ручное обновление после утверждения).

---

## Техническое описание

### Границы безопасности и инварианты
- **Автоотправка отсутствует:** система никогда не отправляет приглашения или сообщения в LinkedIn автоматически — только `PREPARE_ONLY` и черновики для ручной отправки пользователем.
- **Строгий URL-валидатор:** `linkedin_url()` допускает только `https://www.linkedin.com/jobs/view/...`; передача `hh.ru` немедленно блокируется с `HH_TRANSPORT_LOCK_FORBIDDEN`.
- **Fail-closed на authwall/CAPTCHA:** при обнаружении `authwall`, `checkpoint`, `captcha` или `sign in to linkedin` публичный сбор останавливается без попыток обхода.
- **Нет локального fit-скоринга:** LinkedIn не переопределяет основную квалификацию `Eligibility → Fit` из `PROJECT_CONTEXT.md`.

### Ключевые модули и файлы
- **CLI-вход:** [`jobsync-vps`](../../../jobsync-vps) (`linkedin-sweep`, `linkedin-outreach-check`, `linkedin-draft-queue`) → [`tools/jobsync_quality/jobsync_quality/vps_control_surface.py`](../../../tools/jobsync_quality/jobsync_quality/vps_control_surface.py)
- **Реализация:** [`tools/jobsync_quality/jobsync_quality/linkedin_workflow.py`](../../../tools/jobsync_quality/jobsync_quality/linkedin_workflow.py)
- **Операционные регламенты:** `research/linkedin/README.md` *(приватный operational-артефакт, исключён из публичного зеркала)*, `V1_RUNBOOK.md`, `OUTREACH.md`, `CONNECTION_POOL.md`, `POST_REJECTION_NETWORKING.md`, `PEOPLE_RESEARCH.md`, `INTERVIEW_INTELLIGENCE.md`, `MEASUREMENT.md`.
- **Локальное хранилище артефактов:** `<state_root>/jobsync/linkedin_latest.json` (вне Git).

### Примеры команд (Linux VPS)

```bash
# Сухой прогон сбора вакансий LinkedIn
./jobsync-vps linkedin-sweep --dry-run --json

# Публичный сбор вакансий с дедупликацией против live Pipeline
./jobsync-vps linkedin-sweep --live-pipeline --match-matrix-only --json

# Проверка черновика аутрича по правилам контракта
./jobsync-vps linkedin-outreach-check --input <outreach_payload.json> --json

# Генерация очереди черновиков для Tier 1–1B в формате Markdown
./jobsync-vps linkedin-draft-queue --live-pipeline --tiers tier1-1b --max-per-company 1 --limit 10 --markdown
```

---

## Связанные канонические документы

- Канонический модуль LinkedIn (`research/linkedin/README.md`) *(приватный operational-артефакт, исключён из публичного зеркала)*
- [JobSync: корпоративные порталы и центр управления](../jobsync-corporate-portals/README.md)
- [Sourcing v2.1 и воронка Pipeline](../sourcing-and-pipeline/README.md)
