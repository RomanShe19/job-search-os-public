# HH qualification local config

`qualification.example.json` — только пример структуры MVP-B configuration.

Боевой `config.json`, Pipeline snapshot, profile context и provider adapter/credentials должны находиться **вне репозитория**, по умолчанию под `%LOCALAPPDATA%\JobSearchOS\hh_qualification\`.

Не коммитить сюда:

- реальный Pipeline snapshot;
- master/profile text пользователя;
- API keys/tokens/provider credentials;
- CandidateBatch/runtime artifacts;
- HH session/cookies/DPAPI/SQLite/full-JD evidence.
