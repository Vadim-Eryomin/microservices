"""Public contract for the selection aggregate and PostgreSQL boundary."""

from datetime import UTC, datetime

from .db import Row, Store, connect
from .decisions import Decisions
from .identity import DomainError, Principal
from .participation import Participation
from .proposals import Proposals
from .rounds import Rounds

__all__ = ["CFP", "DomainError", "Principal", "Row", "Store", "connect", "now"]


def now() -> str:
    return datetime.now(UTC).isoformat()


class CFP(Proposals, Decisions, Participation, Rounds):
    """All commands share the same edition store and transaction machinery."""
