"""Protocols (ports) that services depend on and storage/adapters implement."""

from ontyra.ports.adapters import (
    Decider,
    Embedder,
    IdentityProvider,
    MessageClassifier,
    PromotionGate,
    Reranker,
    StatementComparer,
)
from ontyra.ports.errors import DecisionError, IdentityError, StoreConflictError
from ontyra.ports.storage import Hit, Store
from ontyra.ports.writes import (
    Create,
    Delete,
    DropVectors,
    ErasePassages,
    ExpectCurrent,
    ExpectFields,
    PublishPassages,
    Relate,
    Update,
    Upsert,
    Write,
    content_of,
)

__all__ = [
    "Create",
    "Decider",
    "DecisionError",
    "Delete",
    "DropVectors",
    "Embedder",
    "ErasePassages",
    "ExpectCurrent",
    "ExpectFields",
    "Hit",
    "IdentityError",
    "IdentityProvider",
    "MessageClassifier",
    "PromotionGate",
    "PublishPassages",
    "Relate",
    "Reranker",
    "StatementComparer",
    "Store",
    "StoreConflictError",
    "Update",
    "Upsert",
    "Write",
    "content_of",
]
