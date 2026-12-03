# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-03

### Breaking
- **`beddel init --provider` is required.** It no longer defaults to `gemini`; run `beddel init --provider <gemini|litellm|adk> --yes`.
- **`approval`, `pii` and `state_store` in a workflow or step are refused with BEDDEL-PARSE-002** (fail-closed) instead of being ignored, because this SDK version does not enforce them from YAML. Other unknown keys still parse, and the workflow schema is unchanged.

### Added

- `beddel/serve/` tier: `IAgentRuntimeAdapter` protocol, `VertexAgentEngineAdapter`, `AgentInfo`/`ChatChunk` models, FastAPI route injection, bundled sidebar HTML
- `beddel run` records skip-on-error outcomes as `absorbed_errors` in executor results and `_absorbed_errors` or an `[absorbed errors]` block in CLI output; skip warnings carry only the step id and error code, with uncoded errors registered as `BEDDEL-EXEC-051`.
- Interactive kit discovery: `beddel kit install` (no args) triggers interactive browse via sparse-checkout from GitHub registry
- Kit discovery registry: HTTP-first resolution via pre-generated `registry.json`, git sparse-checkout fallback, CI generator action
- `--json` flag wired for kit discovery output
- YAML flows: `code-review-claude.yaml`, `run-claude-vertex.yaml`, `sum-two-numbers.yaml`
- MCP servers declared in `mcp_servers` are composed by `beddel run` before the first step executes: each server a step names is validated, its client is built from the `protocol-mcp-kit` adapter registered for its transport, and the kit is imported from the one location that `--kit` and `kits_paths` name. A composition failure stops the run with the new error code `BEDDEL-EXEC-050` (`EXEC_COMPOSITION_FAILED`) and a stable `details["reason"]`; no value of `mcp_server`, `tool`, `endpoint` or `arguments` is echoed.
- MCP clients are connected at first use and closed when the run ends (success, failure or cancellation), once each; a failing `disconnect` neither masks the original error nor stops the others. Each `disconnect` is bounded to 5 seconds, relying on cooperative cancellation (a `disconnect` that swallows the cancellation and keeps running is not interrupted): a client that does not answer in time is logged (server key and exception class name only) and abandoned, and the remaining clients are still closed.
- MCP tool steps run on one timeout budget: the `timeout` of a step now covers schema discovery (`list_tools`) and the call together. Discovery that outlasts the budget fails with `BEDDEL-PRIM-303` before any call is made, the call receives only the time discovery left, and a cached discovery costs none of it.
- `ToolPrimitive(schema_validator=...)` and `register_builtins(registry, mcp_schema_validator=...)`: the schema validator for `validate_schema` is supplied by the composition root from the same kit import as the client adapter.

### Removed

- `beddel/adapters/a2a_server.py` — migrated to `agent-a2a-kit` (Story K1.14)

### Changed

- `beddel validate` and `beddel run` print one line per schema error with its code, field and message, below the unchanged first line.
- `beddel init --force` only recreates the database; it no longer deletes the kits directory when the kits were found elsewhere.
- `beddel init` labels `--kits-dir` as the download target. `beddel init` and the `beddel launch` setup create that directory only when they download into it, record it as `kits_paths` only when the kits end up there, and use a directory that already holds every kit without a download.
- The test suite runs with a temporary `HOME` and `XDG_CONFIG_HOME` and without any `*_API_KEY` or `*_TOKEN` variable, so it no longer writes `~/.config/beddel/index.db`.
- The README documents the one quality-gate command under Contributing, a recipe for reading `beddel run --json-output` and its exit code on a server or in a container, and the open limitations in one table.
- The package Documentation URL points at the GitHub README.
- A2A client modernized to SDK v1 patterns (Story K1.15)
- The supported Python floor is now 3.12: `requires-python = ">=3.12"`, ruff `target-version = "py312"`, mypy `python_version = "3.12"`, and the lock file resolves for 3.12 and newer.
- CLI launch tests updated for async server pattern
- **Behavior change for MCP tool steps, also for direct library use:** an MCP tool is admitted only by its exact qualified name `<mcp_server>:<tool>` in `allowed_tools` (no bare tool name, no wildcard, no case folding, no suffix rule). A workflow that declares `mcp_servers` must define `allowed_tools`, and an MCP step that reaches the tool primitive without an allowlist is now refused with `BEDDEL-PRIM-304` (`PRIM_TOOL_NOT_ALLOWED`) instead of running unrestricted. Local tool steps are unchanged.
- The quality gate no longer deselects `tests/primitives/test_tool.py::TestMCPSchemaValidation`.

### Fixed

- `beddel init` works on an `index.db` whose `kit_index` table was created by `IndexStore`: it writes `discovered_at` and `updated_at` itself.
- `beddel init` reports a `kit.yaml` that is not valid YAML by its path and exits 1 through "Some kits failed", without a traceback.
- `beddel init` no longer overwrites the global `kits_paths` when the kits come from `BEDDEL_KIT_PATHS` or from a configured `kits_paths`.
- `beddel kit install --json` prints only the JSON array on stdout; the progress line goes to stderr.
- `beddel init` installs the Python dependencies of kits that are already present, and keeps a requirement specifier that contains a comma as one requirement.
- `beddel connect dev` works without `auth-github-kit`.
- `beddel connect dev` exits on SIGTERM and SIGINT.
- The missing-dependency hint names the init command, `beddel init --provider <name> --yes`.
- The bundled flows use `gemini-3.5-flash-lite` instead of a retired Gemini model.
- `VertexAgentEngineAdapter`: migrate to new Client API object model (`agent.api_resource.name` instead of `agent.resource_name`). Fixes "Error loading agents" in sidebar (AttributeError on vertexai SDK ≥1.148)
- `VertexAgentEngineAdapter.chat()`: session creation and streaming migrated from agent-level methods to client service methods (`client.agent_engines.create_session`, `client.agent_engines._stream_query`)
- MCP error codes are preserved: a Beddel `MCPError` raised by a client keeps its code (`BEDDEL-MCP-600` to `BEDDEL-MCP-605`) when it leaves the tool primitive instead of being re-wrapped as `BEDDEL-PRIM-301`. The `call_tool` timeout keeps `BEDDEL-PRIM-303`.
- `validate_schema` on an MCP tool step no longer imports the kit through a path computed from the package location (which did not exist in the monorepo layout); the validator comes from the composition root, and a missing validator is reported with its own message instead of as a missing `jsonschema`.

### Security

- MCP tool calls: a non-Beddel exception from a client or from tool discovery is wrapped with a fixed message carrying only the exception class name and the step id, and the original exception is neither chained as `__cause__` nor as `__context__`; no raw transport exception text is copied into the message or the details. Beddel errors raised by a kit (for example `BEDDEL-MCP-603`) pass through unchanged, so their messages remain the kit's responsibility.

## [0.1.11] - 2026-07-21

### Breaking
- **Pydantic minimum lowered** from `>=2.13` to `>=2.12.5,<3`. All existing APIs remain compatible. Enables `kimi-agent-sdk==0.0.5` co-installation.

### Added
- Coordination Strategy Registry: kit-loaded `ICoordinationStrategy` instances injected into `ExecutionDependencies`, resolved by `CallAgentPrimitive` (Story K1.17)
- `agent-kimi-kit` security architecture (§40.11): CVE mitigations, container isolation, tool restriction, approval hardening
- `production-agent.yaml` bundled config: disables Shell, ReadMediaFile, FetchURL, SearchWeb
- `agent_config.py`: `get_production_agent_file()` helper
- Integration tests against real `kimi-agent-sdk==0.0.5` (signature validation)
- `agent-kimi-kit` Config factory: `build_kimi_config()` returns validated SDK `Config` object with 100K context default (Story K10C.1)

### Changed
- `agent-kimi-kit` adapter: `Session.create()` no longer passes `sandbox_mode` (unsupported in SDK 0.0.5); `work_dir` now uses `KaosPath` instead of `str`
- `agent-kimi-kit` default `approval_mode` changed from `"auto"` to `"manual"` (deny-by-default)
- Kit dependency constraints updated:
  - `provider-kimi-kit`: `openai==1.82.0` → `openai>=1.50,<3`
  - `provider-litellm-kit`: `litellm>=1.40,<1.82.7` → `litellm>=1.93,<2`
  - `observability-langfuse-kit`: `langfuse>=2.0` → `langfuse>=2.60.10,<3`
  - `auth-firebase-kit`: `pydantic>=2.13,<3` → `pydantic>=2.12.5,<3`

### Fixed
- `agent-kimi-kit` API incompatibility with real `kimi-agent-sdk==0.0.5` (TypeError on `sandbox_mode`)
- `resolve_sandbox()` marked deprecated (retained for input validation only)
- `DefaultDependencies`: forward `coordination_strategy_registry` in executor + child contexts

### Security
- CVE-2026-25046 (kimi-agent-sdk): documented exception — dev-only scripts, not runtime
- CVE-2026-25990 (Pillow via kimi-cli): mitigated by disabling ReadMediaFile in production agent config
- litellm floor raised to >=1.93 (above CVE-2026-42208/42271 fixes)
- langfuse pinned to v2 (<3) — adapter uses v2 API

## [0.1.9] - 2026-05-07

### Breaking

- **Removed all pip extras** (`[default]`, `[dev]`, `[bridge-adk]`, `[provider-gemini]`). `pip install beddel` now installs ONLY the slim core (3 deps: `pydantic>=2.13,<3`, `pyyaml>=6.0`, `click>=8.0`). Kit capabilities (LiteLLM, FastAPI, OpenTelemetry, etc.) are installed on demand via `beddel init` and `beddel kit install <kit-name>`.
- **Migration:** replace `pip install "beddel[default]"` with `pip install beddel && beddel init`. Pip silently ignores unknown extras, so commands referencing removed extras will install the slim core but leave you without kits — run `beddel init` to provision them.
- **Developers:** replace `pip install -e ".[dev]"` with `pip install -r src/beddel-py/requirements-dev.txt` (installs pytest, ruff, mypy, types-jsonschema, build, twine, plus beddel in editable mode).
- CLI error guards now say `"Install missing kits: beddel init"` instead of suggesting a pip extra.

### Changed

- `pydantic` dependency range bumped from `>=2.0` to `>=2.13,<3` (both SDK and gateway) to honor Story K2.1 AC #7.

## [0.1.8] - 2026-04-07

### Changed

- Public API surface reduction: `__all__` reduced from 93 to ~40 symbols, deprecation warnings for moved symbols
- CLI import guards: helpful error messages for missing optional kits
- Source tree documentation sync: remove phantom entries from architecture docs
- Error code registry cleanup: resolve range overlaps, add comprehensive range tests
- README test count update

### Removed

- `beddel/integrations/` directory deleted, CLI redirected to kit adapters
- Empty `tests/integrations/` scaffold deleted
- Stale imports fixed in `serve-fastapi-kit`
- Architecture docs updated to reflect kit boundary enforcement

### Added

- `py.typed` markers for all kits
- Kit READMEs and authoring guide
- `--json` CLI output flag
- Click dependency deduplication
- Integration test: import guard for `beddel run`

## [0.1.7] - 2026-04-06

### Fixed

- Include `kits/__init__.py` in build artifacts

## [0.1.6] - 2026-04-05

### Fixed

- Include bundled kits in both sdist and wheel distributions

## [0.1.5] - 2026-04-05

### Fixed

- Include bundled kits in wheel distribution

## [0.1.4] - 2026-04-04

### Added

- HOTL approval gates: `IApprovalGate` port, `ApprovalPolicy`/`ApprovalResult`/`ApprovalStatus` models, `InMemoryApprovalGate` + `ConfigurableApprovalGate` adapters, CIBA async flow, `on_approval_requested`/`on_approval_received` lifecycle hooks
- Bundled kits: 7 kit directories in `[default]` extra, 3-path discovery (bundled/local/global), `kit list` SOURCE column, graceful degradation for missing deps
- PII tokenization: `IPIITokenizer` port, `TokenMap`/`PIIPattern` models, `RegexPIITokenizer` adapter (4 default patterns), `PIIMiddleware` LLM wrapper
- State persistence: `IStateStore` port, `JSONFileStateStore` + `InMemoryStateStore` adapters, `InterruptibleContext` checkpoint/restore
- Episodic memory: `IMemoryProvider` port, `MemoryEntry`/`Episode` models, `InMemoryMemoryProvider` adapter, `CompositeMemoryProvider` with async buffering
- Knowledge architecture: `IKnowledgeProvider` port, `KnowledgeEntry`/`KnowledgeSource` models, `YAMLKnowledgeAdapter`
- Decision-centric runtime: `Decision` dataclass, `IDecisionStore` port, `InMemoryDecisionStore` adapter, `DecidePrimitive`, `on_decision` hook, Langfuse integration
- Multi-agent coordination: `ICoordinationStrategy` port, `CoordinationTask`/`CoordinationResult` models, `SupervisorStrategy`, `HandoffStrategy`, `ParallelDispatchStrategy` (merge/first/vote)
- Event-driven execution: `TriggerConfig`/`TriggerEvent` models, `EventDrivenExecutionStrategy`, `WebhookTriggerHandler`, `ScheduleTriggerHandler` (interval+cron), `SSETriggerHandler`
- Skill composition: `SkillReference` model, `SkillResolver` with version constraints, `call-agent` skill invocation, `SKILL.md` export metadata
- Adapter auto-discovery: `load_kit_adapters()`, `_build_adapter_registries()`, dynamic adapter discovery in `run`/`serve` commands
- `serve-mcp-kit`: expose YAML workflows as MCP tools
- `beddel serve --mcp` CLI command
- CLI auth browser handoff: token exchange + conditional browser open
- SSE connect channel: CLI listen mode, dashboard relay, workflow dispatch
- GitHub OAuth web flow with CSRF protection (`state` parameter) and `redirect_uri` validation
- `beddel.setup()` for Python API kit paths
- Kit install from GitHub repositories

### Changed

- Legacy `WorkflowExecutor` constructor removed, 133 test instantiations migrated to `deps=` pattern
- Spec contracts, exports, constants, and type safety fixes across codebase
- Stale docstrings and legacy code cleaned up (8 audit tasks)
- SDK CLI dashboard decoupling: dead code removed, `connect` command wired
- Connect URL parameterized: `--url` flag required
- `click` moved to core dependencies, meta-extras removed
- README synced with Epics 1–7 + hero banner

### Removed

- Kit-bound adapters from public API
- Deprecated adapter import shim
- 14 orphan test stubs migrated to kits

## [0.1.3] - 2026-04-01

### Added

- Kit manifest model (SolutionKit) with Pydantic validation
- Kit bootstrap loader with dependency validation
- Kit namespace resolution with collision detection
- Taxonomy formalization (7 kit categories)
- Backward compatibility layer for pre-kit imports
- Reference kit: software-development-kit
- Core SDK slimmed to pydantic+pyyaml+click only
- 14 solution kits extracted from monolith (4 agent, 1 provider, 2 observability, 1 serve, 1 protocol, 1 auth, 4 tools)
- Kit dependency declaration with multi-language targets
- `beddel kit export` CLI (skill, kit, mcp, endpoint formats)
- Cross-language kit spec: JSON Schema, port contracts, validation fixtures
- ADR-0008: Kit ecosystem decomposition strategy

### Changed

- All adapter imports now use kit module paths (e.g., `from beddel_provider_litellm.adapter import LiteLLMAdapter`)
- `discover_builtin_tools()` returns empty dict — all tools in kits
- Package-level `from beddel.adapters import X` emits DeprecationWarning

### Removed

- All adapter source files from `beddel/adapters/` (moved to kits)
- All tool implementations from `beddel/tools/` (moved to kits)
- `httpx` from core dependencies

## [0.1.2] - 2026-03-XX

### Added

- Dashboard remote access: GitHub OAuth device flow (`beddel connect`)
- Dashboard token validation middleware
- Cloudflare Tunnel setup for Lightsail VPS
- CLI token injection for authenticated requests
- OpenClaw agent adapter (Gateway HTTP API)
- Claude agent adapter (claude-agent-sdk)
- Codex agent adapter (Docker subprocess)
- Langfuse tracer adapter
- Model tier selection and effort control
- Cost controls and budget enforcement
- Dashboard agent adapter pipeline views
- Kit manifest model: dependencies, targets, KitLanguageTarget
- Kit CLI: `beddel kit install`, `beddel kit list`

## [0.1.1] - 2026-03-XX

### Added

- CLI runner with dependency wiring (`beddel run`, `beddel validate`, `beddel serve`)
- FastAPI serve command with tool registration
- Tool execution safety baseline (SafeSubprocessRunner)
- Builtin tool library: file (read/write), shell (exec), gates (pytest, ruff, mypy), http (request)
- IContextReducer wired into chat primitive for context windowing
- Per-step primitive filtering and registry unregister
- Function calling / tool-use loop for LLM primitives
- Streaming execution strategy delegation (execute_stream)
- Thread-safe hook registration
- Reflection loops (generate-evaluate-refine cycles)
- Parallel execution (fan-out/fan-in with concurrency limits)
- Advanced parallel: dependency graphs, partial failure, result aggregation
- Circuit breaker pattern for provider resilience
- Conditional branching (if/then/else at step level)
- Goal-oriented execution loops (loop-until-outcome)
- Durable execution: event sourcing port + in-memory store
- Durable execution: SQLite store with exactly-once semantics
- MCP client: stdio transport
- MCP client: SSE transport with tool discovery
- Solution Kit subsystem: kit.yaml manifest, discover_kits(), load_kit(), namespace resolution

## [0.1.0] - 2026-03-19

### Added

- Adaptive core engine: YAML parser, variable resolver, workflow executor
- Five execution strategies: fail, skip, retry (with exponential backoff), fallback, delegate
- Seven built-in primitives: llm, chat, output-generator, guardrail, call-agent, tool, agent-exec
- LiteLLM adapter for multi-provider LLM access (100+ providers)
- OpenTelemetry adapter with three-level span nesting and token usage tracking
- Lifecycle hooks: workflow/step start/end, error, retry events
- FastAPI integration with SSE streaming
- CLI: validate, run, serve, list-primitives, version
- Hexagonal architecture with strict port/adapter separation
- Pydantic 2.x model validation
- Strict mypy type checking
