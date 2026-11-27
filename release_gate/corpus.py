"""回放语料：每条请求带分组与质量判定所需的期望关键词。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CorpusItem:
    req_id: str
    group: str          # a / b 两个流量分组
    prompt: str
    expected_keyword: str


_PROMPTS = [
    ("账单查询", "您可在账单中心查看近12个月的账单明细"),
    ("发票申请", "电子发票将在1个工作日内发送至预留邮箱"),
    ("退款进度", "退款将在3个工作日内原路退回支付账户"),
    ("账户冻结", "账户冻结需本人实名验证后由客服解除"),
    ("密码重置", "可通过绑定手机验证码完成密码重置"),
    ("套餐变更", "套餐变更次月生效且当月不退差价"),
    ("实名认证", "实名认证需上传身份证并完成人脸核验"),
    ("积分兑换", "积分兑换成功后实物礼品7个工作日内发出"),
    ("国际漫游", "国际漫游需先在账户设置中开通对应地区"),
    ("携号转网", "携号转网需账户无在网协议且无欠费"),
    ("通话详单", "通话详单保留最近6个月可随时导出"),
    ("副卡办理", "副卡共享主卡套餐且最多办理两张"),
]


def _build() -> list[CorpusItem]:
    items: list[CorpusItem] = []
    for i, (topic, keyword) in enumerate(_PROMPTS):
        for group in ("a", "b"):
            items.append(
                CorpusItem(
                    req_id=f"c-{i:03d}-{group}",
                    group=group,
                    prompt=f"{topic}：请说明{topic}的处理规则（分组{group}）",
                    expected_keyword=keyword,
                )
            )
    return items


CORPUS: list[CorpusItem] = _build()
BY_ID: dict[str, CorpusItem] = {it.req_id: it for it in CORPUS}
GROUPS: tuple[str, ...] = ("a", "b")


def good_answer(item: CorpusItem) -> str:
    return f"{item.expected_keyword}。如仍有疑问可继续描述具体情况。"


DEGRADED_ANSWER = "通用兜底回复：系统繁忙，请稍后重试或联系人工客服处理。"
