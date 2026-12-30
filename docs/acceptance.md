# Functional acceptance

[Русская версия](acceptance-ru.md)

The [inventory](../tests/acceptance.json) links user actions and expected results
to specific pytest nodes. The full source suite runs applicable nodes during
ordinary discovery. Run in the [locked development environment](development.md).

```bash
python -m pytest -q --acceptance --acceptance-profile=source --acceptance-report=ci-reports/acceptance-focused
python tools/validate.py --reports ci-reports
python tools/release_install.py dist --reports ci-reports
```

Open the matching `acceptance-*.html` for the offline checklist or read the JSON
for structured results. The source report accompanies JUnit and coverage. The
installed report identifies the wheel or sdist by SHA-256. The existing
Workbench jobs record their candidate and installation profile independently.
Manual and deferred cases are listed separately in the source checklist.

A required failure, skip or missing action fails its existing gate. A missing
report or an unwritable report directory leaves the original test exit status
and other artifacts intact. A focused scope lists cases outside it as SKIP.
Required cases in that scope must finish successfully.

To focus on one action, append `--acceptance-case=ID` to the first command.
A clean core installation can select `--acceptance-profile=core`. The
`--acceptance-interface=workbench` option lets an installed Workbench run
require its inventory nodes while keeping other selected pytest tests.

To add a case, record a stable ID, interface, required profile, user actions,
inputs, observable result and exact node IDs in the inventory. Check the node
IDs with `python -m pytest --collect-only -q`. Reuse tests that already prove
the result. Run both focused acceptance and the regular suite. A real terminal
or remote session belongs in the manual list until it has actual evidence.
