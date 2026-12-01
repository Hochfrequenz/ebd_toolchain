"""
tests for the Prüfidentifikator lookups ``pruefi_to_key.json`` (one EBD) and ``pruefi_to_keys.json`` (all EBDs)
"""

import json
from pathlib import Path
from typing import Literal

from ebd_toolchain.discovery import EbdIndex, EbdIndexEntry, PruefiToKeys
from ebd_toolchain.main import _main, _pruefi_to_key, _pruefi_to_keys


def _entry(ebd_code: str, pruefis: list[str]) -> EbdIndexEntry:
    return EbdIndexEntry(
        ebd_code=ebd_code, ebd_name=ebd_code, chapter="c", section="s", role="r", pruefidentifikatoren=pruefis
    )


def test_all_ebds_of_a_pruefidentifikator_are_listed() -> None:
    # as in FV2610: 55003 belongs to E_0622, E_0623 and E_0624
    index = EbdIndex(
        [
            _entry("E_0624", ["55003"]),
            _entry("E_0622", ["55003", "55001"]),
            _entry("E_0623", ["55003"]),
            _entry("E_0003", []),
        ]
    )
    assert _pruefi_to_keys(index) == {"55001": ["E_0622"], "55003": ["E_0622", "E_0623", "E_0624"]}
    assert list(_pruefi_to_keys(index)) == ["55001", "55003"]  # sorted by Prüfidentifikator


def test_an_ebd_is_listed_once_per_pruefidentifikator() -> None:
    index = EbdIndex([_entry("E_0622", ["55003", "55003"])])
    assert _pruefi_to_keys(index) == {"55003": ["E_0622"]}


def test_single_lookup_keeps_the_lowest_ebd_code_and_the_order() -> None:
    """pruefi_to_key.json must not change for existing consumers: one EBD per Prüfidentifikator, the lowest code"""
    index = EbdIndex([_entry("E_0624", ["55003"]), _entry("E_0622", ["55003", "55001"]), _entry("E_0623", ["55003"])])
    single = _pruefi_to_key(_pruefi_to_keys(index))
    assert single == {"55001": "E_0622", "55003": "E_0622"}
    assert list(single) == ["55001", "55003"]


def test_main_writes_both_lookups(patched_scraping: Path) -> None:
    export_types: list[Literal["puml", "dot", "json", "svg"]] = ["json"]
    _main(Path("unused.docx"), patched_scraping, export_types)
    # the stubbed scraping has no AHB database, hence no Prüfidentifikatoren: both files exist and are empty
    assert json.loads((patched_scraping / "pruefi_to_key.json").read_text(encoding="utf-8")) == {}
    all_keys = PruefiToKeys.model_validate_json((patched_scraping / "pruefi_to_keys.json").read_text(encoding="utf-8"))
    assert all_keys.root == {}


def test_main_without_json_writes_no_lookups(patched_scraping: Path) -> None:
    export_types: list[Literal["puml", "dot", "json", "svg"]] = ["dot"]
    _main(Path("unused.docx"), patched_scraping, export_types)
    assert not (patched_scraping / "pruefi_to_key.json").exists()
    assert not (patched_scraping / "pruefi_to_keys.json").exists()
