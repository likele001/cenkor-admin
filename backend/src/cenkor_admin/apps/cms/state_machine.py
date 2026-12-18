"""条目发布状态机（P1-1 收口）。

## 物化状态（落库在 ``cms_entries.status``）

- ``draft`` 草稿
- ``pending_review`` 待审核
- ``approved`` 审核通过、等待定时发布（排期在未来）
- ``published`` 已上线
- ``rejected`` 被驳回（可修改后重新送审）
- ``archived`` 已归档/下线（调度到期或手动下线，可重新送审）

## 推导态（不入库，按时间窗口/删除态判定，见 ``readback.classify_entry``）

- ``future`` 定时发布未到点；``expired`` 已过期；``deleted`` 软删除。
  这些不参与状态迁移校验。

## 合法迁移边

集中在这一张表里判断，避免各端点各自硬编码状态元组、出现绕过审核的直跳：

- 草稿 / 驳回 / 归档 / 已通过 → 待审核（提交或撤回重提）
- 待审核 → 已通过 / 已上线 / 已驳回
- 已通过 → 已上线（调度器到点发布）
- 已上线 → 已归档（调度到期下线）/ 草稿（手动下线回草稿）

不变量：

- 未登记的状态字符串一律视为非法；
- 不允许跨级直跳（如 ``draft → published``），必须走审核链路；
- 状态机只回答「能不能迁」，不负责写库、不记审核日志，由调用方落库。
"""

from __future__ import annotations

DRAFT = "draft"
PENDING_REVIEW = "pending_review"
APPROVED = "approved"
PUBLISHED = "published"
REJECTED = "rejected"
ARCHIVED = "archived"

#: 物化状态集合；创建条目时允许落库的状态也以此为界。
ENTRY_STATES = frozenset(
    {DRAFT, PENDING_REVIEW, APPROVED, PUBLISHED, REJECTED, ARCHIVED}
)

_TRANSITIONS: dict[str, frozenset[str]] = {
    DRAFT: frozenset({PENDING_REVIEW}),
    REJECTED: frozenset({PENDING_REVIEW}),
    ARCHIVED: frozenset({PENDING_REVIEW}),
    APPROVED: frozenset({PENDING_REVIEW, PUBLISHED}),
    PENDING_REVIEW: frozenset({APPROVED, PUBLISHED, REJECTED}),
    PUBLISHED: frozenset({ARCHIVED, DRAFT}),
}

#: 视为「可重新送审」的状态（提交审核端点的前置态）。
REVIEWABLE_FROM = frozenset({DRAFT, REJECTED, ARCHIVED, APPROVED})


def is_valid_state(state: str | None) -> bool:
    """状态字符串是否在登记的物化状态集合内。"""
    return state in ENTRY_STATES


def can_transition(from_state: str | None, to_state: str | None) -> bool:
    """能否从 ``from_state`` 迁移到 ``to_state``。自环（同态保存）不算迁移。"""
    if not is_valid_state(from_state) or not is_valid_state(to_state):
        return False
    if from_state == to_state:
        return True
    return to_state in _TRANSITIONS.get(from_state, frozenset())


class InvalidTransitionError(ValueError):
    """非法状态迁移；调用方据此返回 400，且不得写库。"""

    def __init__(self, from_state: str | None, to_state: str | None) -> None:
        self.from_state = from_state
        self.to_state = to_state
        super().__init__(f"不允许从 {from_state!r} 迁移到 {to_state!r}")


def ensure_transition(from_state: str | None, to_state: str | None) -> None:
    """校验迁移合法性，非法时抛 :class:`InvalidTransitionError`。"""
    if not can_transition(from_state, to_state):
        raise InvalidTransitionError(from_state, to_state)
