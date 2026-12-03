"""Pydantic 2.x data models for the Beddel workflow schema.

Defines the core domain types used throughout the SDK: workflows, steps,
execution strategies, events, and execution context.  All models use
Pydantic v2 ``BaseModel`` with strict type annotations.

Only stdlib + pydantic imports are allowed in this module (domain core rule).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlsplit

from beddel.domain.errors import StateError
from beddel.error_codes import STATE_CORRUPTED

if TYPE_CHECKING:
    from beddel.domain.ports import (
        IAgentAdapter,
        IApprovalGate,
        IBudgetEnforcer,
        ICircuitBreaker,
        IContextReducer,
        ICoordinationStrategy,
        IDecisionStore,
        IEventStore,
        IExecutionStrategy,
        IHookManager,
        IKnowledgeProvider,
        ILLMProvider,
        IMCPClient,
        IMemoryProvider,
        IPIITokenizer,
        IStateStore,
        ITierRouter,
        IToolPreprocessor,
        ITracer,
    )
    from beddel.domain.registry import PrimitiveRegistry

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

# ---------------------------------------------------------------------------
# PII tokenization types  (Epic 6 — PII Tokenization)
# ---------------------------------------------------------------------------

TokenMap = dict[str, str]
"""Mapping of PII token placeholders to their original values."""


@dataclass(frozen=True)
class PIIPattern:
    """Definition of a PII pattern for regex-based tokenization."""

    name: str
    pattern: str
    replacement_prefix: str


__all__ = [
    "AbsorbedStepError",
    "AgentResult",
    "ApprovalPolicy",
    "ApprovalResult",
    "ApprovalStatus",
    "BackoffType",
    "BeddelEvent",
    "BudgetStatus",
    "CircuitBreakerConfig",
    "CircuitState",
    "CoordinationResult",
    "CoordinationTask",
    "Decision",
    "DefaultDependencies",
    "Episode",
    "ErrorSemantics",
    "EventType",
    "ExecutionContext",
    "ExecutionStrategy",
    "GoalConfig",
    "InterruptibleContext",
    "KnowledgeEntry",
    "KnowledgeSource",
    "MCPServerDeclaration",
    "MemoryEntry",
    "PIIPattern",
    "ParallelConfig",
    "RetryConfig",
    "RiskLevel",
    "RiskMatrix",
    "SKIPPED",
    "Step",
    "StrategyType",
    "TierConfig",
    "TokenMap",
    "ToolDeclaration",
    "Workflow",
]


@dataclass(frozen=True)
class Decision:
    """A structured record of an agent decision.

    Captures the intent, options considered, chosen option, and reasoning
    behind a decision made during workflow execution.

    Attributes:
        id: Unique identifier for this decision.
        intent: What the decision is about.
        options: Available options that were considered.
        chosen: The option that was selected.
        reasoning: Explanation for why this option was chosen.
        outcome: Optional outcome of the decision after execution.
        step_id: Identifier of the step that produced this decision.
        workflow_id: Identifier of the workflow execution.
        timestamp: ISO 8601 timestamp when the decision was made.
    """

    id: str
    intent: str
    options: list[str] = field(default_factory=list)
    chosen: str = ""
    reasoning: str = ""
    outcome: str | None = None
    step_id: str | None = None
    workflow_id: str | None = None
    timestamp: str | None = None


@dataclass(frozen=True)
class CoordinationTask:
    """A task to be coordinated across multiple agents.

    Describes the work to be distributed by an :class:`ICoordinationStrategy`
    implementation.

    Attributes:
        prompt: The primary instruction or task description.
        subtasks: Optional list of named subtask descriptions for decomposition.
        context_data: Arbitrary context data passed to coordinating agents.
        timeout: Optional timeout in seconds for the coordination operation.
    """

    prompt: str
    subtasks: list[str] = field(default_factory=list)
    context_data: dict[str, Any] = field(default_factory=dict)
    timeout: float | None = None


@dataclass(frozen=True)
class CoordinationResult:
    """Result of a multi-agent coordination operation.

    Returned by :class:`ICoordinationStrategy` implementations after
    coordinating work across multiple agents.

    Attributes:
        output: The synthesized final output from the coordination.
        agent_results: Per-agent results keyed by agent name.
        strategy_name: Name of the coordination strategy that produced this result.
        metadata: Arbitrary metadata about the coordination execution.
    """

    output: str
    agent_results: dict[str, AgentResult] = field(default_factory=dict)
    strategy_name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TriggerConfig:
    """Configuration for an event-driven workflow trigger.

    Describes how a workflow should be triggered — via webhook, schedule,
    or SSE stream.

    Attributes:
        type: Trigger type (``webhook``, ``schedule``, or ``sse``).
        config: Type-specific configuration settings.
        workflow_id: Optional workflow identifier to bind this trigger to.
    """

    type: str
    config: dict[str, Any] = field(default_factory=dict)
    workflow_id: str | None = None


@dataclass(frozen=True)
class TriggerEvent:
    """An event received from an external trigger source.

    Created by trigger handlers (webhook, schedule, SSE) and injected into
    the execution context for downstream step access.

    Attributes:
        trigger_type: Type of trigger that produced this event.
        payload: Event payload data.
        timestamp: ISO-8601 timestamp of when the event was received.
        source: Optional source identifier (URL, endpoint path, etc.).
    """

    trigger_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = ""
    source: str = ""


@dataclass(frozen=True)
class SkillReference:
    """A resolved reference to a reusable skill from a solution kit.

    Represents a skill imported from a kit manifest's ``workflows:`` section.
    The ``resolved_path`` is populated by :class:`SkillResolver` after
    successful resolution.

    Attributes:
        kit: Name of the solution kit that provides the skill.
        workflow: Name of the workflow within the kit.
        version: Optional semver version constraint (e.g. ``">=0.1.0"``).
        resolved_path: Filesystem path to the resolved workflow YAML,
            populated after resolution.
    """

    kit: str
    workflow: str
    version: str = ""
    resolved_path: Path | None = None


@dataclass(frozen=True)
class MemoryEntry:
    """A single entry returned from a memory search.

    Attributes:
        key: The memory key.
        value: The stored value.
        score: Relevance score from the search (0.0–1.0).
        metadata: Arbitrary metadata attached to the entry.
    """

    key: str
    value: Any
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Episode:
    """A recorded workflow execution episode for episodic memory.

    Attributes:
        workflow_id: Identifier of the workflow that produced this episode.
        episode_id: Unique identifier for this episode.
        inputs: Inputs provided to the workflow execution.
        outputs: Outputs produced by the workflow execution.
        duration_ms: Execution duration in milliseconds.
        created_at: Unix timestamp when the episode was created.
        metadata: Arbitrary metadata attached to the episode.
    """

    workflow_id: str
    episode_id: str
    inputs: dict[str, Any]
    outputs: dict[str, Any]
    duration_ms: float
    created_at: float
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class KnowledgeEntry:
    """A single entry returned from a knowledge provider.

    Attributes:
        content: The knowledge content text.
        source: Identifier of the knowledge source (e.g. filename).
        confidence: Relevance confidence score (0.0–1.0).
        metadata: Arbitrary metadata attached to the entry.
    """

    content: str
    source: str
    confidence: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class KnowledgeSource:
    """A knowledge backend source descriptor.

    Attributes:
        name: Human-readable name of the knowledge source.
        type: Source type identifier (e.g. ``"yaml"``, ``"neo4j"``).
        description: Optional description of the source.
    """

    name: str
    type: str
    description: str = ""


class _Skipped:
    """Sentinel for skipped step results (condition was falsy).

    Replaces ``None`` in ``context.step_results`` when a step's
    ``if_condition`` evaluates to false.  Falsy like ``None`` but
    distinguishable via identity (``result is SKIPPED``).
    """

    __slots__ = ()

    def __bool__(self) -> bool:
        """Return ``False`` — SKIPPED is falsy."""
        return False

    def __repr__(self) -> str:
        """Return ``'SKIPPED'``."""
        return "SKIPPED"


SKIPPED = _Skipped()
"""Module-level sentinel instance for skipped step results."""


@dataclass
class AgentResult:
    """Result of an agent adapter execution.

    Returned by :class:`~beddel.domain.ports.IAgentAdapter` implementations
    after executing a prompt against an external agent backend (e.g. Codex,
    Claude Agent SDK, OpenClaw, A2A).

    Attributes:
        exit_code: Process exit code from the agent execution (0 = success).
        output: The agent's text output or response.
        events: List of structured events emitted during execution.
        files_changed: Paths of files created or modified by the agent.
        usage: Token usage and cost information from the agent backend.
        agent_id: Identifier of the agent that produced this result.
    """

    exit_code: int
    output: str
    events: list[dict[str, Any]]
    files_changed: list[str]
    usage: dict[str, Any]
    agent_id: str


# ---------------------------------------------------------------------------
# Approval gate domain types  (Epic 6 — HOTL)
# ---------------------------------------------------------------------------


class RiskLevel(StrEnum):
    """Risk classification for agent actions.

    Used by :class:`RiskMatrix` and :class:`ApprovalPolicy` to determine
    whether an action requires human approval.

    - ``LOW``: Read-only, fully reversible — auto-approve.
    - ``MEDIUM``: Write actions, partially reversible — review.
    - ``HIGH``: Destructive, irreversible — require approval.
    - ``CRITICAL``: System-level, catastrophic potential — always block.
    """

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ApprovalStatus(StrEnum):
    """Status of an approval request through its lifecycle.

    - ``PENDING``: Awaiting human decision.
    - ``APPROVED``: Human approved the action.
    - ``DENIED``: Human denied the action.
    - ``TIMEOUT``: No response within the configured window.
    - ``ESCALATED``: Timeout triggered escalation policy.
    """

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    TIMEOUT = "timeout"
    ESCALATED = "escalated"


@dataclass(frozen=True)
class ApprovalResult:
    """Immutable result of an approval gate decision.

    Returned by :class:`~beddel.domain.ports.IApprovalGate` after a human
    (or policy) resolves an approval request.

    Attributes:
        request_id: Unique identifier for the approval request.
        status: Current status of the approval.
        approver: Identity of the approver, or ``None`` for policy decisions.
        timestamp: Unix timestamp when the decision was made.
        metadata: Arbitrary metadata attached to the result.
    """

    request_id: str
    status: ApprovalStatus
    approver: str | None = None
    timestamp: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


class ApprovalPolicy(BaseModel):
    """Configuration for risk-based approval policies.

    Controls which risk levels are auto-approved, timeout behaviour, and
    escalation strategy when no human responds.

    Attributes:
        auto_approve_levels: Risk levels that bypass human approval.
        timeout_seconds: Seconds to wait for human response before escalation.
        escalation_policy: What to do on timeout — ``"auto-approve"``,
            ``"auto-deny"``, or ``"delegate"``.
        risk_matrix: Custom action-to-risk-level overrides.
    """

    auto_approve_levels: list[RiskLevel] = Field(
        default_factory=lambda: [RiskLevel.LOW],
    )
    timeout_seconds: float = 300.0
    escalation_policy: str = "auto-deny"
    risk_matrix: dict[str, RiskLevel] = Field(default_factory=dict)


class RiskMatrix:
    """Classifies actions into risk levels using prefix matching.

    Default patterns follow the stakes × reversibility matrix:

    - ``read*``, ``get*``, ``list*``, ``describe*`` → LOW
    - ``write*``, ``update*``, ``create*``, ``put*`` → MEDIUM
    - ``delete*``, ``remove*``, ``drop*``, ``destroy*`` → HIGH
    - Fallback → MEDIUM

    Custom overrides can be supplied via the ``overrides`` dict, which
    maps exact action names to risk levels (checked before prefix matching).
    """

    _LOW_PREFIXES: tuple[str, ...] = ("read", "get", "list", "describe")
    _MEDIUM_PREFIXES: tuple[str, ...] = ("write", "update", "create", "put")
    _HIGH_PREFIXES: tuple[str, ...] = ("delete", "remove", "drop", "destroy")

    def __init__(self, overrides: dict[str, RiskLevel] | None = None) -> None:
        self._overrides: dict[str, RiskLevel] = overrides or {}

    def classify(self, action: str) -> RiskLevel:
        """Classify an action string into a :class:`RiskLevel`.

        Checks exact overrides first, then prefix matching, then falls
        back to ``MEDIUM``.
        """
        if action in self._overrides:
            return self._overrides[action]

        lower = action.lower()
        if lower.startswith(self._LOW_PREFIXES):
            return RiskLevel.LOW
        if lower.startswith(self._MEDIUM_PREFIXES):
            return RiskLevel.MEDIUM
        if lower.startswith(self._HIGH_PREFIXES):
            return RiskLevel.HIGH
        return RiskLevel.MEDIUM


class StrategyType(StrEnum):
    """Execution strategy types for step error handling.

    Each value maps to a different failure-recovery behaviour:

    - ``FAIL``: Abort the workflow immediately (default).
    - ``SKIP``: Ignore the error and continue to the next step.
    - ``RETRY``: Re-execute the step according to ``RetryConfig``.
    - ``FALLBACK``: Execute an alternative fallback step.
    - ``DELEGATE``: Agent-judged recovery — LLM decides retry, skip, or fallback (see §14.3).
    """

    FAIL = "fail"
    SKIP = "skip"
    RETRY = "retry"
    FALLBACK = "fallback"
    DELEGATE = "delegate"


class RetryConfig(BaseModel):
    """Configuration for step retry behaviour.

    Controls exponential back-off with optional jitter when a step is
    configured with ``StrategyType.RETRY``.

    Attributes:
        max_attempts: Maximum number of retry attempts (including the first).
        backoff_base: Base multiplier for exponential back-off in seconds.
        backoff_max: Upper bound for the back-off delay in seconds.
        jitter: Whether to add random jitter to the delay.
    """

    max_attempts: int = 3
    backoff_base: float = 2.0
    backoff_max: float = 60.0
    jitter: bool = True


class ErrorSemantics(StrEnum):
    """Error handling semantics for parallel step groups.

    Controls how errors are propagated when multiple steps run concurrently:

    - ``FAIL_FAST``: Abort remaining branches on first failure (default).
    - ``COLLECT_ALL``: Run all branches to completion, then aggregate errors.
    """

    FAIL_FAST = "fail-fast"
    COLLECT_ALL = "collect-all"


class ParallelConfig(BaseModel):
    """Configuration for parallel step execution.

    Controls concurrency limits, error propagation semantics, and context
    isolation for steps running in a parallel group.

    Attributes:
        concurrency_limit: Maximum number of branches executing concurrently.
        error_semantics: How errors are propagated across parallel branches.
        isolate_context: Whether each branch receives an isolated context copy.
    """

    concurrency_limit: int = 5
    error_semantics: ErrorSemantics = ErrorSemantics.FAIL_FAST
    isolate_context: bool = False


class CircuitState(StrEnum):
    """State of a circuit breaker protecting a provider.

    - ``CLOSED``: Normal operation — requests flow through.
    - ``OPEN``: Circuit tripped — requests are short-circuited to fallback.
    - ``HALF_OPEN``: Recovery probe in progress — a single request is allowed through.
    """

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half-open"


class CircuitBreakerConfig(BaseModel):
    """Configuration for the per-provider circuit breaker.

    Controls when the circuit opens after consecutive failures and how
    recovery is attempted.

    Attributes:
        failure_threshold: Number of consecutive failures before the circuit opens.
        recovery_window: Seconds to wait in the open state before attempting a probe.
        success_threshold: Consecutive successes in half-open state to close the circuit.
    """

    failure_threshold: int = 5
    recovery_window: float = 60.0
    success_threshold: int = 2


class TierConfig(BaseModel):
    """Configuration for model tier-to-identifier mapping.

    Maps logical tier names (e.g. ``"fast"``, ``"balanced"``, ``"powerful"``)
    to concrete model identifiers used by LLM providers.

    Attributes:
        tiers: Mapping of tier names to model identifier strings.
    """

    tiers: dict[str, str]


class BudgetStatus(StrEnum):
    """Current budget state returned by :meth:`IBudgetEnforcer.check_budget`.

    - ``WITHIN_BUDGET``: Cumulative cost is below the degradation threshold.
    - ``DEGRADED``: Cumulative cost has reached the degradation threshold;
      subsequent steps should use the degradation model.
    - ``EXCEEDED``: Cumulative cost has exceeded ``max_cost_usd``; the
      workflow should be stopped.
    """

    WITHIN_BUDGET = "within_budget"
    DEGRADED = "degraded"
    EXCEEDED = "exceeded"


class BackoffType(StrEnum):
    """Backoff strategy for goal-oriented execution loops.

    Controls the delay between goal attempts:

    - ``FIXED``: Constant delay equal to ``backoff_base``.
    - ``EXPONENTIAL``: Doubling delay capped at ``backoff_max``.
    - ``ADAPTIVE``: Delay proportional to iteration progress.
    """

    FIXED = "fixed"
    EXPONENTIAL = "exponential"
    ADAPTIVE = "adaptive"


class GoalConfig(BaseModel):
    """Configuration for goal-oriented execution loops.

    Defines the goal condition, attempt limits, and backoff behaviour
    for :class:`GoalOrientedStrategy`.

    Attributes:
        goal_condition: Expression evaluated after each iteration to
            determine whether the goal has been met.
        max_attempts: Maximum number of loop iterations before failure.
        backoff_type: Backoff strategy between attempts.
        backoff_base: Base delay in seconds for backoff calculation.
        backoff_max: Upper bound for the backoff delay in seconds.
    """

    goal_condition: str
    max_attempts: int = 10
    backoff_type: BackoffType = BackoffType.EXPONENTIAL
    backoff_base: float = 1.0
    backoff_max: float = 30.0


class ExecutionStrategy(BaseModel):
    """Strategy applied when a step encounters an error.

    Attributes:
        type: The strategy variant to use (default ``FAIL``).
        retry: Optional retry configuration (used when ``type`` is ``RETRY``).
        fallback_step: Optional fallback step (used when ``type`` is ``FALLBACK``).
    """

    type: StrategyType = StrategyType.FAIL
    retry: RetryConfig | None = None
    fallback_step: Step | None = None


class Step(BaseModel):
    """A single executable step within a workflow.

    Steps reference a primitive by name and carry an arbitrary config dict
    that is forwarded to the primitive at execution time.  Conditional
    branching is supported via ``if``/``then``/``else`` fields.

    Attributes:
        id: Unique identifier for this step within the workflow.
        primitive: Name of the primitive to execute (e.g. ``"llm"``).
        config: Primitive-specific configuration dict.
        if_condition: Optional expression evaluated at runtime for branching.
        then_steps: Steps executed when ``if_condition`` is truthy.
        else_steps: Steps executed when ``if_condition`` is falsy.
        execution_strategy: Error-handling strategy for this step.
        timeout: Optional timeout in seconds for step execution.
        stream: Whether to stream output from this step.
        parallel: Flag for parallel execution grouping by ParallelExecutionStrategy.
        metadata: Arbitrary metadata attached to the step.
        tags: Optional tags for step-level filtering by execution strategies.
        output_key: Optional key under which this step's result is
            additionally stored in ``context.step_results``, making it
            accessible via ``$stepResult.{output_key}`` variable resolution.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    primitive: str
    config: dict[str, Any] = Field(default_factory=dict)
    if_condition: str | None = Field(None, alias="if")
    then_steps: list[Step] | None = Field(None, alias="then")
    else_steps: list[Step] | None = Field(None, alias="else")
    execution_strategy: ExecutionStrategy = Field(
        default_factory=lambda: ExecutionStrategy(type=StrategyType.FAIL)
    )
    timeout: float | None = None
    stream: bool = False
    parallel: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    output_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_policy_keys(cls, data: Any) -> Any:
        return _reject_unsupported_policy_keys(data)


class DefaultDependencies:
    """Concrete dependency container for workflow execution.

    Provides typed access to the LLM provider, lifecycle hooks, execution
    strategy, and delegate model name, satisfying the
    :class:`~beddel.domain.ports.ExecutionDependencies` protocol via
    structural subtyping.

    Args:
        llm_provider: The LLM provider adapter, or ``None`` if not configured.
        lifecycle_hooks: Hook manager for lifecycle notifications,
            or ``None`` if not configured.
        execution_strategy: Optional execution strategy controlling how
            workflow steps are iterated.  Defaults to ``None``, which
            causes the executor to fall back to :class:`SequentialStrategy`.
        delegate_model: Model name used for DELEGATE step LLM calls.
            Defaults to ``"gpt-4o-mini"``.
        workflow_loader: Callable that loads a sub-workflow by name,
            or ``None`` if not configured.
        registry: The primitive registry, or ``None`` if not provided.
        tool_registry: Registry of tool callables keyed by name,
            or ``None`` if not provided.
        tracer: The observability tracer, or ``None`` if not configured.
            Defaults to ``None``.
        agent_adapter: The default agent adapter, or ``None`` if not
            configured.  Defaults to ``None``.
        agent_registry: Registry of named agent adapters keyed by name,
            or ``None`` if not provided.  Defaults to ``None``.
        context_reducer: The context reducer for chat primitives,
            or ``None`` for FIFO fallback.  Defaults to ``None``.
        circuit_breaker: The circuit breaker for provider fault tolerance,
            or ``None`` if not configured.  Defaults to ``None``.
        event_store: The event store for durable execution,
            or ``None`` if not configured.  Defaults to ``None``.
        mcp_registry: Registry of named MCP clients keyed by server name,
            or ``None`` if not provided.  Defaults to ``None``.
        tier_router: The tier router for model tier resolution,
            or ``None`` if not configured.  Defaults to ``None``.
        budget_enforcer: The budget enforcer for cost controls,
            or ``None`` if not configured.  Defaults to ``None``.
        approval_gate: The approval gate for HOTL approval flows,
            or ``None`` if not configured.  Defaults to ``None``.
        pii_tokenizer: The PII tokenizer for data protection,
            or ``None`` if not configured.  Defaults to ``None``.
        state_store: The state store for checkpoint persistence,
            or ``None`` if not configured.  Defaults to ``None``.
        memory_provider: The memory provider for episodic memory,
            or ``None`` if not configured.  Defaults to ``None``.
        knowledge_provider: The knowledge provider for domain knowledge,
            or ``None`` if not configured.  Defaults to ``None``.
        decision_store: The decision store for decision capture,
            or ``None`` if not configured.  Defaults to ``None``.
        tool_preprocessors: Ordered tool preprocessors run before each
            tool-use LLM call, or ``None`` if not configured.
            Defaults to ``None``.
        coordination_strategy_registry: Registry of named coordination
            strategies from kits, or ``None`` if not provided.
            Defaults to ``None``.
    """

    __slots__ = (
        "_llm_provider",
        "_lifecycle_hooks",
        "_execution_strategy",
        "_delegate_model",
        "_workflow_loader",
        "_registry",
        "_tool_registry",
        "_tracer",
        "_agent_adapter",
        "_agent_registry",
        "_context_reducer",
        "_circuit_breaker",
        "_event_store",
        "_mcp_registry",
        "_tier_router",
        "_budget_enforcer",
        "_approval_gate",
        "_pii_tokenizer",
        "_state_store",
        "_memory_provider",
        "_knowledge_provider",
        "_decision_store",
        "_tool_preprocessors",
        "_kit_manifests",
        "_coordination_strategy_registry",
    )

    def __init__(
        self,
        llm_provider: ILLMProvider | None = None,
        lifecycle_hooks: IHookManager | None = None,
        execution_strategy: IExecutionStrategy | None = None,
        delegate_model: str = "gpt-4o-mini",
        workflow_loader: Callable[[str], Workflow] | None = None,
        registry: PrimitiveRegistry | None = None,
        tool_registry: dict[str, Callable[..., Any]] | None = None,
        tracer: ITracer[Any] | None = None,
        agent_adapter: IAgentAdapter | None = None,
        agent_registry: dict[str, IAgentAdapter] | None = None,
        context_reducer: IContextReducer | None = None,
        circuit_breaker: ICircuitBreaker | None = None,
        event_store: IEventStore | None = None,
        mcp_registry: dict[str, IMCPClient] | None = None,
        tier_router: ITierRouter | None = None,
        budget_enforcer: IBudgetEnforcer | None = None,
        approval_gate: IApprovalGate | None = None,
        pii_tokenizer: IPIITokenizer | None = None,
        state_store: IStateStore | None = None,
        memory_provider: IMemoryProvider | None = None,
        knowledge_provider: IKnowledgeProvider | None = None,
        decision_store: IDecisionStore | None = None,
        tool_preprocessors: list[IToolPreprocessor] | None = None,
        kit_manifests: list[Any] | None = None,
        coordination_strategy_registry: dict[str, ICoordinationStrategy] | None = None,
    ) -> None:
        self._llm_provider = llm_provider
        self._lifecycle_hooks = lifecycle_hooks
        self._execution_strategy = execution_strategy
        self._delegate_model = delegate_model
        self._workflow_loader = workflow_loader
        self._registry = registry
        self._tool_registry = tool_registry
        self._tracer = tracer
        self._agent_adapter = agent_adapter
        self._agent_registry = agent_registry
        self._context_reducer = context_reducer
        self._circuit_breaker = circuit_breaker
        self._event_store = event_store
        self._mcp_registry = mcp_registry
        self._tier_router = tier_router
        self._budget_enforcer = budget_enforcer
        self._approval_gate = approval_gate
        self._pii_tokenizer = pii_tokenizer
        self._state_store = state_store
        self._memory_provider = memory_provider
        self._knowledge_provider = knowledge_provider
        self._decision_store = decision_store
        self._tool_preprocessors = tool_preprocessors
        self._kit_manifests = kit_manifests
        self._coordination_strategy_registry = coordination_strategy_registry

    @property
    def llm_provider(self) -> ILLMProvider | None:
        """The LLM provider adapter, or ``None`` if not configured."""
        return self._llm_provider

    @property
    def lifecycle_hooks(self) -> IHookManager | None:
        """Hook manager for lifecycle notifications, or ``None``."""
        return self._lifecycle_hooks

    @property
    def execution_strategy(self) -> IExecutionStrategy | None:
        """Return the injected execution strategy, or None to use default."""
        return self._execution_strategy

    @property
    def delegate_model(self) -> str:
        """Return the model name used for delegate step LLM calls."""
        return self._delegate_model

    @property
    def workflow_loader(self) -> Callable[[str], Workflow] | None:
        """Callable that loads a sub-workflow by name, or ``None``."""
        return self._workflow_loader

    @property
    def registry(self) -> PrimitiveRegistry | None:
        """The primitive registry, or ``None`` if not provided."""
        return self._registry

    @property
    def tool_registry(self) -> dict[str, Callable[..., Any]] | None:
        """Registry of tool callables, or ``None`` if not provided."""
        return self._tool_registry

    @property
    def tracer(self) -> ITracer[Any] | None:
        """The observability tracer, or ``None`` if not configured."""
        return self._tracer

    @property
    def agent_adapter(self) -> IAgentAdapter | None:
        """The default agent adapter, or ``None`` if not configured."""
        return self._agent_adapter

    @property
    def agent_registry(self) -> dict[str, IAgentAdapter] | None:
        """Registry of named agent adapters, or ``None`` if not provided."""
        return self._agent_registry

    @property
    def context_reducer(self) -> IContextReducer | None:
        """The context reducer for chat primitives, or ``None`` for FIFO fallback."""
        return self._context_reducer

    @property
    def circuit_breaker(self) -> ICircuitBreaker | None:
        """The circuit breaker for provider fault tolerance, or ``None`` if not configured."""
        return self._circuit_breaker

    @property
    def event_store(self) -> IEventStore | None:
        """The event store for durable execution, or ``None`` if not configured."""
        return self._event_store

    @property
    def mcp_registry(self) -> dict[str, IMCPClient] | None:
        """Registry of named MCP clients, or ``None`` if not configured."""
        return self._mcp_registry

    @property
    def tier_router(self) -> ITierRouter | None:
        """The tier router for model tier resolution, or ``None`` if not configured."""
        return self._tier_router

    @property
    def budget_enforcer(self) -> IBudgetEnforcer | None:
        """The budget enforcer for cost controls, or ``None`` if not configured."""
        return self._budget_enforcer

    @property
    def approval_gate(self) -> IApprovalGate | None:
        """The approval gate for HOTL approval flows, or ``None`` if not configured."""
        return self._approval_gate

    @property
    def pii_tokenizer(self) -> IPIITokenizer | None:
        """The PII tokenizer for data protection, or ``None`` if not configured."""
        return self._pii_tokenizer

    @property
    def state_store(self) -> IStateStore | None:
        """The state store for checkpoint persistence, or ``None`` if not configured."""
        return self._state_store

    @property
    def memory_provider(self) -> IMemoryProvider | None:
        """The memory provider for episodic memory, or ``None`` if not configured."""
        return self._memory_provider

    @property
    def knowledge_provider(self) -> IKnowledgeProvider | None:
        """The knowledge provider for domain knowledge, or ``None`` if not configured."""
        return self._knowledge_provider

    @property
    def decision_store(self) -> IDecisionStore | None:
        """The decision store for decision capture, or ``None`` if not configured."""
        return self._decision_store

    @property
    def tool_preprocessors(self) -> list[IToolPreprocessor] | None:
        """Ordered tool preprocessors run before each LLM call, or ``None``."""
        return self._tool_preprocessors

    @property
    def kit_manifests(self) -> list[Any] | None:
        """Available kit manifests for skill resolution, or ``None``."""
        return self._kit_manifests

    @property
    def coordination_strategy_registry(self) -> dict[str, ICoordinationStrategy] | None:
        """Registry of named coordination strategies from kits, or ``None``."""
        return self._coordination_strategy_registry


_log = logging.getLogger(__name__)


class InterruptibleContext:
    """Mixin providing checkpoint/resume capabilities for execution contexts.

    Adds ``serialize()`` / ``restore()`` methods and a ``suspended`` flag so
    that a running workflow can be paused, persisted, and later resumed.

    [Source: Architecture §4.7 — InterruptibleContext mixin]
    """

    suspended: bool = False

    def serialize(self) -> dict[str, Any]:
        """Capture context state into a JSON-serializable dictionary.

        Non-serializable metadata values (e.g. provider instances, callables)
        are silently excluded with a warning log.
        """
        safe_metadata: dict[str, Any] = {}
        for key, value in getattr(self, "metadata", {}).items():
            try:
                json.dumps(value)
                safe_metadata[key] = value
            except (TypeError, ValueError, OverflowError):
                _log.warning("Excluding non-serializable metadata key: %s", key)

        return {
            "workflow_id": getattr(self, "workflow_id", ""),
            "inputs": getattr(self, "inputs", {}),
            "step_results": getattr(self, "step_results", {}),
            "metadata": safe_metadata,
            "current_step_id": getattr(self, "current_step_id", None),
            "suspended": self.suspended,
            "event_store_position": getattr(self, "metadata", {}).get("_event_store_position", 0),
        }

    def restore(self, data: dict[str, Any]) -> None:
        """Reconstruct context state from a previously serialized dictionary."""
        self.workflow_id = data.get("workflow_id", "")
        self.inputs = data.get("inputs", {})
        self.step_results = data.get("step_results", {})
        self.metadata = data.get("metadata", {})
        self.current_step_id = data.get("current_step_id")
        self.suspended = data.get("suspended", False)
        if "event_store_position" in data:
            self.metadata["_event_store_position"] = data["event_store_position"]

    async def checkpoint(self, state_store: IStateStore | None = None) -> None:
        """Serialize context state and optionally persist via a state store.

        Convenience wrapper around :meth:`serialize` + ``state_store.save()``.
        Callers can also invoke those two methods directly for more control.

        Args:
            state_store: Optional state store to persist the checkpoint.
                If ``None``, the method only serializes (no persistence).
        """
        serialized = self.serialize()
        if state_store is not None:
            workflow_id: str = getattr(self, "workflow_id", "")
            await state_store.save(workflow_id, serialized)

    async def restore_from_store(self, workflow_id: str, state_store: IStateStore) -> bool:
        """Load persisted state from a store and restore context.

        Convenience wrapper around ``state_store.load()`` + :meth:`restore`.

        Args:
            workflow_id: Identifier of the workflow whose state to load.
            state_store: The state store to load from.

        Returns:
            ``True`` if state was found and restored, ``False`` if no
            checkpoint exists for the given *workflow_id*.

        Raises:
            StateError: If the loaded state is corrupted (missing required keys).
        """
        loaded = await state_store.load(workflow_id)
        if loaded is None:
            return False
        # Validate required keys before restoring
        required_keys = {"workflow_id", "inputs", "step_results", "metadata"}
        if not required_keys.issubset(loaded.keys()):
            missing = required_keys - loaded.keys()
            raise StateError(
                STATE_CORRUPTED,
                f"Corrupted state for workflow {workflow_id!r}: missing keys {missing}",
            )
        self.restore(loaded)
        return True


class AbsorbedStepError(BaseModel):
    """Operational outcome for a step error absorbed by skip-on-error.

    This outcome is held only for the active run and is never persisted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    error_code: str


class ExecutionContext(InterruptibleContext, BaseModel):
    """Mutable runtime context threaded through workflow execution.

    Carries workflow inputs, accumulated step results, and metadata that
    primitives and the executor can read and write during a run.  Inherits
    checkpoint/resume capabilities from :class:`InterruptibleContext`.

    Attributes:
        workflow_id: Identifier of the workflow being executed.
        inputs: User-supplied inputs for the workflow run.
        step_results: Results keyed by step id, populated during execution.
        absorbed_errors: Operational outcomes for errors absorbed by
            skip-on-error steps; never persisted in checkpoints.
        metadata: Arbitrary runtime metadata.
        current_step_id: The id of the step currently being executed.
        suspended: When True the executor skips remaining steps gracefully.
        deps: Typed dependency container satisfying the
            :class:`~beddel.domain.ports.ExecutionDependencies` protocol.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    workflow_id: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    step_results: dict[str, Any] = Field(default_factory=dict)
    absorbed_errors: list[AbsorbedStepError] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    current_step_id: str | None = None
    deps: DefaultDependencies = Field(default_factory=DefaultDependencies)
    """Typed dependency container satisfying the ExecutionDependencies protocol."""


class EventType(StrEnum):
    """Observable event types emitted during workflow execution.

    Attributes:
        WORKFLOW_START: Emitted when a workflow run begins.
        WORKFLOW_END: Emitted when a workflow run completes.
        STEP_START: Emitted before a step executes.
        STEP_END: Emitted after a step completes.
        LLM_START: Emitted before an LLM call.
        LLM_END: Emitted after an LLM call completes.
        TEXT_CHUNK: Emitted for each streamed text chunk.
        ERROR: Emitted when an error occurs.
        RETRY: Emitted when a step retry is attempted.
        REFLECTION_START: Emitted when a reflection loop iteration begins.
        REFLECTION_END: Emitted when a reflection loop iteration completes.
        PARALLEL_START: Emitted when a parallel fan-out begins.
        PARALLEL_END: Emitted when a parallel fan-in completes.
        A2UI_SURFACE: Emitted when a workflow step produces an A2UI surface (interactive UI).
        A2UI_ACTION: Emitted when a user interacts with an A2UI surface
            (button click, form submit).
    """

    WORKFLOW_START = "workflow_start"
    WORKFLOW_END = "workflow_end"
    STEP_START = "step_start"
    STEP_END = "step_end"
    LLM_START = "llm_start"
    LLM_END = "llm_end"
    TEXT_CHUNK = "text_chunk"
    ERROR = "error"
    RETRY = "retry"

    REFLECTION_START = "reflection_start"
    REFLECTION_END = "reflection_end"

    PARALLEL_START = "parallel_start"
    PARALLEL_END = "parallel_end"

    CIRCUIT_OPEN = "circuit_open"
    CIRCUIT_CLOSE = "circuit_close"

    GOAL_ATTEMPT = "goal_attempt"

    CHECKPOINT = "checkpoint"

    A2UI_SURFACE = "a2ui_surface"

    A2UI_ACTION = "a2ui_action"

    # --- Reserved for future epics (not yet implemented) ---
    # SUSPENDED = "suspended"      # Epic 5: emitted when execution is suspended for HITL
    # MEMORY_READ = "memory_read"  # Epic 6: emitted when episodic memory is accessed


class BeddelEvent(BaseModel):
    """An observable event emitted during workflow execution.

    Events are the primary mechanism for monitoring and logging workflow
    progress.  Each event carries a type, an optional step reference, and
    an arbitrary data payload.

    Attributes:
        event_type: The kind of event.
        step_id: The step that produced this event, if applicable.
        data: Arbitrary event payload.
        timestamp: Unix timestamp when the event was created.
    """

    event_type: EventType
    step_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: float = Field(default_factory=time.time)


class ToolDeclaration(BaseModel):
    """Declaration of a tool available to a workflow.

    Each declaration maps a logical tool name to a Python callable target
    using ``module:function`` format.  The parser resolves targets at parse
    time via ``importlib``.

    Note: ``allowed_tools`` (security allowlist) and ``tools`` (registration)
    are orthogonal concerns.  ``allowed_tools`` restricts which tools can
    execute; ``tools`` declares where tool code lives.  A tool can be
    registered via ``tools`` but blocked by ``allowed_tools``.

    Attributes:
        name: Logical name used to reference this tool in the workflow.
        target: Import path in ``module:function`` format.
    """

    name: str
    target: str


# ---------------------------------------------------------------------------
# MCP server declarations  (AD-21, AD-3)
# ---------------------------------------------------------------------------

# Server key: snake_case, like every other workflow field.  The key must not
# contain ``:`` because ``<server key>:<tool>`` is the qualified tool name.
_MCP_SERVER_KEY_PATTERN = r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$"

# ``transport`` and ``authorization`` are NAMES resolved outside the core (an
# adapter registered by the composition root, an authorization method known to
# the MCP protocol kit).  The model never enumerates them; it only requires a
# short lowercase identifier, which keeps token-looking values (mixed case,
# long, punctuation, spaces) out of the workflow.
_MCP_NAME_PATTERN = r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$"
_MCP_NAME_MAX_LENGTH = 32
_MCP_ENDPOINT_MAX_LENGTH = 2048
_MCP_ENDPOINT_SCHEMES = frozenset({"http", "https"})
_MCP_ENTRY_FIELDS = frozenset({"transport", "endpoint", "authorization"})
# Policy blocks the YAML path does not enforce.  They are refused instead of
# being ignored, so a workflow never runs without a policy it declares.
_UNSUPPORTED_POLICY_KEYS = ("approval", "pii", "state_store")
_MCP_SERVER_KEY_RE = re.compile(_MCP_SERVER_KEY_PATTERN)


def _reject_unsupported_policy_keys(data: Any) -> Any:
    # The message names a key from the fixed list above, never user text.
    if isinstance(data, Mapping):
        for key in _UNSUPPORTED_POLICY_KEYS:
            if key in data:
                raise ValueError(
                    f"{key}: not supported in workflow YAML by this SDK version; remove the key"
                )
    return data


_MCPServerKey = Annotated[str, StringConstraints(pattern=_MCP_SERVER_KEY_PATTERN)]
_MCPName = Annotated[
    str,
    StringConstraints(pattern=_MCP_NAME_PATTERN, max_length=_MCP_NAME_MAX_LENGTH),
]


def _close_mcp_servers_key_set(schema: dict[str, Any]) -> None:
    """Make the generated schema reject server keys outside the key pattern.

    Pydantic renders a pattern-constrained mapping key as ``patternProperties``
    alone, which JSON Schema validators read as "keys that do not match are
    unconstrained".  The model rejects them, so the schema must too.
    """
    for branch in schema.get("anyOf", []):
        if branch.get("type") == "object":
            branch["additionalProperties"] = False


class MCPServerDeclaration(BaseModel):
    """Non-secret connection data for one MCP server a workflow may call.

    The three fields below are the whole entry; any other key (``headers``,
    ``env``, ``args``, ...) is rejected.  Credentials are never part of a
    workflow: they are resolved and stored outside it by the MCP protocol kit.
    No validation message produced here interpolates the offending value.

    Attributes:
        transport: Name of the client adapter the execution surface registers
            for this server.  The model validates the shape of the name only;
            it does not enumerate transports.
        endpoint: Absolute http or https URL of the server.  It carries no
            userinfo, no query string and no fragment, so no credential can
            travel in it.  Requiring HTTPS except on loopback is the job of
            the MCP protocol kit, not of this model.
        authorization: Name of the authorization method the MCP protocol kit
            resolves.  It is a name only, never a token or any other secret;
            the model validates the shape of the name and does not enumerate
            methods.
    """

    # ``extra="forbid"`` is the backstop; ``_reject_unknown_keys`` fires first so
    # the error location never contains the rejected key.  ``hide_input_in_errors``
    # keeps the input out of the error text when this model is validated directly.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    transport: _MCPName = Field(
        description="Name of the client adapter registered for this server.",
    )
    endpoint: str = Field(
        max_length=_MCP_ENDPOINT_MAX_LENGTH,
        description="Absolute http(s) URL of the server; no userinfo, query string or fragment.",
    )
    authorization: _MCPName = Field(
        description="Name of the authorization method; never a token or secret.",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_unknown_keys(cls, data: Any) -> Any:
        # Pydantic's own "extra inputs" error puts the offending KEY NAME in the
        # error location, so a credential used as a key would be echoed.  Refuse
        # it here with a fixed message and a location that stops at the entry.
        if isinstance(data, Mapping) and not data.keys() <= _MCP_ENTRY_FIELDS:
            raise ValueError("entry accepts only transport, endpoint and authorization")
        return data

    @field_validator("endpoint")
    @classmethod
    def _validate_endpoint(cls, value: str) -> str:
        # Every message is a fixed string: ``value`` is never interpolated, so
        # a credential pasted into the endpoint cannot be echoed back.
        if not value.isascii() or not value.isprintable() or " " in value or "\\" in value:
            raise ValueError(
                "endpoint must be an ASCII URL without whitespace, control characters "
                "or backslashes"
            )
        # Strictest rule: ANY query string or fragment is refused, not a closed
        # list of "credential-like" parameter names.  A deny-list is bypassed by
        # a renamed parameter, and an MCP endpoint is a fixed URL whose
        # authorization comes from the ``authorization`` method, never from it.
        if "?" in value or "#" in value:
            raise ValueError("endpoint must not carry a query string or a fragment")
        try:
            parts = urlsplit(value)
            _ = parts.port  # raises ValueError for a malformed or out-of-range port
        except ValueError:
            raise ValueError("endpoint must be a well-formed absolute URL") from None
        if "@" in parts.netloc:
            raise ValueError("endpoint must not carry userinfo")
        if not parts.scheme or not parts.hostname:
            raise ValueError("endpoint must be an absolute URL with a scheme and a host")
        if parts.scheme.lower() not in _MCP_ENDPOINT_SCHEMES:
            raise ValueError("endpoint scheme must be http or https")
        return value


class Workflow(BaseModel):
    """Top-level workflow definition parsed from YAML.

    A workflow is an ordered sequence of steps with optional metadata and
    an input schema for validation.

    Attributes:
        id: Unique identifier for the workflow.
        name: Human-readable workflow name.
        description: Optional longer description.
        version: Semantic version string for the workflow definition.
        input_schema: Optional JSON-Schema-style dict for input validation.
        steps: Ordered list of steps to execute.
        metadata: Arbitrary metadata attached to the workflow.
        allowed_tools: Optional allowlist of tool names permitted in this
            workflow.  When ``None``, all registered tools are allowed.
        tools: Optional list of inline tool declarations.  Each entry maps
            a logical name to a ``module:function`` target resolved at parse
            time.  When ``None``, no inline tools are declared.
        mcp_servers: Optional map from server name (snake_case) to the
            non-secret connection data of an MCP server the workflow may call.
            Each entry accepts exactly ``transport``, ``endpoint`` and
            ``authorization``.  When ``None``, no MCP server is declared.
    """

    # Validation errors of this model never carry the offending input in their
    # text (``input_value=...``), so a secret written into ``mcp_servers`` is not
    # echoed by the error or by the traceback chain built from it.  Pydantic reads
    # this setting from the model being validated, not from nested models.
    model_config = ConfigDict(hide_input_in_errors=True)

    id: str
    name: str
    description: str = ""
    version: str = "1.0"
    input_schema: dict[str, Any] | None = None
    steps: list[Step]
    metadata: dict[str, Any] = Field(default_factory=dict)
    allowed_tools: list[str] | None = None
    tools: list[ToolDeclaration] | None = None
    requires_kits: list[str] | None = None
    mcp_servers: dict[_MCPServerKey, MCPServerDeclaration] | None = Field(
        default=None,
        json_schema_extra=_close_mcp_servers_key_set,
    )

    @field_validator("mcp_servers", mode="before")
    @classmethod
    def _validate_mcp_server_keys(cls, value: Any) -> Any:
        # Pydantic's own key-pattern error puts the offending KEY in the error
        # location, so a credential used as a server key would be echoed.  Refuse
        # it here with a fixed message and the location ``mcp_servers`` only.
        if isinstance(value, Mapping) and not all(
            isinstance(key, str) and _MCP_SERVER_KEY_RE.fullmatch(key) for key in value
        ):
            raise ValueError("server keys must be snake_case")
        return value

    @model_validator(mode="before")
    @classmethod
    def _reject_policy_keys(cls, data: Any) -> Any:
        return _reject_unsupported_policy_keys(data)


# ---------------------------------------------------------------------------
# Deferred model rebuilds — required for forward references and self-
# referential types (ExecutionStrategy → Step, Step → Step).
# ---------------------------------------------------------------------------
ExecutionStrategy.model_rebuild()
Step.model_rebuild()
