# Importing existing automations

```bash
hassembly import automations.yaml -o my-home
```

This writes `app.py` and a `home` package: `entities.py`, plus one Python file per automation. `--groups` sorts them into
folders by room, `--device-names` names devices (both take small JSON files), and `--directory automations/me` sets where
the generated filepaths point.

Before writing anything, the importer runs the generated code and compares the result with your YAML. Anything the typed
API cannot express exactly (blueprints, unusual triggers) is kept as `raw(...)` and listed. Templates become
[Python expressions](writing-automations.md#expressions-instead-of-templates); those with statements such as
`{% set %}` stay strings.

`hassembly diff automations.yaml` makes the same comparison at any time, against a file or a directory, and exits 1 on any
difference. The order of the automations themselves does not count. It is strict about
values, types, list order and the order of `variables`. It ignores mapping order elsewhere, and three renames that Home
Assistant itself makes on load: `platform` to `trigger`, `service` to `action`, and singular top-level keys to plural.
Templates count as equal if they parse to the same expression, so only spacing
and redundant parentheses inside the braces may differ; a span may be written `00:03:00` or `minutes: 3`. `diff` says how many differ like that. YAML comments and anchors are not preserved.
