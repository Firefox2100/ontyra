"""Ports for external model adapters. Implementations live in `ontyra.adapters`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from ontyra.models.decision import Judgement
from ontyra.models.feedback import (
    GateRequest,
    GateVerdict,
    LiveResult,
    RerankExample,
    TrainOptions,
    TrainResult,
)


class Embedder(Protocol):
    """Turns text into vectors. `name` identifies model + settings (stored with each vector)."""

    @property
    def name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class Decider(Protocol):
    """A decision model: given a situation and candidate memories it answers, in one pass and
    with probabilities (no generated text), which of them matter. Optional; the answer is a
    signal blended into the ranking, never the last word. Raises `DecisionError`."""

    @property
    def name(self) -> str: ...

    async def judge(self, situation: str, memories: Sequence[str]) -> Judgement: ...


@runtime_checkable
class MessageClassifier(Protocol):
    """A model that says how likely a message is pure filler (a greeting, thanks or reaction that
    asks for nothing): a probability, in one pass, no generated text. Optional and advice only:
    a lookup is skipped for filler, never for a message that might ask for something. Raises
    `DecisionError`."""

    @property
    def name(self) -> str: ...

    async def filler(self, text: str) -> float: ...


@runtime_checkable
class StatementComparer(Protocol):
    """A model that says whether two memories state the same thing (only worded differently;
    different values or different facts mean no): a probability, in one pass, no generated
    text. Optional, and advice only. Raises `DecisionError`."""

    @property
    def name(self) -> str: ...

    async def same(self, a: str, b: str) -> float: ...


class Reranker(Protocol):
    """Scores candidate texts against a query (higher is more relevant), in input order."""

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]: ...


@runtime_checkable
class TrainableReranker(Reranker, Protocol):
    """A reranker that can be retrained from labelled pairs (hosted rerank APIs cannot).

    Training is explicit and user-triggered and never activates what it produces: the caller
    judges the result (its metrics, including the trusted `gate` requests scored before and after)
    and activates it, or not. Versions are kept so any can be activated again.
    """

    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    def versions(self) -> list[str]: ...

    async def refresh(self) -> None: ...

    async def train(
        self,
        examples: Sequence[RerankExample],
        options: TrainOptions,
        gate: Sequence[GateRequest] = (),
    ) -> TrainResult: ...

    async def activate(self, version: str) -> None: ...


@runtime_checkable
class LiveReranker(TrainableReranker, Protocol):
    """A trainable reranker whose head can be refitted live, in small bounded steps, from the
    examples it is given (a replay from its own head: nothing accumulates)."""

    async def live_status(self) -> dict[str, Any]: ...

    async def live_update(
        self,
        examples: Sequence[RerankExample],
        gate: Sequence[GateRequest],
        *,
        max_distance: float,
        tolerance: float,
    ) -> LiveResult: ...

    async def live_reset(self) -> None: ...


@runtime_checkable
class PromotionGate(Protocol):
    """A check a retrained version must pass to stay active (for example: the benchmark does
    not regress). It runs with the candidate already active; if it fails the service restores
    `previous`. Feedback is small and noisy, so a version that fits it but breaks known cases
    must never reach production."""

    async def check(
        self, reranker: TrainableReranker, candidate: str, previous: str
    ) -> GateVerdict: ...


class IdentityProvider(Protocol):
    """An OpenID Connect provider, as the daemon uses it: it checks tokens and runs the code
    flow, it never issues anything. Every failure is an `IdentityError`."""

    @property
    def issuer(self) -> str: ...

    async def verify_access_token(self, token: str) -> dict[str, Any]:
        """The claims of a JWT access token (signature, issuer, audience, expiry checked)."""
        ...

    async def authorization_url(
        self, *, redirect_uri: str, state: str, nonce: str, challenge: str
    ) -> str:
        """Where to send the browser (authorization code flow with PKCE S256)."""
        ...

    async def exchange_code(
        self, *, code: str, redirect_uri: str, verifier: str, nonce: str
    ) -> dict[str, Any]:
        """Redeem the code and return the verified ID token's claims."""
        ...
