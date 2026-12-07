"""
A small click-based script to extract all EBDs from a given .docx file (available at edi-energy.de).
For each EBD it writes (depending on the chosen export types) ``<EBD>.json``, ``.dot``, ``.svg`` and ``.puml``.
With ``json`` it additionally writes ``<EBD>.outcomes.json`` (only for EBDs with a table) and the discovery files
``index.json``, ``pruefi_to_key.json``, ``pruefi_to_keys.json``, ``ebd.schema.json``, ``ebd_outcomes.schema.json`` and
``export_report.json`` (+ ``export_report.schema.json``), which lists the EBDs/files that are missing and why.
"""

# invoke like this:
# main.py -i unittests/test_data/ebd20230619_v33.docx
#  -o ../machine-readable_entscheidungsbaumdiagramme/FV2304
#  -t json -t dot -t svg -t puml
#
# or
#
# main.py -i unittests/test_data/ebd20230629_v34.docx
#  -o ../machine-readable_entscheidungsbaumdiagramme/FV2310
#  -t json -t dot -t svg -t puml
#
# or
# install this package using `pip install .`
# or `git+https://$github_username:$gh_personal_token@github.com/Hochfrequenz/ebd_toolchain.git@$v1.2.3`
#
# and then call
# scrape_and_graph -i unittests/test_data/ebd20230629_v34.docx
#  -o ../machine-readable_entscheidungsbaumdiagramme/FV2310
#  -t json -t dot -t svg -t puml
# where scrape_and_graph is just a placeholder/link to the main.py file as defined in the pyproject.toml scripts section

import json
import logging
import re
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

import click
from ebdamame import (
    EbdNoTableSection,
    EbdTableNotConvertibleError,
    TableNotFoundError,
    get_all_ebd_keys,
    get_ebd_docx_tables,
    get_ebd_explanation,
)
from ebdamame.docxtableconverter import DocxTableConverter
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from rebdhuhn import EbdOutcomes, explain_outcomes
from rebdhuhn.graph_conversion import convert_table_to_graph
from rebdhuhn.graphviz import convert_dot_to_svg_kroki, convert_graph_to_dot
from rebdhuhn.kroki import DotToSvgConverter, Kroki, KrokiDotBadRequestError, KrokiPlantUmlBadRequestError
from rebdhuhn.models.ebd_graph import EbdGraph
from rebdhuhn.models.ebd_table import EbdPruefidentifikator, EbdTable, EbdTableMetaData
from rebdhuhn.models.errors import GraphConversionError, PlantumlConversionError, SvgConversionError
from rebdhuhn.plantuml import convert_graph_to_plantuml

from ebd_toolchain.ahb_pruefi import download_ahb_db, get_ebd_to_pruefis_mapping
from ebd_toolchain.discovery import (
    EbdExportIssue,
    EbdExportReport,
    EbdExportSeverity,
    EbdExportStage,
    EbdIndex,
    EbdIndexEntry,
    PruefiToKey,
    PruefiToKeys,
)

_logger = logging.getLogger(__name__)

_MAX_ISSUE_MESSAGE_LENGTH = 500


class ErrorCategory(Enum):
    """Categories for classifying errors by pipeline stage and severity."""

    # Errors (critical - affect primary outputs)
    SCRAPING = "ERROR:scraping"
    GRAPH_CONVERSION = "ERROR:graph_conversion"
    SVG_EXPORT = "ERROR:svg_export"
    # Warnings (non-critical - only affect secondary outputs)
    PUML_EXPORT = "WARNING:puml_export"
    OUTCOMES_EXPORT = "WARNING:outcomes_export"
    EXPLANATION = "WARNING:explanation"


# How an ErrorCategory shows up in export_report.json. The order of this mapping is the order in which the stages run
# and also the order of the issues of one EBD in the report. Every ErrorCategory must be listed (there is a test).
_ISSUE_CLASSIFICATION: dict[ErrorCategory, tuple[EbdExportStage, EbdExportSeverity]] = {
    ErrorCategory.SCRAPING: ("scraping", "error"),
    ErrorCategory.EXPLANATION: ("explanation", "warning"),
    ErrorCategory.GRAPH_CONVERSION: ("graph_conversion", "error"),
    ErrorCategory.OUTCOMES_EXPORT: ("outcomes_export", "warning"),
    ErrorCategory.PUML_EXPORT: ("puml_export", "warning"),
    ErrorCategory.SVG_EXPORT: ("svg_export", "error"),
}


# pylint:disable=too-few-public-methods
class Settings(BaseSettings):
    """settings loaded from environment variable/.env file"""

    kroki_port: int = Field(alias="KROKI_PORT")
    kroki_host: str = Field(alias="KROKI_HOST")
    github_token: str | None = Field(
        default=None,
        alias="GITHUB_TOKEN",
        description="GitHub token to download AHB DB from Hochfrequenz/xml-migs-and-ahbs releases",
    )
    format_version: str | None = Field(default=None, alias="FORMAT_VERSION")
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("github_token", "format_version", mode="before")
    @classmethod
    def empty_str_to_none(cls, v: object) -> object:
        """Treat empty strings from .env files as None."""
        if v == "":
            return None
        return v


def _dump_puml(puml_path: Path, ebd_graph: EbdGraph) -> None:
    plantuml_code = convert_graph_to_plantuml(ebd_graph)
    with open(puml_path, "w+", encoding="utf-8") as uml_file:
        uml_file.write(plantuml_code)


def _dump_outcomes(outcomes_path: Path, ebd_graph: EbdGraph) -> None:
    """write which steps a result code implies (see rebdhuhn's ``explain_outcomes``) as JSON"""
    _write_json_text(outcomes_path, explain_outcomes(ebd_graph).model_dump_json(indent=2))


def _pruefi_to_keys(index: EbdIndex) -> dict[str, list[str]]:
    """Prüfidentifikator -> the codes of all EBDs that use it; sorted by Prüfidentifikator, the codes sorted, too"""
    ebd_codes_by_pruefi: dict[str, set[str]] = {}
    for entry in index.root:
        for pruefi in entry.pruefidentifikatoren:
            ebd_codes_by_pruefi.setdefault(pruefi, set()).add(entry.ebd_code)
    return {pruefi: sorted(ebd_codes) for pruefi, ebd_codes in sorted(ebd_codes_by_pruefi.items())}


def _pruefi_to_key(pruefi_to_keys: dict[str, list[str]]) -> dict[str, str]:
    """Prüfidentifikator -> the lowest code of the EBDs that use it (the lists of ``_pruefi_to_keys`` are sorted)"""
    return {pruefi: ebd_codes[0] for pruefi, ebd_codes in pruefi_to_keys.items()}


def _outcomes_schema_text() -> str:
    """the JSON Schema of the ``<ebd_code>.outcomes.json`` files (content of ``ebd_outcomes.schema.json``)"""
    return json.dumps(EbdOutcomes.model_json_schema(mode="serialization"), indent=2, sort_keys=True)


def _export_report_schema_text() -> str:
    """the JSON Schema of ``export_report.json`` (content of ``export_report.schema.json``)"""
    return json.dumps(EbdExportReport.model_json_schema(mode="serialization"), indent=2, sort_keys=True)


def _expected_files(ebd_code: str, export_types: Sequence[str], has_table: bool) -> list[str]:
    """
    The files that the requested export types should yield for an EBD (in a fixed order).
    EBDs without a table legitimately have neither an outcomes nor a puml file.
    """
    expected: list[str] = []
    if "json" in export_types:
        expected.append(f"{ebd_code}.json")
        if has_table:
            expected.append(f"{ebd_code}.outcomes.json")
    if "dot" in export_types:
        expected.append(f"{ebd_code}.dot")
    if "svg" in export_types:
        expected.append(f"{ebd_code}.svg")
    if "puml" in export_types and has_table:
        expected.append(f"{ebd_code}.puml")
    return expected


_NOT_PART_OF_A_NAME = r"(?![\w\-]|\.\w)"  # what must not follow a replaced path (a sentence's final dot may)


def _path_pattern(path: Path, token: str) -> list[tuple[re.Pattern[str], str]]:
    """patterns that replace a path (absolute and as given) by the token"""
    patterns: list[tuple[re.Pattern[str], str]] = []
    for form in dict.fromkeys([str(path.absolute()), str(path)]):  # longest first, no duplicates
        if Path(form).is_absolute():
            patterns.append((re.compile(re.escape(form) + _NOT_PART_OF_A_NAME), token))
        elif path.suffix or len(path.parts) > 1:
            patterns.append((re.compile(r"(?<![\w./-])" + re.escape(form) + _NOT_PART_OF_A_NAME), token))
        elif form.strip("."):  # a bare relative name like "output" is only a path if something follows it
            patterns.append((re.compile(r"(?<![\w./-])" + re.escape(form) + r"(?=/)"), token))
        # else: "." or "..": too ambiguous (they are part of "./x" and "../x"), leave them alone
    return patterns


def _issue_message(  # pylint:disable=too-many-arguments,too-many-positional-arguments
    error: Exception, output_path: Path, input_path: Path, kroki_host: str, kroki_port: int
) -> str:
    """
    The exception text as it can be published: free of the environment it was produced in (paths, kroki address,
    object addresses), as it must not differ between machines. A single line of at most 500 characters.
    """
    text = str(error)
    # kroki's bad request errors embed the whole diagram source behind the response body
    diagram_source = error.dot_code if isinstance(error, KrokiDotBadRequestError) else None
    if isinstance(error, KrokiPlantUmlBadRequestError):
        diagram_source = error.plant_uml_code
    if diagram_source and diagram_source in text:
        text = text[: text.index(diagram_source)].rstrip(" /")
    host_and_port = f"{kroki_host}:{kroki_port}"
    replacements = [
        *_path_pattern(output_path, "<output>"),
        *_path_pattern(input_path, "<input>"),
        # messages may quote just the file name of the document
        *(
            [(re.compile(r"(?<![\w./-])" + re.escape(input_path.name) + _NOT_PART_OF_A_NAME), "<input>")]
            if input_path.suffix
            else []
        ),
        (re.compile(rf"(?:https?://)?{re.escape(host_and_port)}(?!\d)"), "<kroki>"),
        (re.compile(rf"host=['\"]{re.escape(kroki_host)}['\"], port={kroki_port}(?!\d)"), "<kroki>"),
        (re.compile(r" at 0x[0-9a-fA-F]+"), ""),
        # any other absolute path with at least two segments
        (re.compile(r"(?<![\w/])/[\w.\-]+(?:/[\w.\-]+)+/?"), "<path>"),
    ]
    for pattern, replacement in replacements:
        text = pattern.sub(replacement, text)
    text = " ".join(text.split()) or type(error).__name__
    if len(text) > _MAX_ISSUE_MESSAGE_LENGTH:
        text = text[: _MAX_ISSUE_MESSAGE_LENGTH - 1] + "…"
    return text


@dataclass(frozen=True)
class _RecordedIssue:
    """
    What the report needs to know about a handled error, as plain data.
    Deliberately not the exception: it would keep its traceback, and thereby the local variables of all frames
    (docx tables, graphs, dot code), alive until the end of the run.
    """

    ebd_code: str
    ebd_name: str | None
    category: ErrorCategory
    error_type: str
    message: str  # already sanitised, see ``_issue_message``


def _record_issue(  # pylint:disable=too-many-arguments,too-many-positional-arguments
    error: Exception,
    ebd_code: str,
    ebd_name: str | None,
    category: ErrorCategory,
    *,
    output_path: Path,
    input_path: Path,
    kroki_host: str,
    kroki_port: int,
) -> _RecordedIssue:
    """extracts the plain data from the error; this is the last place that looks at the exception object"""
    return _RecordedIssue(
        ebd_code=ebd_code,
        ebd_name=ebd_name,
        category=category,
        error_type=type(error).__name__,
        message=_issue_message(error, output_path, input_path, kroki_host, kroki_port),
    )


def _build_export_report(
    ebd_codes_in_document: Iterable[str],
    recorded_issues: Iterable[_RecordedIssue],
    output_path: Path,
    export_types: Sequence[str],
    ebds_without_table: AbstractSet[str],
) -> EbdExportReport:
    """
    Turns the issues recorded during the run into the report.
    ``missing_files`` is what is really absent in the output directory (of the files the export types ask for),
    not a guess based on the stage; so the claim holds even if e.g. only the dot but not the svg got written.
    """
    category_order = list(_ISSUE_CLASSIFICATION)
    issues: list[EbdExportIssue] = []
    for recorded in sorted(recorded_issues, key=lambda issue: (issue.ebd_code, category_order.index(issue.category))):
        stage, severity = _ISSUE_CLASSIFICATION[recorded.category]
        expected = _expected_files(recorded.ebd_code, export_types, recorded.ebd_code not in ebds_without_table)
        issues.append(
            EbdExportIssue(
                ebd_code=recorded.ebd_code,
                ebd_name=recorded.ebd_name,
                stage=stage,
                severity=severity,
                error_type=recorded.error_type,
                message=recorded.message,
                missing_files=[name for name in expected if not (output_path / name).exists()],
            )
        )
    return EbdExportReport(ebd_codes_in_document=sorted(ebd_codes_in_document), issues=issues)


def _dump_dot(dot_path: Path, ebd_graph: EbdGraph) -> None:
    dot_code = convert_graph_to_dot(ebd_graph, ebd_link_template="?ebd={ebd_code}")
    # the ?ebd=... relative link should work on ebd.hochfrequenz.app... hopefully
    # my expectation is, that this link target simply replaces the set query parameter
    with open(dot_path, "w+", encoding="utf-8") as uml_file:
        uml_file.write(dot_code)


def _dump_svg(svg_path: Path, ebd_graph: EbdGraph, converter: DotToSvgConverter) -> None:
    dot_code = convert_graph_to_dot(ebd_graph, ebd_link_template="?ebd={ebd_code}")
    svg_code = convert_dot_to_svg_kroki(
        dot_code,
        converter,
        release_info=ebd_graph.metadata.release_information,
        pruefidentifikatoren=ebd_graph.metadata.pruefidentifikatoren,
    )
    with open(svg_path, "w+", encoding="utf-8") as svg_file:
        svg_file.write(svg_code)


def _dump_json(json_path: Path, ebd_table: EbdTable | EbdTableMetaData) -> None:
    with open(json_path, "w+", encoding="utf-8") as json_file:
        json.dump(ebd_table.model_dump(mode="json"), json_file, ensure_ascii=False, indent=2, sort_keys=True)


def _write_json_text(json_path: Path, json_text: str) -> None:
    """write a pre-serialised JSON string (e.g. from a pydantic ``model_dump_json``) plus a newline"""
    with open(json_path, "w+", encoding="utf-8") as json_file:
        json_file.write(json_text)
        json_file.write("\n")


@click.command()
@click.option(
    "-i",
    "--input_path",
    type=click.Path(exists=True, dir_okay=False, file_okay=True, path_type=Path),
    prompt="Input DOCX File",
    help="Path of a .docx file from which the EBDs shall be extracted",
)
@click.option(
    "-o",
    "--output_path",
    type=click.Path(exists=False, dir_okay=True, file_okay=False, path_type=Path),
    default="output",
    prompt="Output directory",
    help="Define the path where you want to save the generated files",
)
@click.option(
    "-t",
    "--export_types",
    type=click.Choice(["puml", "dot", "json", "svg"], case_sensitive=False),
    multiple=True,
    help="Choose which file you'd like to create. 'json' also writes the outcomes and discovery files.",
)
def main(input_path: Path, output_path: Path, export_types: list[Literal["puml", "dot", "json", "svg"]]) -> None:
    """
    A program to get a machine-readable version of the AHBs docx files published by edi@energy.
    """
    _main(input_path, output_path, export_types)


# pylint:disable=too-many-locals, too-many-branches, too-many-statements,
def _main(input_path: Path, output_path: Path, export_types: list[Literal["puml", "dot", "json", "svg"]]) -> None:
    """same as main but without the click decorators"""
    settings = Settings()  # type: ignore[call-arg]
    # read settings from environment variable/.env file
    kroki_client = Kroki(kroki_host=f"http://{settings.kroki_host}:{settings.kroki_port}")

    # Load EBD-to-Pruefidentifikator mapping from AHB database (if available)
    ebd_to_pruefis: dict[str, list[EbdPruefidentifikator]] = {}
    if settings.github_token:
        click.secho("Downloading AHB database from xml-migs-and-ahbs...", fg="cyan")
        db_path = download_ahb_db(settings.github_token)
        click.secho(f"Loading EBD-to-Prüfi mapping from {db_path} (format_version={settings.format_version})")
        ebd_to_pruefis = get_ebd_to_pruefis_mapping(db_path, format_version=settings.format_version)
        click.secho(f"Loaded Prüfi mapping for {len(ebd_to_pruefis)} EBDs", fg="green")
    if output_path.exists() and output_path.is_dir():
        click.secho(f"The output directory '{output_path}' exists already. Will remove its content.", fg="yellow")
        for item in output_path.iterdir():
            if item.is_file():
                item.unlink()
    output_path.mkdir(parents=True, exist_ok=True)
    click.secho(f"Created a new directory at {output_path}", fg="green")
    all_ebd_keys = get_all_ebd_keys(input_path)
    error_sources: dict[str, list[str]] = {}
    # one discovery entry per successfully-scraped EBD; written out (as index.json / pruefi_to_key(s).json)
    # after the loop, but only when JSON export is requested -- these artifacts describe/point to the
    # <ebd_code>.json files, so they are meaningless without them. Lets AI/programmatic consumers map a
    # natural-language question or Prüfidentifikator -> ebd_code -> file without crawling the directory.
    index_entries: list[EbdIndexEntry] = []

    # plain data (no exception objects, see _RecordedIssue) about every handled error, in the order of occurrence;
    # becomes export_report.json once the files on disk are known; only recorded if the report will be written
    recorded_issues: list[_RecordedIssue] = []
    # EBDs without a table legitimately have neither .outcomes.json nor .puml
    ebds_without_table: set[str] = set()

    def handle_known_error(error: Exception, ebd_key: str, category: ErrorCategory, ebd_name: str | None) -> None:
        if "json" in export_types:  # the report is only written with the json export
            recorded_issues.append(
                _record_issue(
                    error,
                    ebd_key,
                    ebd_name,
                    category,
                    output_path=output_path,
                    input_path=input_path,
                    kroki_host=settings.kroki_host,
                    kroki_port=settings.kroki_port,
                )
            )
        color = "yellow" if category.value.startswith("WARNING") else "red"
        click.secho(f"{category.value}: {ebd_key}: {error}", fg=color)
        error_type_name = type(error).__name__
        key = f"[{category.value}] {error_type_name}"
        if key not in error_sources:
            error_sources[key] = []
        error_sources[key].append(ebd_key)

    for ebd_key, (ebd_title, ebd_kapitel) in all_ebd_keys.items():
        # for ebd_key, (ebd_title, ebd_kapitel) in {"E_0267": all_ebd_keys["E_0267"]}.items():
        click.secho(f"Processing EBD {ebd_kapitel} '{ebd_key}' ({ebd_title})")
        try:
            docx_tables = get_ebd_docx_tables(docx_file_path=input_path, ebd_key=ebd_key)
        except TableNotFoundError as table_not_found_error:
            handle_known_error(table_not_found_error, ebd_key, ErrorCategory.SCRAPING, ebd_title)
            continue
        except EbdTableNotConvertibleError as not_convertible_error:
            handle_known_error(not_convertible_error, ebd_key, ErrorCategory.SCRAPING, ebd_title)
            continue
        assert ebd_kapitel is not None
        ebd_name = ebd_kapitel.subsection_title or ebd_title
        try:
            if isinstance(docx_tables, EbdNoTableSection):
                ebds_without_table.add(ebd_key)  # known now; stays true even if building the table below fails
                ebd_meta_data = EbdTableMetaData(
                    ebd_code=ebd_key,
                    ebd_name=ebd_name,
                    chapter=ebd_kapitel.chapter_title,  # type: ignore[arg-type]
                    section=f"{ebd_kapitel.chapter}.{ebd_kapitel.section}.{ebd_kapitel.subsection}: {ebd_kapitel.section_title}",  # noqa: E501
                    role="N/A",
                    remark=docx_tables.remark,  # pylint:disable=no-member
                )
                ebd_table = EbdTable(metadata=ebd_meta_data, rows=[])

            else:
                converter = DocxTableConverter(
                    docx_tables,
                    ebd_key=ebd_key,
                    ebd_name=ebd_name,
                    chapter=ebd_kapitel.chapter_title,  # type: ignore[arg-type]
                    section=f"{ebd_kapitel.chapter}.{ebd_kapitel.section}.{ebd_kapitel.subsection}: {ebd_kapitel.section_title}",  # noqa: E501
                )
                ebd_table = converter.convert_docx_tables_to_ebd_table()
            ebd_table.metadata.pruefidentifikatoren = ebd_to_pruefis.get(ebd_key)
            if not any(ebd_table.rows):  # the run itself skips outcomes and puml for these, so the report must too
                ebds_without_table.add(ebd_key)
        except Exception as scraping_error:  # pylint:disable=broad-except
            handle_known_error(scraping_error, ebd_key, ErrorCategory.SCRAPING, ebd_name)
            continue
        try:  # a failing explanation must never fail or alter the table conversion
            ebd_table.metadata.explanation = get_ebd_explanation(docx_file_path=input_path, ebd_key=ebd_key)
        except Exception as explanation_error:  # pylint:disable=broad-exception-caught
            handle_known_error(explanation_error, ebd_key, ErrorCategory.EXPLANATION, ebd_name)
        _md = ebd_table.metadata
        index_entries.append(
            EbdIndexEntry(
                ebd_code=_md.ebd_code,
                ebd_name=_md.ebd_name,
                chapter=_md.chapter,
                section=_md.section,
                role=_md.role,
                pruefidentifikatoren=[p.pruefidentifikator for p in (_md.pruefidentifikatoren or [])],
            )
        )
        if "json" in export_types:
            json_path = output_path / Path(f"{ebd_key}.json")
            _dump_json(json_path, ebd_table)
            click.secho(f"💾 Successfully exported '{ebd_key}.json' to {json_path.absolute()}")
        try:
            ebd_graph = convert_table_to_graph(ebd_table)
        except GraphConversionError as graph_error:
            handle_known_error(graph_error, ebd_key, ErrorCategory.GRAPH_CONVERSION, ebd_name)
            continue
        except Exception as unknown_error:  # pylint:disable=broad-except
            handle_known_error(unknown_error, ebd_key, ErrorCategory.GRAPH_CONVERSION, ebd_name)
            continue
        if "json" in export_types and any(ebd_table.rows):
            # EBDs without a table have nothing to explain, hence no outcomes file for them
            try:
                outcomes_path = output_path / Path(f"{ebd_key}.outcomes.json")
                _dump_outcomes(outcomes_path, ebd_graph)
                click.secho(f"💾 Successfully exported '{ebd_key}.outcomes.json' to {outcomes_path.absolute()}")
            except Exception as outcomes_error:  # pylint:disable=broad-exception-caught
                handle_known_error(outcomes_error, ebd_key, ErrorCategory.OUTCOMES_EXPORT, ebd_name)
        if "puml" in export_types:
            if not any(ebd_table.rows):
                click.secho(f"EBD {ebd_key} has no ebd table; Skip puml creation!", fg="yellow")
            else:
                try:
                    puml_path = output_path / Path(f"{ebd_key}.puml")
                    _dump_puml(puml_path, ebd_graph)
                    click.secho(f"💾 Successfully exported '{ebd_key}.puml' to {puml_path.absolute()}")
                except PlantumlConversionError as puml_error:
                    handle_known_error(puml_error, ebd_key, ErrorCategory.PUML_EXPORT, ebd_name)
                except (AssertionError, Exception) as general_error:  # pylint:disable=broad-exception-caught
                    handle_known_error(general_error, ebd_key, ErrorCategory.PUML_EXPORT, ebd_name)

        try:
            if "dot" in export_types:
                dot_path = output_path / Path(f"{ebd_key}.dot")
                _dump_dot(dot_path, ebd_graph)
                click.secho(f"💾 Successfully exported '{ebd_key}.dot' to {dot_path.absolute()}")
            if "svg" in export_types:
                svg_path = output_path / Path(f"{ebd_key}.svg")
                _dump_svg(svg_path, ebd_graph, kroki_client)
                click.secho(f"💾 Successfully exported '{ebd_key}.svg' to {svg_path.absolute()}")
        except SvgConversionError as svg_error:
            handle_known_error(svg_error, ebd_key, ErrorCategory.SVG_EXPORT, ebd_name)
        except (AssertionError, Exception) as general_error:  # pylint:disable=broad-exception-caught
            # both the SVG and dot path require graphviz to work, hence the common error handling block
            handle_known_error(general_error, ebd_key, ErrorCategory.SVG_EXPORT, ebd_name)
    # --- discovery artifacts for AI/programmatic consumers (see machine-readable_… repo llms.txt) ---
    # Only emitted alongside JSON export: they describe/point to the <ebd_code>.json files.
    if "json" in export_types:
        # index.json: a JSON array of entries {ebd_code, ebd_name, chapter, section, role, pruefis},
        # sorted by ebd_code, for natural-language -> key resolution.
        index = EbdIndex(sorted(index_entries, key=lambda entry: entry.ebd_code))
        _write_json_text(output_path / "index.json", index.model_dump_json(indent=2))
        # The Prüfidentifikator lookups, since users quote Prüfidentifikatoren from AHBs/EDIFACT.
        # A Prüfidentifikator often belongs to several EBDs (FV2610: 55003 -> E_0622, E_0623, E_0624):
        # pruefi_to_keys.json lists all of them, pruefi_to_key.json (older, kept for existing consumers) only the
        # first (lowest ebd_code).
        pruefi_to_keys = _pruefi_to_keys(index)
        ambiguous = {pruefi: ebd_codes for pruefi, ebd_codes in pruefi_to_keys.items() if len(ebd_codes) > 1}
        if ambiguous:
            click.secho(
                f"⚠️ {len(ambiguous)} Prüfidentifikator(en) belong to multiple EBDs "
                f"(pruefi_to_key.json keeps only the first, pruefi_to_keys.json lists all): {ambiguous}",
                fg="yellow",
            )
        _write_json_text(output_path / "pruefi_to_keys.json", PruefiToKeys(pruefi_to_keys).model_dump_json(indent=2))
        _write_json_text(
            output_path / "pruefi_to_key.json", PruefiToKey(_pruefi_to_key(pruefi_to_keys)).model_dump_json(indent=2)
        )
        # ebd.schema.json: the JSON Schema of the <ebd_code>.json files, so consumers can reason over them.
        schema_text = json.dumps(EbdTable.model_json_schema(), indent=2, sort_keys=True)
        _write_json_text(output_path / "ebd.schema.json", schema_text)
        # ebd_outcomes.schema.json: the JSON Schema of the <ebd_code>.outcomes.json files.
        _write_json_text(output_path / "ebd_outcomes.schema.json", _outcomes_schema_text())
        # export_report.json: what is missing in this directory (compared to the document) and why.
        # Built last, because it checks which of the expected files actually exist.
        export_report = _build_export_report(
            all_ebd_keys.keys(), recorded_issues, output_path, export_types, ebds_without_table
        )
        _write_json_text(output_path / "export_report.json", export_report.model_dump_json(indent=2))
        _write_json_text(output_path / "export_report.schema.json", _export_report_schema_text())
        click.secho(
            f"💾 Wrote index.json ({len(index.root)} EBDs), "
            f"pruefi_to_key.json and pruefi_to_keys.json ({len(pruefi_to_keys)} Prüfis), "
            "ebd.schema.json, ebd_outcomes.schema.json, "
            f"export_report.json ({len(export_report.issues)} issues) and export_report.schema.json",
            fg="green",
        )

    # Sort: ERRORs first, then WARNINGs
    sorted_errors = dict(sorted(error_sources.items(), key=lambda x: (x[0].startswith("[WARNING"), x[0])))
    click.secho(json.dumps(sorted_errors, indent=4))
    click.secho("🏁Finished")


if __name__ == "__main__":
    # the parameter arguments gets provided over the CLI
    main()  # pylint:disable=no-value-for-parameter
    # ⚠️ If you rename main(), you also need to refer to the new function in the pyproject.toml project.scripts section
