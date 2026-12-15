"""规则分类器 stub：只做关键词归类，结构必须与将来真实分类一致。"""

from __future__ import annotations

CLASSIFIER_NAME = "rules"

QUALITY_KEYWORDS = (
    "破损",
    "破洞",
    "坏了",
    "坏",
    "开线",
    "掉色",
    "色差",
    "起球",
    "变形",
    "发霉",
    "霉味",
    "异味",
    "变质",
    "过期",
    "漏",
    "次品",
    "质量",
    "太小",
    "不合身",
    "broken",
    "damaged",
    "defect",
    "leak",
    "torn",
    "faded",
    "smell",
    "quality",
)

LOGISTICS_KEYWORDS = (
    "物流",
    "快递",
    "慢",
    "延迟",
    "未收到",
    "没收到",
    "丢件",
    "少发",
    "错发",
    "发货",
    "shipping",
    "delivery",
    "delay",
    "late",
    "lost",
    "tracking",
)


def classify_text(text: str | None) -> str:
    """返回 QUALITY / LOGISTICS / UNKNOWN。LLM 分类上线后签名保持不变。"""
    if not text:
        return "UNKNOWN"
    body = text.lower()
    if any(word in body for word in QUALITY_KEYWORDS):
        return "QUALITY"
    if any(word in body for word in LOGISTICS_KEYWORDS):
        return "LOGISTICS"
    return "UNKNOWN"
