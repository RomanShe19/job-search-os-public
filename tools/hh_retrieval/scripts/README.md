# HH retrieval/operator scripts

MVP-B helper:

```powershell
.\tools\hh_retrieval\scripts\mvpb-export-pipeline-snapshot.ps1 -InputCsv C:\path\Pipeline.csv
```

Он принимает пользовательский CSV export Pipeline и создаёт узкий local-only snapshot для duplicate/history. Скрипт не подключается к Google Sheets, не хранит OAuth credentials и не пишет обратно в Pipeline.
