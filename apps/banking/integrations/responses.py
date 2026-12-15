from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any


class BankPaymentStatus(Enum):
    PENDING = "PENDING"
    SUCCESSFUL = "SUCCESSFUL"
    FAILED = "FAILED"
    REVERSED = "REVERSED"


@dataclass(frozen=True)
class BankPaymentResponse:
    bank_reference: str
    external_event_id: str
    status: BankPaymentStatus
    amount: Decimal
    transaction_date: datetime | None = None
    failure_reason: str = ""
    raw_response: dict[str, Any] | None = None
