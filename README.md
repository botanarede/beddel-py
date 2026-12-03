<p align="center">
  <img src="https://raw.githubusercontent.com/botanarede/beddel-py/main/assets/hero-banner-github-py.png" alt="Beddel — Declarative YAML-based AI Workflow Engine" width="100%">
</p>

[![PyPI version](https://img.shields.io/pypi/v/beddel.svg)](https://pypi.org/project/beddel/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Pydantic v2](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/pydantic/pydantic/main/docs/badge/v2.json)](https://docs.pydantic.dev/)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-orange.svg)]()

Declarative YAML-based AI workflow engine for Python.

```yaml
steps:
  - id: greet
    primitive: llm
    config:
      model: gemini-3.5-flash-lite
      prompt: "Say hello and share a fun fact about $input.topic"
      temperature: 0.7
```

```bash
beddel run workflow.yaml -i topic=astronomy
```

New here? Start with the [Quickstart](#quickstart-from-a-github-clone): five commands, no API key.

## Without Beddel vs With Beddel

<table>
<tr><th>Without (pure Python)</th><th>With Beddel (YAML + 3 lines)</th></tr>
<tr>
<td>

```python
import asyncio
from litellm import acompletion


async def pipeline(topic):
    # Step 1: research
    r1 = await acompletion(
        model="gemini/gemini-3.5-flash-lite",
        messages=[{"role": "user", "content": f"Research {topic}"}],
    )
    # Step 2: summarize (retry logic)
    for attempt in range(3):
        try:
            r2 = await acompletion(
                model="gemini/gemini-3.5-flash-lite",
                messages=[
                    {"role": "user", "content": f"Summarize: {r1.choices[0].message.content}"}
                ],
            )
            break
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(2**attempt)
    return r2.choices[0].message.content
```

</td>
<td>

```yaml
steps:
  - id: research
    primitive: llm
    config:
      model: gemini-3.5-flash-lite
      prompt: "Research $input.topic"

  - id: summarize
    primitive: llm
    config:
      model: gemini-3.5-flash-lite
      prompt: "Summarize: $stepResult.research.content"
    execution_strategy:
      type: retry
      retry:
        max_attempts: 3
        backoff_base: 2.0
```

</td>
</tr>
</table>

The YAML version gets you retry with backoff, tracing, lifecycle hooks, and streaming — for free.


## Prerequisites

- Python 3.12 or newer.
- git on both paths: `beddel init` uses it to fetch the kits.
- For the GitHub clone path: [uv](https://docs.astral.sh/uv/getting-started/installation/) 0.13 or newer.
- For the PyPI path: pip, which `python3 -m venv` provides.
- An API key only for the [LLM example](#llm-example): a free Gemini key from [Google AI Studio](https://aistudio.google.com/apikey). The quickstarts need no key.

## Quickstart: from PyPI

> Needs a `beddel` release newer than 0.1.11. Until it is published, use the GitHub clone path below.

`beddel init --provider gemini --yes` needs three kits (`serve-fastapi-kit`, `ag-ui-kit`, `provider-gemini-kit`). It uses the first place that holds all three: the `BEDDEL_KIT_PATHS` environment variable, then the first `kits_paths` entry of a `.beddel.json` in the working directory or a parent or, when no `.beddel.json` declares `kits_paths`, of the global config `~/.config/beddel/config.json`, then `--kits-dir` itself (default `~/.config/beddel/kits`); otherwise it sparse-clones them from the `main` branch of [github.com/botanarede/beddel](https://github.com/botanarede/beddel) into `--kits-dir`. When the kits end up in `--kits-dir`, init records it as `kits_paths` in the global config, unless a `.beddel.json` declares `kits_paths`. It installs their Python dependencies into the active environment and creates a SQLite registry in `~/.config/beddel/`. `--provider` is required, and `--yes` only skips the confirmation prompt.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install beddel
beddel init --provider gemini --yes
cat > hello-nollm.yaml <<'EOF'
id: hello-nollm
name: Hello without an LLM
steps:
  - id: greet
    primitive: output-generator
    config:
      template: "hello $input.who"
      format: text
EOF
beddel run hello-nollm.yaml -i who=Ana
```

## Quickstart: from a GitHub clone

`uv run beddel init --provider gemini --yes` does the same as on the PyPI path: it sparse-clones the three kits from the `main` branch of [github.com/botanarede/beddel](https://github.com/botanarede/beddel) into `~/.config/beddel/kits` and installs their Python dependencies into the clone's `.venv`.

```bash
git clone https://github.com/botanarede/beddel-py.git && cd beddel-py
uv sync --locked
uv run beddel init --provider gemini --yes
cat > hello-nollm.yaml <<'EOF'
id: hello-nollm
name: Hello without an LLM
steps:
  - id: greet
    primitive: output-generator
    config:
      template: "hello $input.who"
      format: text
EOF
uv run beddel run hello-nollm.yaml -i who=Ana
```

The last command prints:

```text
[greet]
hello Ana
```

The examples below use `uv run beddel` from the clone. From a PyPI install, drop the `uv run` prefix.

## Next steps

Serve the flow over HTTP and check the health endpoint (start-up can take 15 seconds or more):

```bash
uv run beddel serve --host 127.0.0.1 --port 8000 -w hello-nollm.yaml
curl http://127.0.0.1:8000/health    # in a second terminal
```

Open the browser flow runner at `http://localhost:8080`, which lists the bundled example flows (`hello`, `sum-two-numbers`, `create-workflow`). Those flows call Gemini, so they need the key from the [LLM example](#llm-example):

```bash
uv run beddel launch                 # add --no-browser on a remote or SSH host
```

## LLM example

Export your key, write a one-step `llm` flow and run it:

```bash
export GOOGLE_API_KEY="your-key-here"
cat > workflow.yaml <<'EOF'
id: hello-llm
name: Hello with Gemini
requires_kits:
  - provider-gemini-kit
input_schema:
  type: object
  properties:
    topic: { type: string }
  required: [topic]
steps:
  - id: greet
    primitive: llm
    config:
      model: gemini-3.5-flash-lite
      prompt: "Say hello and share one fun fact about $input.topic"
EOF
uv run beddel run workflow.yaml -i topic=astronomy
```

`provider-gemini-kit` reads `GOOGLE_API_KEY` first. `GEMINI_API_KEY` is accepted when `GOOGLE_API_KEY` is unset. With neither set, the kit falls back to Vertex AI Application Default Credentials. The `model` is the raw Gemini model id, with no `gemini/` prefix.

## Run on a server or in a container

On a VPS, a container or a disposable VM, install Beddel with either quickstart, run `beddel init` once, and read each run's result as JSON:

```bash
beddel init --provider gemini --yes
export GOOGLE_API_KEY="your-key-here"   # only for workflows with an llm step
beddel run hello-nollm.yaml -i who=Ana --json-output > result.json 2> run.log
echo "exit=$?"
```

With `--json-output`, stdout holds only one JSON object: one key per step id, plus `_absorbed_errors` when a step's `skip` strategy absorbed a failure. Warnings and errors go to stderr. Exit code 0 means the workflow finished. On a failure the exit code is non-zero (1 for an invalid workflow, an invalid input or a failed step; 2 for a command-line usage error), stdout is empty, and stderr holds the error message, for example `Execution error [BEDDEL-EXEC-002]: ...`. The output is the same without a terminal, and after `beddel init --yes` no command asks a question. `beddel kit install --json` prints the kit list on stdout the same way.

## Python usage

Save this as `snippet.py` next to the `workflow.yaml` of the LLM example and run `uv run python snippet.py`:

```python
import asyncio
from pathlib import Path

import beddel

beddel.setup()  # puts the kits installed by `beddel init` on sys.path

from beddel.domain.executor import WorkflowExecutor
from beddel.domain.models import DefaultDependencies
from beddel.domain.parser import WorkflowParser
from beddel.domain.registry import PrimitiveRegistry
from beddel.primitives import register_builtins
from beddel_provider_gemini.adapter import GeminiLLMProvider


async def main() -> None:
    workflow = WorkflowParser.parse(Path("workflow.yaml").read_text())
    registry = PrimitiveRegistry()
    register_builtins(registry)
    deps = DefaultDependencies(llm_provider=GeminiLLMProvider())
    executor = WorkflowExecutor(registry, deps=deps)
    result = await executor.execute(workflow, inputs={"topic": "astronomy"})
    print(result["step_results"]["greet"]["content"])


asyncio.run(main())
```

Call `beddel.setup()` before importing a kit module such as `beddel_provider_gemini`. The CLI commands do this for you.

## Contributing

```bash
git clone https://github.com/botanarede/beddel-py.git && cd beddel-py
uv sync --locked && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q
```

The second line is the whole quality gate: it installs the package in editable mode with the locked dev tools (`pytest`, `ruff`, `mypy`), then runs lint, format check, type check and tests, and exits 0 only when all pass. Contributions welcome. Open an issue to discuss before submitting a PR.

## Why Beddel

- Write workflows in YAML, not hundreds of lines of Python
- 7 compositional primitives cover most AI workflow patterns
- 100+ LLM providers via [LiteLLM](https://docs.litellm.ai/) — OpenAI, Gemini, Anthropic, Bedrock, Ollama, and more
- Adaptive execution: branching, retry, reflection loops, parallel, circuit breaker, goal-oriented, durable (SQLite exactly-once)
- Solution Kit ecosystem — slim core (3 pip deps), isolated kits for adapters, tools, and integrations
- OpenTelemetry + Langfuse tracing with per-step token tracking
- Enterprise safety: state persistence, episodic memory
- Multi-agent coordination, event-driven execution, skill composition
- MCP client (stdio + SSE) for tool discovery and invocation
- Hexagonal architecture — swap adapters without touching domain logic

## Primitives

Seven built-in primitives that compose into complex agent behaviors:

| Primitive | Description |
|-----------|-------------|
| `llm` | Single-turn LLM invocation with streaming |
| `chat` | Multi-turn conversation with context windowing |
| `output-generator` | Template-based rendering (JSON, Markdown, text) |
| `guardrail` | Input/output validation with 4 failure strategies (raise, return_errors, correct, delegate) |
| `call-agent` | Nested workflow invocation with depth tracking |
| `tool` | External function invocation (sync and async) |
| `agent-exec` | Unified agent adapter delegation (OpenClaw, Claude, Codex, Kiro CLI) |

## Variable System

Three built-in namespaces plus custom registration:

```yaml
prompt: "Tell me about $input.topic"           # runtime inputs
prompt: "Expand on $stepResult.step1.content"   # previous step outputs
prompt: "Using key $env.API_KEY"                # environment variables
```

```python
# Plug in domain knowledge, memory, or any data source
resolver.register_namespace("knowledge", my_domain_handler)
resolver.register_namespace("memory", my_memory_handler)
```

## Execution Strategies

Five strategies per step, with exponential backoff and jitter for retries:

| Strategy | Behavior |
|----------|----------|
| `fail` | Stop workflow on error (default) |
| `skip` | Log error, continue to next step |
| `retry` | Retry with exponential backoff and jitter |
| `fallback` | Execute an alternative step on failure |
| `delegate` | Delegate error recovery to agent judgment |

Plus advanced patterns: reflection loops, parallel fan-out/fan-in, circuit breaker, goal-oriented loops, and durable execution with SQLite exactly-once semantics.

## Solution Kits

Adapters, tools, and integrations are distributed as isolated solution kits:

```bash
beddel kit install                          # browse available kits interactively
beddel kit install provider-litellm-kit     # install by name (from official repository)
beddel kit install ./my-custom-kit/         # install from local directory
beddel kit install --json                   # list available kits as JSON (for CI/scripts)
beddel kit list                             # list installed kits
```

| Category | Kit | Dependencies |
|----------|-----|-------------|
| provider | `provider-litellm-kit` | litellm |
| agent | `agent-openclaw-kit` | httpx |
| agent | `agent-claude-kit` | claude-agent-sdk |
| agent | `agent-codex-kit` | — |
| agent | `agent-kiro-kit` | — |
| observability | `observability-otel-kit` | opentelemetry-api |
| observability | `observability-langfuse-kit` | langfuse |
| serve | `serve-fastapi-kit` | fastapi, sse-starlette |
| protocol | `protocol-mcp-kit` | mcp, jsonschema |
| auth | `auth-github-kit` | httpx |
| tools | `tools-file-kit`, `tools-shell-kit`, `tools-gates-kit`, `tools-http-kit` | httpx (http only) |

Each kit declares its own pip dependencies in `kit.yaml`. The `install` command handles them automatically.


## Observability

**OpenTelemetry** — Opt-in tracing with workflow, step, and primitive-level spans. Token usage tracking per step. Zero overhead when disabled.

With `observability-otel-kit` installed, pass the tracer in the same `DefaultDependencies` as the [Python usage](#python-usage) snippet:

```python
from beddel_observability_otel.adapter import OpenTelemetryAdapter

deps = DefaultDependencies(
    llm_provider=GeminiLLMProvider(),
    tracer=OpenTelemetryAdapter(service_name="my-app"),
)
executor = WorkflowExecutor(registry, deps=deps)
```

**Langfuse** — Drop-in adapter for [Langfuse](https://langfuse.com/) with token usage, latency, and cost attribution.

**Lifecycle Hooks** — 10 event callbacks for custom logging, metrics, or side effects. A hook failure is logged as a warning and ignored, so a misbehaving hook never breaks workflow execution.

## Serve Workflows as HTTP/SSE

```bash
beddel serve -w workflow.yaml --port 8000
```

Or programmatically:

```python
from pathlib import Path

import beddel

beddel.setup()

from beddel.domain.parser import WorkflowParser
from beddel_serve_fastapi.handler import create_beddel_handler
from fastapi import FastAPI

workflow = WorkflowParser.parse(Path("workflow.yaml").read_text())
app = FastAPI()
app.include_router(create_beddel_handler(workflow))
```

Endpoints: `POST /workflows/{id}` (SSE response), `GET /health`.

## Execution controls

- **Budget Enforcement** — Per-workflow cost limits with automatic model tier degradation
- **Model Tier Selection** — Declare intent (`fast`, `balanced`, `powerful`) instead of hardcoding model names
- **Multi-Agent Coordination** — Supervisor, handoff, and parallel strategies
- **Skill Composition** — Kit-based skill resolution with version constraints and governance

## CLI

```bash
# Getting started
beddel init --provider gemini --yes              # provision registry + download kits (or litellm, adk)
beddel launch                                    # open the browser flow runner
beddel launch --port 3000 --no-browser           # custom port, headless mode

# Running workflows
beddel validate workflow.yaml                    # validate YAML schema
beddel run workflow.yaml -i topic=astronomy      # execute workflow
beddel run workflow.yaml -i topic=ai --json-output  # machine-readable output
beddel serve -w workflow.yaml --port 8000        # start HTTP/SSE server
beddel serve -w workflow.yaml --mcp              # serve as MCP server (stdio; needs serve-mcp-kit)

# Kit management
beddel kit install                               # interactive discovery (browse + select)
beddel kit install provider-litellm-kit          # install from official repository
beddel kit install ./my-custom-kit/              # install from local directory
beddel kit install github:owner/repo/kits/name   # install from GitHub path
beddel kit install --json                        # list available kits as JSON (CI/scripts)
beddel kit list                                  # list installed kits
beddel kit enable <name>                         # enable a disabled kit
beddel kit disable <name>                        # disable a kit without uninstalling
beddel kit export workflow.yaml --format skill   # export as skill/kit/mcp/endpoint

# Flow management
beddel flow list                                 # list indexed flows (empty until launch or serve runs)
beddel flow enable <flow-id>                     # enable a flow
beddel flow disable <flow-id>                    # disable a flow

# Configuration
beddel config show                               # show current config values
beddel config set llm-provider gemini            # set a config key
beddel config reset                              # reset to defaults

# Utilities
beddel list-primitives                           # list registered primitives
beddel connect dev                               # local runtime for a local dashboard (no auth)
beddel connect                                   # authenticate with Beddel Cloud (needs auth-github-kit)
beddel status                                    # show connection status (needs auth-github-kit)
beddel version                                   # print version
```

`beddel init` installs `serve-fastapi-kit`, `ag-ui-kit` and the provider kit only. `serve-mcp-kit` and `auth-github-kit` are separate kits.

## Architecture

Hexagonal Architecture (Ports & Adapters) with a Solution Kit ecosystem. The domain core never imports from adapters — all external dependencies flow through port interfaces.

```
┌─────────────────────────────────────────────┐
│           Ecosystem Patterns                 │
│  Decisions · Coordination · Events · Skills  │
├─────────────────────────────────────────────┤
│           Enterprise Safety                  │
│  State · Memory · Knowledge                  │
├─────────────────────────────────────────────┤
│            Solution Kits (kits/)             │
│  provider-litellm · agent-openclaw/claude/   │
│  codex/kiro · observability-otel/langfuse    │
│  serve-fastapi · protocol-mcp · auth-github  │
│  tools-file/shell/gates/http                 │
├─────────────────────────────────────────────┤
│            Compositional Primitives          │
│  llm · chat · output · guardrail · tool      │
│  call-agent · agent-exec                     │
├─────────────────────────────────────────────┤
│          Adaptive Execution Engine           │
│  Sequential · Reflection · Parallel          │
│  Circuit Breaker · Goal-Oriented · Durable   │
├─────────────────────────────────────────────┤
│              Domain Core                     │
│  Parser · Resolver · Executor · Registry     │
│  Models · Ports · Kit Discovery              │
└─────────────────────────────────────────────┘
```

## Recent changes

**Agent Engine Sidebar** — Chat with deployed Vertex AI agents directly from `beddel launch`. Collapsible sidebar panel with ADC authentication and streaming responses. Requires a deployed agent on Vertex AI Agent Engine.

**ADC-First Authentication** — The Gemini provider now defaults to Application Default Credentials (Vertex AI) when no API key is set. Zero-config for GCP users with `gcloud auth application-default login`.

**Kit Discovery CLI** — Interactive `beddel kit install` (no arguments) browses all available kits with descriptions. Enable/disable kits via `beddel kit enable/disable`.

**MCP Server Kit** — Expose any YAML workflow as an MCP server with `beddel serve --mcp`. Any MCP-compatible agent (Claude, Cursor, Kiro) can connect and execute your workflows.

**A2A Protocol** — Agent-to-Agent server and client. Register Beddel workflows as A2A agents discoverable by other agents on the network.

**Pre-flight Kit Check** — `beddel launch` now warns when a flow requires kits that aren't installed. The `/workflows` API returns `deps_satisfied` and `missing_kits` for each flow.

**Deploy Agent Engine Kit** — Deploy workflows to Vertex AI Agent Engine with `beddel deploy`.

**Bridge ADK v2** — Updated ADK bridge kit to google-adk 2.x API.

## Known limitations

A workflow or step that declares `approval`, `pii` or `state_store` is refused with `BEDDEL-PARSE-002`, because this SDK version does not enforce those blocks from YAML.

| Limitation | Effect for a user | Tracked by |
|---|---|---|
| Approval (HOTL) | The approval gate and its adapters are Python classes a caller wires; no primitive calls the gate | Out of scope of the current release |
| PII tokenization | Works only when a Python caller wraps the provider with `PIIMiddleware`; CLI and YAML runs send text unchanged | Out of scope of the current release |
| State store, `$memory`, `$knowledge`, event triggers | Library classes only; the runner registers no such namespace or trigger | Out of scope of the current release |
| Kit and flow enable flag | `kit disable` and `flow disable` affect `launch` and `serve` only; `run` and `beddel.setup()` still load the kit | owner decision on the flag's meaning |
| `kit install` folders | A kit copied to `./kits` or `~/.beddel/kits` is not found by `run` or `kit list` after an init; `beddel config set kits-path <dir>` replaces the configured `kits_paths` with that one directory | a later story |
| Kit source | Kits come from the `main` branch of `botanarede/beddel`, unpinned, with no SDK compatibility field | shared-contract decision |
| Local tools | Arguments are not schema-validated and output is not size-limited | technical-debt register |

## Troubleshooting

Find the text your command printed in the first column.

| Exact text | Cause | Fix |
|---|---|---|
| `Error: Missing option '--provider'. Choose from: gemini, litellm, adk` (click may print the choices one per line) | `beddel init` has no default provider | `beddel init --provider gemini --yes` |
| `Proceed? [Y/n]: Aborted!` | init asked for confirmation without a terminal | add `--yes` |
| `Some kits failed. Run 'beddel init' again.` | a kit or one of its Python dependencies failed to install | fix the error printed above it, then re-run init |
| `No module named pip` or `No Python package installer available` | neither uv nor pip can install the kit dependencies | install uv, or use a `python3 -m venv` environment |
| `Missing dependencies. Install the kit packages: beddel init --provider <name> --yes` (launch, serve) | the kit Python packages are not importable | `beddel init --provider gemini --yes` |
| `Missing dependency. Install missing kits: beddel init` (`connect --status`, `status`) | `auth-github-kit` is not installed by init | not needed for local use; `beddel connect dev` works without it |
| `BEDDEL-PRIM-003: Missing 'llm_provider' in execution context deps` | the runtime has no LLM provider, usually because no API key is set | `export GOOGLE_API_KEY=...` |
| `DefaultCredentialsError: Your default credentials were not found` (Python usage) | `GeminiLLMProvider()` found no API key and no Vertex AI credentials | `export GOOGLE_API_KEY=...` |
| `Gemini authentication failure for model` | the API key was rejected, or no key was set and Vertex AI credentials were used | `export GOOGLE_API_KEY=...` with a valid key |
| `Gemini model '<id>' not available` | a retired model id, or a `gemini/` prefix | `model: gemini-3.5-flash-lite` |
| `BEDDEL-PRIM-001: Primitive not found: 'decide'` | `decide` is not a built-in primitive | use a primitive from `beddel list-primitives` |
| `BEDDEL-RESOLVE-001: Unresolvable variable` | punctuation glued to a variable, as in `$input.name.` | put a space after the variable |
| `uv: command not found` | uv is not installed | install uv 0.13 or newer, or use the PyPI path |
| `requires a different Python` (pip) or `is incompatible with the project's Python requirement` (uv) | Python below 3.12 | use Python 3.12 or newer |

## Links

- [Documentation](https://github.com/botanarede/beddel-py#readme)
- [Repository](https://github.com/botanarede/beddel-py)
- [Bug Tracker](https://github.com/botanarede/beddel-py/issues)

## License

MIT
