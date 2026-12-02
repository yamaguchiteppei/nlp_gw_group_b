"""Conservative slide-role suggestions from visible page headings."""

import re
import unicodedata
from typing import Literal

SlideRole = Literal[
    "title", "overview", "background", "related_work", "objective",
    "method", "experiment", "result", "conclusion", "other",
]

_BOUNDARY = r"(?:$|[\s:：・（(])"
_ROLE_PREFIXES: tuple[tuple[SlideRole, str], ...] = (
    ("result", r"(?:実験結果|評価結果|分析結果|結果)"),
    ("background", r"(?:研究背景|背景|問題設定|課題設定)"),
    ("overview", r"(?:研究概要|概要|全体像)"),
    ("related_work", r"(?:関連研究|先行研究)"),
    ("objective", r"(?:研究目的|目的)"),
    ("method", r"(?:提案手法|提案|手法|モデル構成)"),
    ("experiment", r"(?:実験設定|実験方法|実験|評価方法|評価実験)"),
    ("conclusion", r"(?:まとめ|結論|今後の課題)"),
)


def infer_slide_role(heading: str, page_number: int) -> SlideRole | None:
    normalized = unicodedata.normalize("NFKC", heading).strip()
    normalized = re.sub(r"^[・●\s]+", "", normalized)
    if not normalized:
        return "title" if page_number == 1 else None

    for role, prefix in _ROLE_PREFIXES:
        if re.match(rf"^{prefix}{_BOUNDARY}", normalized):
            return role

    return "title" if page_number == 1 else None
