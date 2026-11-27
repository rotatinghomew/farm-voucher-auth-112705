"""核销服务的核心领域模型。

角色分工（与 feeds/README 的约定一致）：

* 登记机构保留 owner 与原始登记号、凭据代次的对应关系；
* 网点只持有本站的 local_ref，看不到 owner，也看不到其他网点的记录；
* 清算方通过 settlement_ref（资格 id）执行共同限额，但清算视图不输出 owner。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Decision(str, Enum):
    """清算方对一笔柜台请求的判定。"""

    ACCEPTED = "accepted"
    DENIED = "denied"


class TxnState(str, Enum):
    """一笔交易（柜台预留）在清算方处的生命周期状态。"""

    OPEN = "open"                # 预留仍在占用份额，最终去向未明
    SETTLED = "settled"          # 已按实际交货数量结算
    CLOSED_NOT_DELIVERED = "closed_not_delivered"  # 柜台确认未交货
    CLOSE_REQUESTED = "close_requested"            # 仅收到撤销申请，尚未结清
    DENIED = "denied"            # 预留未被受理，不占用任何份额


class DenyReason(str, Enum):
    NO_TERM = "no_active_merchant_term"
    CREDENTIAL_REPLACED = "credential_replaced"
    CREDENTIAL_STOPPED = "credential_stopped"
    ENTITLEMENT_WITHDRAWN = "entitlement_withdrawn"
    UNKNOWN_PRESENTATION = "unknown_presentation"
    PRODUCT_MISMATCH = "presentation_product_mismatch"
    INSUFFICIENT_SHARE = "insufficient_available_share"
    NO_OPEN_RESERVE = "no_open_reserve"
    QUANTITY_EXCEEDS_RESERVE = "quantity_exceeds_reserve"
    RETURN_EXCEEDS_SETTLED = "return_exceeds_settled"


@dataclass
class CredentialGeneration:
    """同一资格的一个凭据代次。"""

    credential: str
    issued: int
    stopped_at: Optional[int] = None          # effect_at（停用/补发/撤项）
    stop_change: Optional[str] = None


@dataclass
class EntitlementLedger:
    """清算方按资格 id 维护的分品类份额账（品类之间各自独立）。"""

    id: str
    owner: str
    season: str
    product: str
    ceiling: int
    generations: dict[str, CredentialGeneration] = field(default_factory=dict)
    reserved: int = 0                  # 尚未结清的预留占用
    settled_gross: int = 0             # 已结算的实际交货总量
    returned: int = 0                  # 已受理的部分退货总量
    withdrawn_at: Optional[int] = None
    withdraw_change: Optional[str] = None

    @property
    def net_settled(self) -> int:
        """实际结算净额：交货确认减去已受理退货。"""
        return self.settled_gross - self.returned

    @property
    def available(self) -> int:
        """当前可预留份额；撤项后额度归零，冲销不会重新放开品类。"""
        if self.withdrawn_at is not None:
            return 0
        return self.ceiling - self.net_settled - self.reserved


@dataclass
class TxnRecord:
    """一笔柜台交易在清算方的完整记录。"""

    transaction: str
    site: str
    proof: str
    local_ref: str
    entitlement_id: str
    credential: str
    product: str
    season: str
    reserve_qty: Optional[int] = None
    reserve_occurred: Optional[int] = None
    state: TxnState = TxnState.DENIED
    decided_quantity: int = 0             # 最终结算数量（交货-退货）
    delivered_qty: int = 0
    returned_qty: int = 0
    deny_reason: Optional[str] = None
    events: list[str] = field(default_factory=list)      # counter event id 顺序
    close_request_event: Optional[str] = None


@dataclass
class Presentation:
    id: str
    credential: str
    site: str
    transaction: str
    local_ref: str
    settlement_ref: str
    proof_time: int


@dataclass
class MerchantTerm:
    id: str
    site: str
    season: str
    product: str
    operator: str
    active_to: int


@dataclass
class EventDecision:
    """单条柜台事件的处理结论，用于审计轨迹。"""

    event_id: str
    kind: str
    transaction: str
    site: str
    occurred: int
    received: int
    decision: Decision
    reason: Optional[str] = None
    detail: str = ""


@dataclass
class Snapshot:
    """处理到某一时刻的份额快照（仅记录清算视角，不含 owner）。"""

    at_event: str
    received: int
    entitlement_id: str
    reserved: int
    settled_gross: int
    returned: int
    available: int
    withdrawn: bool
