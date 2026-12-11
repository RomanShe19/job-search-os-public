# Job Search OS (`job-search-os-public`)

> Публичное инженерное зеркало **Job Search OS** — операционной системы для системного поиска работы в IT: формализованный отбор вакансий, управляемая воронка в Google Sheets, автоматизированный сбор из ключевых источников и безопасная подготовка/отправка откликов без автоотклика.
>
> **Примечание о приватности:** это очищенный open-source срез (код, браузерное расширение, CLI, документация воркфлоу, шаблоны и ~3 000+ тестов на синтетических фикстурах). Личные данные (ПД), реальные ID Google Docs/Sheets, разборы интервью, история откликов и приватные операционные журналы намеренно исключены. Конфигурацию под свой профиль см. в [PROJECT_CONTEXT.example.md](PROJECT_CONTEXT.example.md) и [templates/CANDIDATE_EVIDENCE_REGISTRY.example.md](templates/CANDIDATE_EVIDENCE_REGISTRY.example.md). Лицензия: [MIT](LICENSE).

---

## Продуктовое описание

### Зачем нужен этот проект
Поиск работы на жёстком рынке работодателя быстро превращается в хаос: сотни однотипных карточек, устаревшие вакансии, субъективные решения «откликаться или нет», разрозненные версии резюме и отсутствие понимания реальных конверсий.

**Job Search OS** переводит поиск работы в управляемую воронку:
- **Цифры вместо настроения:** каждый этап (`READY → отклики → ответы → HR → нанимающий менеджер → финалы → офферы`) фиксируется и измеряется.
- **Чёткий фокус (Search Scope):** настраиваемые IT-треки (в примере — **Project Management**, **Delivery Management**, **Implementation Management**), география/формат, жёсткие исключения нерелевантных ролей и настраиваемый зарплатный фильтр (если зарплата указана).
- **Разделение поиска и отклика:** сырой поиск (discovery) не попадает напрямую в очередь откликов — каждая вакансия проходит проверку объективных блокеров (`Eligibility`) и соответствия опыту (`Fit`).
- **Нулевой автоотклик и 100% достоверность фактов:** ни один отклик не уходит без явного подтверждения пользователя; все резюме и письма строятся строго на доказанных фактах Master CV.

### Текущий статус системы
- **Фаза 1 (`HH Four-Action` на Linux VPS):** `PRODUCT_COMPLETE` — все 4 действия работают сквозным конвейером на VPS; подтверждены **8/8** замороженных семейств резюме ADR-137.
- **Фаза 2 (`JobSync`, Telegram, LinkedIn):** работает read-only центр управления `./jobsync-vps`, 8 адаптеров корпоративных порталов/Хабр Карьеры, мониторинг Telegram-каналов и LinkedIn workflow (поиск + очередь черновиков аутрича).
- **Списанные источники (`RETIRED`, 2026-12-03):** `Setka` и `GetMatch` выведены из эксплуатации (сохранены только исторические evidence).

---

## Карта рабочих процессов (Workflows)

Каждый рабочий процесс подробно описан в отдельном `README.md` (продуктовое назначение, функции, команды и техническая архитектура):

| Workflow | Назначение | Точка входа / код | Подробный README |
|---|---|---|---|
| **HH Four-Action конвейер** | Основной канал (P0): 36-раздельный сбор HH, квалификация `MVP-B`/`MVP-C`, подготовка `PREPARE_ONLY`, таргетный JD-diff и авторизованная отправка `SUBMIT_AUTHORIZED` | `./hh-vps`, `tools/hh_retrieval/` | [docs/workflows/hh-four-action/README.md](docs/workflows/hh-four-action/README.md) |
| **Адаптация резюме и письма (ADR-137)** | Пул из 8/8 замороженных семейств резюме HH, Master V2 FactRefs, обязательные индивидуальные письма (`redaktura` + `redpolitika`), `resume-snapshot:v2` | `tools/resume_adaptation/` | [docs/workflows/resume-adaptation/README.md](docs/workflows/resume-adaptation/README.md) |
| **JobSync: корпоративные порталы и центр управления** | Единый read-only статус всех каналов на VPS и мониторинг 8 порталов (Avito, Сбер, Яндекс, VK, YADRO, Контур, Т-Банк, Хабр Карьера) | `./jobsync-vps`, `tools/jobsync_quality/` | [docs/workflows/jobsync-corporate-portals/README.md](docs/workflows/jobsync-corporate-portals/README.md) |
| **Мониторинг Telegram-каналов** | Публичный read-only сбор свежих вакансий из 17 курируемых IT-каналов (core/test/optional) с фильтрацией и дедупликацией против `Pipeline` | `./jobsync-vps telegram-sweep` | [docs/workflows/telegram-sourcing/README.md](docs/workflows/telegram-sourcing/README.md) |
| **LinkedIn: вакансии, сеть и аутрич** | Guest-поиск вакансий, проверка правил аутрича, генерация очереди черновиков для Tier 1–1B, Connection Pool и Post-Rejection Networking | `./jobsync-vps linkedin-*`, `research/linkedin/` | [docs/workflows/linkedin/README.md](docs/workflows/linkedin/README.md) |
| **Sourcing v2.1 и воронка Google Sheets** | Search Scope, двухэтапная квалификация `Eligibility → Fit`, ведение live-очереди `Pipeline`, append-only `ApplicationLog` и дашбордов | `PROJECT_CONTEXT.md`, `research/SOURCING_GATES.md` | [docs/workflows/sourcing-and-pipeline/README.md](docs/workflows/sourcing-and-pipeline/README.md) |
| **Подготовка к интервью и разборы** | Карта рисков по вакансии, Answer Packs, locked live-answer protocol (в т. ч. для AI-скринингов) и фиксация `USER-CONFIRMED` фактов | `research/interviews/` | [docs/workflows/interviews/README.md](docs/workflows/interviews/README.md) |
| **CI, тестирование и верификация** | Регрессионные тесты трёх пакетов, `ruff`/`compileall`, семантические evals (`hh-mvpb`, `hh-mvpc`), GitHub Actions и локальный VPS gate | `.github/workflows/`, `tests/` | [docs/workflows/ci-and-verification/README.md](docs/workflows/ci-and-verification/README.md) |

---

## Техническое описание

### Общая архитектура

```text
Источники вакансий
├── HeadHunter (P0) ──► Chromium :91 + Phase15 Native Capture (HARD LOCK) ──► tools/hh_retrieval
├── Корп. порталы Tier 1–1B + Хабр (P0) ──► публичные GET/JSON/RSS адаптеры ─┐
├── Telegram-каналы (P0) ──► публичный парсер t.me/s/ ───────────────────────┼─► tools/jobsync_quality
└── LinkedIn (P1) ──► публичный guest-поиск + очередь черновиков ────────────┘
                                        │
                                        ▼
                  Квалификация (fast-path → MVP-B v5 → MVP-C + FactRefs)
                                        │
                                        ▼
             Подготовка отклика (tools/resume_adaptation: 8/8 ADR-137 + письма)
                                        │
                                        ▼
        Явное согласие пользователя (LinuxSendConsent) → Отправка → snapshot:v2
                                        │
                                        ▼
        Google Sheets (VPS OAuth + write→read-back): ApplicationLog & Pipeline
```

### Разделение source of truth
- **GitHub (этот репозиторий):** стратегия (`PROJECT_CONTEXT.md`), канонические контракты (`research/process/INDEX.md`), код автоматизации (`tools/`), шаблоны, evals и санитизированные acceptance-снимки.
- **Google Sheets:** единственное хранилище живого состояния воронки (`Pipeline`), неизменяемой истории отправок (`ApplicationLog`), дневного фокуса (`00 Сегодня`), аналитики (`03 Дашборд`) и networking-активностей (`02 Активности`).
- **Локальное хранилище VPS (`default_state_root()`):** приватное runtime-состояние вне Git (SQLite ground truth, durable invalidation store, кеш семантической оценки, локальные артефакты проходов и OAuth-токены).

### Структура репозитория

```text
job-search-os/
├── README.md                  # Этот файл — продуктовый и технический обзор проекта
├── PROJECT_CONTEXT.md         # Стратегия, Search Scope v1.1, фильтры и KPI
├── AGENTS.md                  # Корневой роутер и инварианты для AI-агентов
├── hh-vps                     # Linux VPS CLI для HH Four-Action конвейера
├── jobsync-vps                # Linux VPS CLI для центра управления, порталов, Telegram и LinkedIn
├── hh.ps1 / jobsync.ps1       # Исторические Windows PowerShell обёртки
├── docs/
│   ├── workflows/             # Подробные README по каждому workflow проекта
│   └── superpowers/           # Архитектурные спецификации и планы
├── research/
│   ├── process/               # Канонические контракты процессов (см. INDEX.md)
│   ├── interviews/            # Подготовка к собеседованиям и разборы интервью
│   ├── linkedin/              # Операционный модуль LinkedIn
│   ├── evals/                 # Эталонные eval-наборы (hh-mvpb, hh-mvpc)
│   ├── SOURCE_REGISTRY.md     # Реестр и приоритеты источников вакансий
│   ├── SOURCING_GATES.md      # Обязательные гейты sourcing v2.1
│   └── CANDIDATE_EVIDENCE_REGISTRY.md  # Доказанные факты кандидата (Master CV)
├── tools/
│   ├── hh_retrieval/          # Пакет HH-сбора, квалификации, Action 3 и расширение Phase15
│   ├── resume_adaptation/     # Пакет ADR-137, гейтов писем, VPS-отправки и Google Sheets OAuth
│   └── jobsync_quality/       # Пакет центра управления, 8 порталов, Telegram, LinkedIn и оффлайн-гейтов
└── .github/workflows/         # Активные GitHub Actions workflows
```

### Ключевые инженерные и безопасностные инварианты
1. **HH Transport HARD LOCK:** работа с HeadHunter идёт **только** через авторизованный Chromium + расширение `Phase15 Native Capture`. Прямой `api.hh.ru`/`curl`/`requests`, WebDriver/CDP, обход CAPTCHA и прокси-ротация запрещены.
2. **Fail-closed по умолчанию:** любая CAPTCHA, `401`/`429`, authwall, рассинхрон схемы, повреждённый `invalidation store` или неуверенность парсера останавливают выполнение (`STOPPED_SAFE` / `HOLD`), а не подменяются догадками.
3. **Нет автоотклика:** отправка на HH возможна только через `Action 4` по явному allowlist с криптографической привязкой согласия (`LinuxSendConsent`); JobSync, Telegram и LinkedIn работают строго в режиме `read-only` / `PREPARE_ONLY`.
4. **Неизменяемость истории и `write → read-back`:** отправленные письма и записи `ApplicationLog` не перезаписываются; любая запись в Google Sheets подтверждается обратным чтением.
5. **Чистота GitHub:** в репозитории никогда не хранятся cookies, токены, заголовки авторизации, сырой авторизованный HTML и локальные базы данных.

---

## Быстрый старт (Linux VPS)

```bash
# Проверить состояние HH-рантайма, расширения и invalidation store
./hh-vps status --json

# Получить единую сводку по всем каналам (HH, корп. порталы, Telegram, LinkedIn, Pipeline)
./jobsync-vps status --json

# Посмотреть план сбора по корпоративным порталам (0 сетевых запросов)
./jobsync-vps sweep-plan --json

# Запустить smoke-сбор по Telegram (сухой прогон)
./jobsync-vps telegram-sweep --dry-run --json

# Сгенерировать очередь черновиков LinkedIn-аутрича для Tier 1–1B
./jobsync-vps linkedin-draft-queue --live-pipeline --tiers tier1-1b --markdown
```

### Проверка и тесты (Development Verification)

```bash
# Прогон тестов и линтера для каждого пакета
(cd tools/hh_retrieval && python -m compileall -q src tests scripts && python -m pytest -q && ruff check .)
(cd tools/resume_adaptation && python -m compileall -q src tests scripts && python -m pytest -q && ruff check .)
(cd tools/jobsync_quality && python -m compileall -q jobsync_quality tests && python -m pytest -q && ruff check .)
```

---

## Основные точки входа в документацию

- [Шаблон стратегии и Search Scope (`PROJECT_CONTEXT.example.md`)](PROJECT_CONTEXT.example.md)
- [Шаблон реестра фактов кандидата (`templates/CANDIDATE_EVIDENCE_REGISTRY.example.md`)](templates/CANDIDATE_EVIDENCE_REGISTRY.example.md)
- [Канонический шаблон сопроводительного письма (`templates/COVER_LETTER.md`)](templates/COVER_LETTER.md)
- [HH Four-Action конвейер (`docs/workflows/hh-four-action/README.md`)](docs/workflows/hh-four-action/README.md)
- [Адаптация резюме и письма ADR-137 (`docs/workflows/resume-adaptation/README.md`)](docs/workflows/resume-adaptation/README.md)
- [JobSync и центр управления (`docs/workflows/jobsync-corporate-portals/README.md`)](docs/workflows/jobsync-corporate-portals/README.md)
- [CI, тестирование и верификация (`docs/workflows/ci-and-verification/README.md`)](docs/workflows/ci-and-verification/README.md)
- [Лицензия MIT (`LICENSE`)](LICENSE)
