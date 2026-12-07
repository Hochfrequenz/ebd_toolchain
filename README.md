# EBD Toolchain

[![License: GPL](https://img.shields.io/badge/License-GPL-yellow.svg)](LICENSE)
![Unittests status badge](https://github.com/Hochfrequenz/ebd_toolchain/workflows/Unittests/badge.svg)
![Coverage status badge](https://github.com/Hochfrequenz/ebd_toolchain/workflows/Coverage/badge.svg)
![Linting status badge](https://github.com/Hochfrequenz/ebd_toolchain/workflows/Linting/badge.svg)
![Black status badge](https://github.com/Hochfrequenz/ebd_toolchain/workflows/Formatting/badge.svg)

🇩🇪 Dieses Repository enthält ein Python-Script, welches die beiden Python-Pakete [ebdamame](https://github.com/Hochfrequenz/ebdamame) 🫛 und [rebdhuhn](https://github.com/Hochfrequenz/rebdhuhn) 🐓 kombiniert, um aus .docx-Dateien maschinenlesbare Tabellen zur Modellierung von [edi@energy](https://www.edi-energy.de) Entscheidungsbäumen (EBD) zu extrahieren und anschließend in Form [echter Graphen](https://github.com/Hochfrequenz/machine-readable_entscheidungsbaumdiagramme/) zu visualisieren.
Diese Entscheidungsbäume sind Teil eines regulatorischen Regelwerks für die deutsche Energiewirtschaft und kommen in der Eingangsprüfung der Marktkommunikation zum Einsatz.

🇺🇸 This repository provides a Python script combining the libraries [ebdamame](https://github.com/Hochfrequenz/ebdamame) and [rebdhuhn](https://github.com/Hochfrequenz/rebdhuhn) in order to render [edi@energy](https://www.edi-energy.de) _Entscheidungsbaumdiagramme_ (EBD) as both machine-readable tables as well as corresponding graphs in `.svg` and `.uml` format.

## How to use EBD Toolchain
You can either run the toolchain via Python (requires Docker AND Python to be installed on your machine).
Or you can run the entire toolchain in a docker container (requires only Docker).

### Option A: Via Python + Kroki in a Docker Container

#### Set up the local Python environment:
```bash
uv sync --locked
```
Further, make sure to have a local instance of [kroki](https://kroki.io) up and running via docker (localhost:8125) as described in the [rebdhuhn](https://github.com/Hochfrequenz/rebdhuhn) readme.
Run the `docker-desktop` app on your local maschine and start the local kroki container via
```bash
docker-compose up -d
```
#### Execute the EBD toolchain script:

Run `main.py` using your IDE or inside a terminal session via
```bash
python main.py
```
Keep following the on-screen prompts given by the terminal and provide

- the path of the directory containing the `.docx` edi@energy EBD file
- the path to the output directory
- the desired data formats `.json`, `.dot`, `.svg` or `.puml`.

Alternatively, the script can simply be executed using the single command

```bash
main.py -i <path to .doxc location> -o <output directory> -t json -t dot -t svg -t puml
```
where `-i`, `-o` and `-t` denote the input directory path, the output directory path and the supported data format, respectively.

Next to the per-EBD files, the `json` export type also writes:

- `index.json`: the catalog of all EBDs of the format version (code, name, chapter, section, role, Prüfidentifikatoren).
- `pruefi_to_keys.json`: Prüfidentifikator → the codes of all EBDs that use it (a Prüfidentifikator often belongs to
  several EBDs). `pruefi_to_key.json` is the older lookup with only one EBD (the lowest code) per Prüfidentifikator.
- `<EBD>.outcomes.json`: answers "which checks does a result code imply?" for the EBD (and which result codes remain
  reachable after each decision), as computed by `explain_outcomes` of [rebdhuhn](https://github.com/Hochfrequenz/rebdhuhn#explain-the-outcomes-which-checks-lead-to-a-result-code).
  EBDs without a table have no such file.
- `ebd_outcomes.schema.json`: the JSON Schema of all `<EBD>.outcomes.json` files (like `ebd.schema.json` for `<EBD>.json`).
- `export_report.json`: lists the EBDs of the document that could not be scraped, converted or rendered, at which stage and
  why (`issues`), and which of their files are consequently missing in the directory (`missing_files`). It tells a consumer
  "this EBD exists in the document but is not here" apart from "this EBD has no `.puml`". EBDs without a table are not
  issues; they legitimately have no `.outcomes.json`/`.puml`.
  `missing_files` lists everything that is absent for that EBD at the end of the run (not only the file of the failed
  stage); for a failed scrape it is unknown whether the EBD has a table, so a table is assumed. Messages are sanitised
  (paths and the kroki address become placeholders), so the report does not depend on the machine. `ebd_codes_in_document` lists every EBD of the document.
- `export_report.schema.json`: the JSON Schema of `export_report.json`.

### Option B: Docker only (no Python required)
In this repository:
1. create an `.env` file with a structure similar to [`env.example`](env.example).
2. set the environment variables to meaningful values.
3. Login to GitHub Container Registry (GHCR); Use a [Personal Access Token](https://github.com/settings/tokens/new) (PAT) to login that has access to this repository and at least `read:packages` scope
```bash
docker login ghcr.io -u YOUR_GITHUB_USERNAME
```
4. create a docker-compose.yml that looks like this:
https://github.com/Hochfrequenz/ebd_toolchain/blob/f71c4285f1d1515b36b604487da298708b8858fa/docker-compose.yaml#L1-L22

5. (Optional) To enrich EBD output with Prüfidentifikator links, set `GITHUB_TOKEN` (a token with read access to `Hochfrequenz/xml-migs-and-ahbs`) and `FORMAT_VERSION` (e.g. `FV2610`) in your `.env` file.
6. then run:
```bash
docker compose up --abort-on-container-exit
```

You can find a [Github Action with exactly this setup](https://github.com/Hochfrequenz/edi_energy_mirror/blob/master/.github/workflows/ebdamame_rebdhuhn.yml) our edi_energy_mirror where it's used to automatically scrape the latest `.docx` files and pushes the results to [machine-readable_entscheidungsbaumdiagramme](https://github.com/Hochfrequenz/machine-readable_entscheidungsbaumdiagramme/) which is then used by our frontend  [`entscheidungbaumdiagramm`](https://github.com/Hochfrequenz/entscheidungsbaumdiagramm/).

## How to use this Repository on Your Machine (for development)

This repository uses [uv](https://docs.astral.sh/uv/) to manage dependencies and dev tooling.

```bash
uv sync --locked --group dev
pre-commit install
```

This creates a `.venv` in the repository root; point your IDE's Python interpreter at
`.venv/bin/python` (PyCharm/VS Code). Run individual checks via `uv run --group <group> <tool>`,
e.g. `uv run --group tests pytest` or `uv run --group linting ruff check src/ebd_toolchain`.

### The `edi_energy_mirror` submodule

[`edi_energy_mirror`](https://github.com/Hochfrequenz/edi_energy_mirror) is **private**, so
`git submodule update --init` fails with `Repository not found` unless your GitHub account has read
access to it. You do not need it for most development: without the submodule the test that consumes
a real EBD document is skipped and the rest of the suite runs normally.

The other submodule, `machine-readable_entscheidungsbaumdiagramme`, is public and always available.

## Contribute

You are very welcome to contribute to this template repository by opening a pull request against the main branch, both here and in rebdhuhn and ebdamame.

## Related Tools and Context

This repository is part of the [Hochfrequenz Libraries and Tools for a truly digitized market communication](https://github.com/Hochfrequenz/digital_market_communication/).
