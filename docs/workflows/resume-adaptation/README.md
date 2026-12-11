# Адаптация резюме, семейства ADR-137 и сопроводительные письма

> Рабочий процесс подготовки достоверного резюме и индивидуального сопроводительного письма под конкретную вакансию без искажения фактов и без тихой мутации Master CV.

## Продуктовое назначение

На конкурентном IT-рынке одно универсальное резюме плохо попадает в разные сегменты (IT Project Management, B2B/HoReCa Implementation, Payments, CRM/Client Delivery, Service Delivery), а ручное переписывание резюме под каждую вакансию создаёт риск фактических расхождений и занимает слишком много времени.

Этот workflow решает задачу через **стабильные семантические семейства резюме (ADR-137)** и строгий конвейер подготовки писем:

- Вместо создания нового клона резюме под каждую вакансию используется пул из **8 проверенных, замороженных профильных резюме на HeadHunter**, каждое из которых точно соответствует Master CV и подтверждено по полному видимому тексту.
- Под каждую вакансию готовится **обязательное индивидуальное сопроводительное письмо**, которое опирается только на доказанные факты кандидата, проходит редакторскую проверку и утверждается пользователем.
- Любое несоответствие фактов, устаревшее описание вакансии или неполная проверка автоматически блокируют отправку (`HOLD`).

---

## Основные функции

### 1. Пул из 8/8 подтверждённых семейств резюме (ADR-137)
Все 8 семейств прошли live-проверку полного видимого соответствия Master V2 (`full-visible parity`) и имеют неизменяемые криптографические привязки (`fingerprint`, `full_visible_sha256`):

| Семейство (`inventory_id`) | Назначение / фокус |
|---|---|
| `it_project_manager` | Управление IT-проектами и поставкой (`it_project_delivery`) |
| `it_integrations` | IT-проекты и интеграции (подтверждено 2026-12-07, 8/8 complete) |
| `b2b_implementation` | B2B-внедрения и интеграции (`b2b_delivery_integrations`) |
| `crm_client_delivery` | CRM и клиентский delivery |
| `service_delivery` | Service Delivery Management |
| `horeca_implementation` | Внедрение IT-решений в HoReCa |
| `customer_delivery` | Customer Delivery / Enterprise Onboarding |
| `payment_implementation` | Платёжные интеграции и внедрения |

- Семейства **заморожены**: они не редактируются автоматически перед откликом и не требуют совпадения заголовка резюме с названием вакансии (в отличие от устаревшего legacy-режима strict fork).
- При отсутствии подтверждённой привязки семейства к вакансии срабатывает жёсткий `HOLD` — система никогда не «угадывает» резюме.
- Запрещена повторная отправка известного неканонического legacy-резюме (`sha256:4c308383…`).

### 2. Контракт достоверности фактов (Master V2 & FactRefs)
- Единственный источник правды о кандидате — Master Google Doc и [Шаблон реестра доказанных фактов (`templates/CANDIDATE_EVIDENCE_REGISTRY.example.md`)](../../../templates/CANDIDATE_EVIDENCE_REGISTRY.example.md).
- Запрещено придумывать компании, даты, должности, метрики или технологии; все утверждения в письмах и адаптированных материалах трассируются к `FactRefs`.
- Сохраняются ровно 5 исторических мест работы и точные факты опыта.

### 3. Обязательные сопроводительные письма и двойной контроль качества
По решению владельца (2026-10-08) индивидуальное сопроводительное письмо обязательно для **каждого нового отклика** (даже если форма HH помечает поле как необязательное; перевод одобренного письма в `N/A` запрещён).

Каждое новое письмо проходит последовательные гейты:
1. **Vacancy Core → Evidence Map → Domain Check → Negative Tests** (проверка реального совпадения, а не шаблона).
2. **Фильтр релевантности tech stack** (ремедиация 11.11.2026 — не перегружать письмо нерелевантным стеком).
3. **Форматный гейт (`COVER_FORMAT_*`):** отдельное приветствие `Здравствуйте!`, пустая строка, 2–4 коротких фактических абзаца (сильнейшее совпадение — в первом содержательном предложении), пустая строка, каноническая подпись.
4. **Редакторский гейт (`COVER_EDITORIAL_*`):** обязательный проход по методикам `redaktura` + `redpolitika` с сохранением явного `editorial_review` (`PASS`, точный `SHA256` текста, рецензент, timestamp).
5. **Точная привязка к форме (`BOUND_EXACT`):** письмо сохраняется в `Pipeline T`, привязывается к форме отклика и перечитывается перед отправкой.

### 4. Снимки и неизменяемость истории
- Каждая новая отправка обязана формировать полный видимый снимок резюме `resume-snapshot:v2`.
- Уже отправленные резюме, тексты в `Pipeline T` и записи в `ApplicationLog` **неизменяемы** (коррекции допускаются только добавлением новой строки с `supersedes_submission_id`).

---

## Техническое описание

### Пакет и ключевые модули (`tools/resume_adaptation/`)
- **Инвентарь семейств ADR-137:** [`issue144_family_inventory.py`](../../../tools/resume_adaptation/src/resume_adaptation/issue144_family_inventory.py) — реестр 8/8 криптографических привязок (без хранения сырых HH ID в Git).
- **Контракт Master CV:** `master_contract.py`, `issue130_master_projection.py`, `hh_strict_resume.py`.
- **Подготовка и pre-send гейты:**
  - `issue144_prepare_only.py` — оркестрация `PLAN_ONLY` / `PREPARE_ONLY`;
  - `cover_format_gate.py`, `cover_editorial_gate.py`, `cover_editorial_evidence.py` — проверка формата и редактуры писем;
  - `issue144_policy_guard.py`, `semantic_preflight.py`, `semantic_pool.py` — проверка политик и пула.
- **VPS-рантайм и отправка:**
  - `vps_application_runtime.py` — сборка доверенного VPS-рантайма (проверка контекста VPS, контрольной суммы установленного расширения, `BrowserNativeExactFetcher`, `BrowserNativeApplicationSurface`);
  - `semantic_p7_linux_consent.py` — механизм явного согласия на Linux с криптографической привязкой к allowlist и текстам писем;
  - `semantic_authorized_submit.py` — bounded-отправка с проверкой invalidation store и replay-защитой;
  - `vps_sheets_oauth_port.py` и `issue147_google_sheets_port.py` — работа с Google Sheets через локальный OAuth на VPS (без Windows DPAPI).

### Проверка пакета

```bash
cd tools/resume_adaptation
python -m compileall -q src tests scripts
python -m pytest -q
ruff check .
```

---

## Связанные канонические документы

- ADR-137: стабильные семантические семейства HH (`research/process/HH_RESUME_POOL_PRODUCT_DECISION_2026-10-08.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Application Pre-Send Gate (`research/process/APPLICATION_PRE_SEND_GATE.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Правила сопроводительных писем (`research/process/COVER_LETTER_RULES.md` — приватный operational-артефакт, исключён из публичного зеркала)
- Ремедиация релевантности tech stack (11.11.2026) (`research/process/COVER_LETTER_TECH_STACK_RELEVANCE_REMEDIATION_2026-11-11.md` — приватный operational-артефакт, исключён из публичного зеркала)
- [Шаблон реестра доказанных фактов (`templates/CANDIDATE_EVIDENCE_REGISTRY.example.md`)](../../../templates/CANDIDATE_EVIDENCE_REGISTRY.example.md)
- [Технический README пакета `tools/resume_adaptation`](../../../tools/resume_adaptation/README.md)
