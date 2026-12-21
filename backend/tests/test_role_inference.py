import pytest

from app.role_inference import infer_slide_role


@pytest.mark.parametrize(
    ("heading", "page_number", "expected"),
    [
        ("2025/11/26", 1, "title"),
        ("概要：研究の全体像", 2, "overview"),
        ("背景：テキスト平易化の評価", 3, "background"),
        ("提案手法", 4, "method"),
        ("実験設定", 5, "experiment"),
        ("実験結果：精度比較", 6, "result"),
        ("まとめ", 7, "conclusion"),
        ("背景知識を用いたモデル", 8, None),
        ("JUDGEBERT", 9, None),
    ],
)
def test_infer_slide_role_from_explicit_headings(
    heading: str, page_number: int, expected: str | None
) -> None:
    assert infer_slide_role(heading, page_number) == expected
