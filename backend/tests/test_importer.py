from pathlib import Path

import pytest

from app import importer

FIXTURE = Path(__file__).parent / "fixtures" / "sample.pdf"


def test_import_rejects_excessive_page_count(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(importer, "MAX_PAGES", 1)

    with pytest.raises(importer.ImportFailure, match="1ページ以下"):
        importer.extract_pages(FIXTURE, "pdf", tmp_path)


def test_import_rejects_excessive_preview_bytes(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(importer, "MAX_PREVIEW_BYTES", 1)

    with pytest.raises(importer.ImportFailure, match="合計サイズ"):
        importer.extract_pages(FIXTURE, "pdf", tmp_path)


def test_cover_heading_prefers_large_title_over_earlier_date(monkeypatch) -> None:
    xml = """<html><body><doc><page>
      <block yMin="10"><line yMin="10" yMax="20"><word>2025/11/26</word></line></block>
      <block yMin="70">
        <line yMin="70" yMax="100"><word>Research</word><word>Title</word></line>
        <line yMin="105" yMax="135"><word>Second</word><word>Line</word></line>
      </block>
    </page></doc></body></html>"""
    monkeypatch.setattr(importer, "run_command", lambda *_args: xml)

    assert importer.extract_cover_heading(FIXTURE) == "Research Title Second Line"


def test_creator_candidate_uses_labeled_cover_then_filename() -> None:
    assert importer.extract_creator_from_cover("発表者：前川 大輔\n") == "前川 大輔"
    filename_creator = importer.extract_creator_from_filename(
        "20251126（前川大輔）.pdf"
    )
    assert filename_creator == "前川大輔"
    assert importer.extract_creator_from_filename("result（final）.pdf") is None
