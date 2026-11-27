"""质量判定：以语料期望关键词做包含匹配（本地“裁判模型”）。"""
from __future__ import annotations

from .corpus import BY_ID, CorpusItem


def judge(req_id: str, text: str | None) -> int:
    """返回 1/0；未知 req_id 或空回答记 0。"""
    item: CorpusItem | None = BY_ID.get(req_id)
    if item is None or not text:
        return 0
    return 1 if item.expected_keyword in text else 0
