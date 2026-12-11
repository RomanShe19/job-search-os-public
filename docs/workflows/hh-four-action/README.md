# HeadHunter Four-Action конвейер

> Канонический рабочий процесс поиска, квалификации, подготовки, актуализации и контролируемой отправки откликов на HeadHunter.

## Продуктовое назначение

HeadHunter — основной P0-источник вакансий для Job Search OS. Ручная работа с десятками поисковых выдач, перепроверкой архивных вакансий, подбором версий резюме и написанием писем создаёт высокий когнитивный шум и ведёт к ошибкам (откликам на устаревшие или неподходящие роли).

Конвейер **HH Four-Action** превращает работу с HeadHunter в четыре раздельных, повторяемых и проверяемых шага без автоотклика:

1. **Найти и отобрать релевантные вакансии** по всем трём целевым трекам (Project / Delivery / Implementation Management) с автоматической фильтрацией шума и дедупликацией против `Pipeline`.
2. **Подготовить качественный пакет отклика** — подобрать подходящее замороженное семейство резюме и подготовить индивидуальное сопроводительное письмо, прошедшее редактуру и утверждение пользователем.
3. **Проверить актуальность вакансии перед отправкой** — убедиться, что вакансия не ушла в архив и её описание (JD) не изменилось с момента подготовки.
4. **Отправить строго одобренный список** с явным криптографическим согласием, фиксацией снимка отправленного резюме и автоматической записью в Google Sheets (`ApplicationLog` и `Pipeline`).

---

## Основные функции

### Action 1 — Сбор, квалификация и пополнение `Pipeline`
- Ограниченный последовательный проход по **36-раздельной поисковой матрице HH** (`max_page=9`), без неконтролируемого скрапинга.
- Дедупликация новых карточек против актуального среза `Pipeline`.
- Трёхступенчатый отбор:
  1. **Детерминированный fast-path** — отсев очевидного non-IT шума и зарплат ниже порога (`< настраиваемый порог net (из Search Scope)`, если зарплата указана).
  2. **Лёгкая семантическая квалификация (`MVP-B v5`)** — быстрая сортировка карточек на `ACTIONABLE` / `HOLD_VERIFY` / `SKIP`.
  3. **Глубокая семантическая проверка полного описания (`MVP-C --sourcing-only`)** — проверка `Scope`, географии и работы из России, `Eligibility`, `Fit` и привязки требований к фактам кандидата (`FactRefs`). Работает с параллелизмом `semantic_workers=6` и контентным кешем по хешу JD.
- Авторизованная запись отобранных вакансий в `Pipeline` с обязательным read-back (0 отправок).

### Action 2 — Подготовка откликов (`PREPARE_ONLY`)
- Выбор подходящего резюме из **8/8 подтверждённых замороженных семейств ADR-137** (подробнее в [README адаптации резюме](../resume-adaptation/README.md)).
- Генерация и обязательная редактура индивидуального сопроводительного письма (`redaktura` + `redpolitika` + фильтр релевантности tech stack).
- Проверка видимого форматирования (`COVER_FORMAT_*`) и обязательное явное утверждение текста пользователем.
- Запись `H` (дата проверки), `S` (резюме), `T` (письмо) в `Pipeline` с проверкой `Q = Готова` и read-back.

### Action 3 — Таргетная актуализация выборки (`Targeted Refresh` + `JD-diff`)
- Точечная перепроверка выбранного подмножества вакансий `OPP` без повторного сканирования всей матрицы.
- Нормализованное сравнение описания вакансии (`vacancy_id`, `title`, `company`, `description`) с 4 строгими исходами:
  - `LIVE_UNCHANGED` — вакансия активна, текст не менялся;
  - `LIVE_CHANGED` — описание изменилось, выставляется блокировка (`invalidation marker`) до повторной квалификации и нового утверждения письма;
  - `CLOSED/ARCHIVED` — вакансия закрыта или в архиве;
  - `UNKNOWN` — любая неопределённость, challenge или сетевой сбой → fail-closed `HOLD`.
- Разделение локальной проверки (`sheets_writes=0`) и отдельно авторизованной синхронизации `H`/`L` в `Pipeline`.

### Action 4 — Авторизованная отправка (`SUBMIT_AUTHORIZED`)
- **Автоотклик отсутствует.** Отправка выполняется только по явному allowlist конкретных `OPP`.
- Проверка `durable invalidation store` (отсутствие или повреждение файла блокирует отправку, даже если в таблице `Q = Готова`).
- Криптографическая привязка согласия пользователя (`LinuxSendConsent`) к точному списку целей и текстам писем.
- Ограниченная отправка с паузами, чтение подтверждения `SUBMITTED_CONFIRMED` и обязательное сохранение полного снимка резюме `resume-snapshot:v2`.
- Запись по схеме **`ApplicationLog`-first** с read-back, затем обновление `Pipeline` (`U = Отклик отправлен`, `V`, `W`) с сохранением формулы `Q` и неизменности отправленного текста `T`.

---

## Техническое описание

### Канонический транспорт (HARD LOCK)
Все операционные обращения к HeadHunter выполняются **только через авторизованный локальный/VPS Chromium с расширением `Job Search OS Phase15 Native Capture`**.
- **Запрещено:** прямые HTTP/API-запросы к `hh.ru`/`api.hh.ru`, `curl`/`requests`/`urllib`, WebDriver/CDP, обход CAPTCHA, прокси-ротация и spoofing.
- На Linux VPS браузер работает в изолированном сервисе `job-search-os-hh-desktop.service` (Chrome `:91`, noVNC строго на `127.0.0.1:6081`).
- Любой challenge, CAPTCHA, `401`/`429`, сбой сессии или неоднозначность парсинга переводят конвейер в fail-closed состояние (`STOPPED_SAFE` / `HOLD`).

### Архитектура и ключевые модули
- **Точка входа (Linux VPS):** [`hh-vps`](../../../hh-vps) → [`tools/hh_retrieval/src/hh_retrieval/vps_operator_cli.py`](../../../tools/hh_retrieval/src/hh_retrieval/vps_operator_cli.py)
- **Историческая Windows-обёртка:** `hh.ps1` (legacy Windows wrapper, в приватном репо) (`process`, `recover`, `status`, `qualify`, `verify`)
- **Браузерное расширение:** `tools/hh_retrieval/browser_extension/phase15_native/`
- **Сбор и транспорт:** `browser_search_transport.py`, `browser_exact_transport.py`, `vps_extension_launcher.py`, `phase10.py`, `phase15_extension_runtime.py`
- **Квалификация и верификация:** `qualification_fastpath.py`, `qualification_codex.py`, `verification_service.py`, `verification_codex.py`, `verification_semantic_cache.py`, `preparation_verifier.py`
- **Action 3 (JD-diff и invalidation):** `action3_targeted_refresh.py`, `action3_jd_invalidation.py`
- **Action 2 / Action 4 (подготовка, согласие, отправка, Sheets):** `tools/resume_adaptation/src/resume_adaptation/` (`issue144_prepare_only.py`, `vps_application_runtime.py`, `semantic_p7_linux_consent.py`, `semantic_authorized_submit.py`, `vps_sheets_oauth_port.py`)
- **Семантический движок:** `codex-cli` с конфигурируемой моделью (по умолчанию актуальная модель каталога, например `gpt-6-luna`; фактические `model` и `cli_version` пишутся в provenance receipt).
- **Хранение локального состояния:** вне Git-репозитория, по кроссплатформенному пути `runtime_paths.default_state_root()` (SQLite ground truth, invalidation store, receipts, кеш). В Git никогда не попадают cookies, токены и сырой авторизованный HTML.

### Примеры команд (Linux VPS)

```bash
# Проверка локального состояния рантайма, расширения и invalidation store
./hh-vps status --json

# Action 1: сухой прогон плана (0 сетевых вызовов, 0 записей)
./hh-vps action1 --dry-run

# Action 1: боевой сбор + квалификация + deep semantic (sourcing-only)
./hh-vps action1 --mode routine --json

# Action 2: подготовка пакета откликов (PLAN_ONLY или PREPARE_ONLY)
./hh-vps action2 --packet <packet.json> --acceptances <acceptances.json> \
  --installed-root <ext_dir> --run-id <run_id> --mode PREPARE_ONLY --json

# Action 3: таргетная проверка свежести и JD-diff
./hh-vps action3 --targets <targets.json> --json

# Action 4: preflight-проверка согласия и инвариантов перед отправкой
./hh-vps action4 --consent <consent.json> --invalidation-store <store.json> \
  --replay-store <replay.json> --signing-key <key> --preflight-only --json
```

---

## Связанные канонические документы

- Четыре действия HH (продуктовый контракт) (`research/process/HH_FOUR_ACTION_OPERATOR_PRODUCT_DECISION_2026-10-16.md` — приватный operational-артефакт, исключён из публичного зеркала)
- План исполнения Mode B v4 (Linux VPS и 8/8 amendment, статус PRODUCT_COMPLETE) (`research/process/JOB_SEARCH_OS_MODE_B_EXECUTION_PLAN_2026-12-03.md` — приватный operational-артефакт, исключён из публичного зеркала)
- HH Chromium Extension Transport Lock (`research/process/HH_CHROMIUM_EXTENSION_TRANSPORT_LOCK_2026-10-04.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Авторизация Chromium на VPS (`research/process/HH_VPS_CHROMIUM_AUTHORIZATION_2026-10-16.md` — приватный operational-артефакт, исключён из публичного зеркала)
- [Технический README пакета `tools/hh_retrieval`](../../../tools/hh_retrieval/README.md)
- [Инструкции безопасности рантайма `tools/hh_retrieval/AGENTS.md`](../../../tools/hh_retrieval/AGENTS.md)
