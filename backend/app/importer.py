from __future__ import annotations

import re
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path


class ImportFailure(Exception):
    pass


MAX_PAGES = 100
MAX_PREVIEW_BYTES = 150 * 1024 * 1024


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    heading: str
    summary: str
    image_path: Path


def run_command(args: list[str], error_message: str, timeout: int = 120) -> str:
    try:
        result = subprocess.run(
            args,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ImportFailure(error_message) from exc
    return result.stdout


def extract_cover_heading(pdf_path: Path) -> str:
    """Use the largest text block on the first PDF page as a title candidate."""
    xml = run_command(
        ["pdftotext", "-f", "1", "-l", "1", "-bbox-layout", str(pdf_path), "-"],
        "表紙の見出しを取得できませんでした",
    )
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ""

    candidates: list[tuple[float, float, str]] = []
    for block in root.findall(".//{*}block"):
        lines = block.findall("{*}line")
        if not lines:
            continue
        text = " ".join(
            " ".join(word.text or "" for word in line.findall("{*}word"))
            for line in lines
        ).strip()
        if not text:
            continue
        heights = [
            float(line.attrib["yMax"]) - float(line.attrib["yMin"])
            for line in lines
        ]
        candidates.append((max(heights), -float(block.attrib["yMin"]), text))

    return max(candidates, default=(0, 0, ""))[2][:200]


def extract_creator_from_cover(text: str) -> str | None:
    match = re.search(r"(?:発表者|作成者)\s*[：:]\s*([^\n]+)", text)
    if match is None:
        return None
    candidate = match.group(1).strip()
    return candidate[:80] if candidate else None


def extract_creator_from_filename(filename: str) -> str | None:
    for candidate in reversed(re.findall(r"[（(]([^()（）]+)[）)]", filename)):
        candidate = candidate.strip()
        if re.fullmatch(r"[\u3040-\u30ff\u3400-\u9fff\s・]{2,30}", candidate):
            return candidate
    return None


def extract_pages(
    source_path: Path, source_format: str, workspace: Path
) -> tuple[list[ExtractedPage], str, str | None]:
    pdf_path = source_path
    if source_format == "pptx":
        profile = (workspace / "libreoffice-profile").as_uri()
        run_command(
            [
                "soffice",
                f"-env:UserInstallation={profile}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(workspace),
                str(source_path),
            ],
            "PPTXをPDFに変換できませんでした",
        )
        pdf_path = workspace / f"{source_path.stem}.pdf"
        if not pdf_path.is_file():
            raise ImportFailure("PPTXをPDFに変換できませんでした")
    elif source_format != "pdf":
        raise ImportFailure("対応していないファイル形式です")

    info = run_command(
        ["pdfinfo", str(pdf_path)], "PDFのページ数を取得できませんでした"
    )
    match = re.search(r"^Pages:\s+(\d+)\s*$", info, re.MULTILINE)
    if match is None or int(match.group(1)) < 1:
        raise ImportFailure("PDFにページがありません")
    page_count = int(match.group(1))
    if page_count > MAX_PAGES:
        raise ImportFailure(f"資料は{MAX_PAGES}ページ以下にしてください")

    text = run_command(
        ["pdftotext", "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
        "PDFからテキストを取得できませんでした",
    )
    preview_paths: dict[int, Path] = {}
    preview_bytes = 0
    for page_number in range(1, page_count + 1):
        preview_prefix = workspace / f"preview-{page_number}"
        run_command(
            [
                "pdftoppm", "-f", str(page_number), "-l", str(page_number),
                "-singlefile", "-png", "-scale-to", "1600",
                str(pdf_path), str(preview_prefix),
            ],
            "PDFのプレビュー画像を生成できませんでした",
            timeout=30,
        )
        image_path = preview_prefix.with_suffix(".png")
        if not image_path.is_file():
            raise ImportFailure("プレビュー画像を生成できませんでした")
        preview_bytes += image_path.stat().st_size
        if preview_bytes > MAX_PREVIEW_BYTES:
            raise ImportFailure("プレビュー画像の合計サイズが上限を超えました")
        preview_paths[page_number] = image_path

    text_pages = text.split("\f")
    pages = []
    for page_number in range(1, page_count + 1):
        lines = [
            line.strip()
            for line in text_pages[page_number - 1].splitlines()
            if line.strip()
        ]
        pages.append(
            ExtractedPage(
                page_number=page_number,
                heading=lines[0][:120] if lines else "",
                summary=" ".join(lines[1:])[:300],
                image_path=preview_paths[page_number],
            )
        )
    try:
        cover_heading = extract_cover_heading(pdf_path)
    except ImportFailure:
        cover_heading = ""
    return pages, cover_heading, extract_creator_from_cover(text_pages[0])
