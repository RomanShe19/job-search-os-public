# CI, тестирование и контроль качества (Engineering & Verification)

> Технический контур верификации Job Search OS: регрессионные наборы тестов, линтинг, семантические evals, GitHub Actions workflows и правила санитизации репозитория.

## Продуктовое назначение

Поскольку Job Search OS работает с реальными карьерными платформами (HeadHunter, корпоративные сайты, LinkedIn, Telegram) и живой базой откликов в Google Sheets, любая регрессия в парсере, фильтре, транспортном lock или pre-send гейтах может привести к потере вакансий, искажению воронки или нежелательному действию.

Этот workflow обеспечивает:
- **Доказуемую надёжность изменений** до их попадания в `main` и боевую эксплуатацию на VPS;
- **Автоматическую проверку инвариантов безопасности** (fail-closed, запрет автоотклика, изоляция `hh.ru`, запрет секретов и сырого HTML в Git);
- **Проверку качества LLM-квалификации** на эталонных санитизированных eval-наборах (`hh-mvpb`, `hh-mvpc`).

---

## Основные функции

### 1. Регрессионные тесты трёх Python-пакетов и расширения
- **`tools/hh_retrieval`** — модульные и интеграционные тесты транспорта, 36-раздельной матрицы, `MVP-B`/`MVP-C`, кеша, Action 3 JD-diff / invalidation store и repo-harness инвариантов (`test_hh_repo_harness.py`).
- **`tools/resume_adaptation`** — тесты контракта Master CV, 8/8 семейств ADR-137, форматного и редакторского гейтов писем, `LinuxSendConsent`, `PREPARE_ONLY` и `SUBMIT_AUTHORIZED`.
- **`tools/jobsync_quality`** — тесты оффлайн-контрактов (`owner_manifest.json`, `STALE_GOLD`), адаптеров 8 порталов, зарплатного фильтра, Telegram-монитора, LinkedIn-аутрича и `vps_control_surface`.
- **Браузерное расширение (`phase15_native`)** — Node-тесты логики захвата и изоляции вкладок.

### 2. Статический анализ и компиляция
- `python -m compileall -q` — проверка синтаксиса без `SyntaxWarning`.
- `ruff check .` — проверка стиля, импортов и типовых дефектов по всем пакетам.

### 3. Семантические evals
- `research/evals/hh-mvpb/README.md` *(приватный operational-артефакт, исключён из публичного зеркала)* — эталонная проверка качества лёгкой квалификации `MVP-B`.
- `research/evals/hh-mvpc/` — проверка глубокой квалификации по полному описанию вакансии `MVP-C`.

### 4. GitHub Actions Workflows (`.github/workflows/`)
В репозитории настроены 4 активных workflow-файла (устаревшие перенесены в `.github/workflows-archive/`):

| Файл workflow | Назначение |
|---|---|
| [`hh-retrieval-phase0.yml`](../../../.github/workflows/hh-retrieval-phase0.yml) | Автоматическая сборка, `pytest`, `compileall` и `ruff` для `hh_retrieval` (только на синтетических/санитизированных данных) |
| [`hh-operator-mvpc.yml`](../../../.github/workflows/hh-operator-mvpc.yml) | Проверка конвейера верификации `MVP-C` на санитизированных фикстурах |
| [`hh-phase15-live-self-hosted.yml`](../../../.github/workflows/hh-phase15-live-self-hosted.yml) | Ручной/self-hosted запуск live-проверок расширения Phase15 |
| [`linux-regression-manual.yml`](../../../.github/workflows/linux-regression-manual.yml) | Ручной прогон кросс-пакетной Linux-регрессии |

---

## Техническое описание

### Канонический локальный gate на Linux VPS
При ограничениях квоты hosted GitHub Actions канонической проверкой перед приёмкой является **exact-head локальный прогон** на целевом коммите (недоступный hosted CI никогда не считается `PASS`):

```bash
# 1. hh_retrieval
cd tools/hh_retrieval
python -m compileall -q src tests scripts
python -m pytest -q
ruff check .

# 2. resume_adaptation
cd ../resume_adaptation
python -m compileall -q src tests scripts
python -m pytest -q
ruff check .

# 3. jobsync_quality
cd ../jobsync_quality
python -m compileall -q jobsync_quality tests
python -m pytest -q
ruff check .
```

### Политика санитизации и безопасности CI
- В GitHub и CI **строго запрещено** хранить или передавать: cookies, cURL/session-материалы, заголовки авторизации, сырой авторизованный HTML, DPAPI-хранилища, локальные SQLite-базы и массовые тексты полных JD.
- Для автоматических тестов используются только фикстуры классов `SYNTHETIC` и `SANITIZED_PUBLIC`.
- Docs-only изменения проходят облегчённую проверку по политике из `research/SOURCING_GATES.md` *(приватный operational-артефакт, исключён из публичного зеркала)*.

---

## Связанные канонические документы

- Корневой роутер и Definition of Done (`AGENTS.md`) *(приватный operational-артефакт, исключён из публичного зеркала)*
- Аудит гигиены репозитория и архива (`research/process/REPO_HYGIENE_AUDIT_2026-12-04.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Eval-контракт `hh-mvpb` (`research/evals/hh-mvpb/README.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Архив старых CI-workflows (`github/workflows-archive/README.md` — приватный operational-артефакт, исключён из публичного зеркала)
