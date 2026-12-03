"""Beddel CLI commands."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import json
import logging
import os
import sys
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

if TYPE_CHECKING:
    from beddel.adapters.index_store import IndexStore

logger = logging.getLogger(__name__)


def _add_kit_dir_to_path(base: Path) -> None:
    """Scan *base* for kit subdirectories and add their source dir to sys.path."""
    from beddel.setup import _resolve_kit_src_dir

    if not base.is_dir():
        return
    for kit_dir in base.iterdir():
        kit_src = _resolve_kit_src_dir(kit_dir)
        if kit_src and str(kit_src) not in sys.path:
            sys.path.insert(0, str(kit_src))


def _ensure_kit_paths() -> None:
    """Add all kit ``src/`` directories to ``sys.path`` if not already present.

    Resolution order:

    1. User-configured paths from ``.beddel.json`` (project) or
       ``~/.config/beddel/config.json`` (global).
    2. Interactive prompt if no kits found and running in a TTY.
    """
    from beddel.cli.config import prompt_kits_path, resolve_kits_paths

    # 1. User-configured paths (config.json / .beddel.json)
    configured_paths = resolve_kits_paths()
    for kits_dir in configured_paths:
        _add_kit_dir_to_path(kits_dir)

    # 2. Interactive prompt if nothing found
    if not configured_paths:
        prompted = prompt_kits_path()
        if prompted:
            _add_kit_dir_to_path(prompted)


def _resolve_all_kit_paths(explicit_kit: tuple[Path, ...]) -> list[Path] | None:
    """Merge explicit --kit CLI paths with config-file kit paths.

    Returns ``None`` when both sources are empty (letting
    ``discover_kits`` fall back to its built-in defaults).
    """
    from beddel.cli.config import resolve_kits_paths

    merged: list[Path] = list(explicit_kit)
    merged.extend(resolve_kits_paths())
    return merged if merged else None


def _resolve_all_flow_paths(
    explicit_workflows: tuple[Path, ...],
    *,
    include_bundled: bool = False,
) -> list[Path]:
    """Merge explicit ``-w`` CLI paths with config-file flow paths.

    When *include_bundled* is True, the package-embedded flows directory
    (``beddel.flows``) is appended so that bundled workflows are always
    discoverable by ``beddel launch`` / ``beddel connect``.
    """
    from beddel.cli.config import resolve_flows_paths

    merged: list[Path] = list(explicit_workflows)
    merged.extend(resolve_flows_paths())

    if include_bundled:
        from beddel.flows import get_bundled_flows_dir

        bundled = get_bundled_flows_dir()
        if bundled.is_dir() and bundled not in merged:
            merged.append(bundled)

    return merged


def _validate_config_paths() -> None:
    """Validate ``kits_paths`` and ``flows_paths`` from config.json.

    Checks each configured directory for existence and write permission.
    Write permission is required so the dashboard can install kits/flows
    via ``git clone``.
    """
    from beddel.cli.config import resolve_flows_paths, resolve_kits_paths

    for label, paths in [
        ("kits_paths", resolve_kits_paths()),
        ("flows_paths", resolve_flows_paths()),
    ]:
        if not paths:
            logger.warning(
                "No %s configured in config.json. Dashboard installs will not work.",
                label,
            )
            continue
        for p in paths:
            if not p.is_dir():
                logger.warning("%s directory does not exist: %s", label, p)
            elif not os.access(p, os.W_OK):
                logger.warning(
                    "%s directory is not writable: %s — dashboard installs will fail.",
                    label,
                    p,
                )


def _build_tool_registry(
    workflow: Any,
    parsed_tools: dict[str, Callable[..., Any]],
    *,
    kit_paths: list[Path] | None = None,
    no_kits: bool = False,
    discovery_result: Any = None,
) -> dict[str, Callable[..., Any]]:
    """Build a merged tool registry using the 3-layer override pattern.

    Merge order (later layers override earlier ones):
      1. Kit tools — discovered via ``discover_kits()`` / ``load_kit()``
      2. ``workflow.metadata["_inline_tools"]`` — inline YAML ``tools:`` section
      3. ``parsed_tools`` — CLI ``--tool`` flags

    Args:
        workflow: Parsed :class:`~beddel.domain.models.Workflow` instance.
        parsed_tools: Dict of tools resolved from ``--tool`` CLI flags.
        kit_paths: Directories to scan for kits. *None* uses defaults.
        no_kits: When *True*, skip kit discovery entirely.
        discovery_result: Pre-discovered :class:`KitDiscoveryResult`. If
            provided, skips calling ``discover_kits()`` (avoids double scan).

    Returns:
        Merged dict mapping tool names to callables.
    """
    merged: dict[str, Callable[..., Any]] = {}

    # Layer 1: kit tools
    if not no_kits:
        import os

        from beddel.domain.errors import KitDependencyError, KitManifestError
        from beddel.error_codes import KIT_RESOLUTION_AMBIGUOUS
        from beddel.tools.kits import discover_kits, load_kit

        strict = os.environ.get("BEDDEL_KIT_STRICT", "").lower() == "true"
        if discovery_result is None:
            discovery_result = discover_kits(kit_paths)

        # Build set of collided tool names and log warnings
        collided_names: set[str] = set()
        for collision in discovery_result.collisions:
            collided_names.add(collision.tool_name)
            logger.warning(
                "Kit tool collision: '%s' declared by %s. Use namespaced form.",
                collision.tool_name,
                collision.kit_names,
            )

        for manifest in discovery_result.manifests:
            kit_name = manifest.kit.name
            try:
                kit_tools = load_kit(manifest)
            except KitDependencyError as exc:
                logger.debug(
                    "BEDDEL-KIT-658: Kit '%s' skipped — missing dependencies: %s",
                    kit_name,
                    exc.missing_packages,
                )
                continue
            except KitManifestError as exc:
                logger.debug("Skipping kit '%s': %s", kit_name, exc.message)
                continue
            for tool_name, tool_fn in kit_tools.items():
                # Always register namespaced form
                merged[f"{kit_name}:{tool_name}"] = tool_fn
                # Register unnamespaced form only when no collision
                if tool_name not in collided_names:
                    merged[tool_name] = tool_fn

        # Strict mode: raise on ambiguous unnamespaced references
        if strict and collided_names:
            raise KitManifestError(
                code=KIT_RESOLUTION_AMBIGUOUS,
                message=(
                    f"Ambiguous unnamespaced tool name(s): "
                    f"{', '.join(sorted(collided_names))}. "
                    f"Use namespaced form or disable strict mode."
                ),
                details={"collided_names": sorted(collided_names)},
            )

    merged.update(workflow.metadata.get("_inline_tools", {}))
    merged.update(parsed_tools)
    return merged


def _parse_tool_flags(tools: tuple[str, ...]) -> dict[str, Callable[..., Any]]:
    """Parse ``--tool name=module:function`` flags into a callable registry.

    Args:
        tools: Tuple of tool specifications in ``name=module:function`` format.

    Returns:
        Dict mapping tool names to resolved callables.

    Raises:
        click.BadParameter: If format is invalid, import fails, or target
            is not callable.
    """
    registry: dict[str, Callable[..., Any]] = {}
    for spec in tools:
        if "=" not in spec:
            raise click.BadParameter(
                f"Expected format 'name=module:function', got {spec!r}",
                param_hint="'--tool'",
            )
        name, target = spec.split("=", 1)
        if not name:
            raise click.BadParameter(
                f"Tool name must not be empty in {spec!r}",
                param_hint="'--tool'",
            )
        if ":" not in target:
            raise click.BadParameter(
                f"Expected format 'name=module:function', got {spec!r}",
                param_hint="'--tool'",
            )
        module_path, func_name = target.split(":", 1)
        try:
            mod = importlib.import_module(module_path)
            obj = getattr(mod, func_name)
        except (ImportError, AttributeError, ValueError) as exc:
            raise click.BadParameter(
                f"Cannot import tool '{name}': {module_path}:{func_name} — {exc}",
                param_hint="'--tool'",
            ) from exc
        if not callable(obj):
            raise click.BadParameter(
                f"Tool '{name}': {module_path}:{func_name} is not callable"
                f" (got {type(obj).__name__})",
                param_hint="'--tool'",
            )
        registry[name] = obj
    return registry


def _build_adapter_registries(
    discovery_result: Any,
    *,
    no_kits: bool = False,
) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    """Build agent, LLM provider, and coordination strategy registries from kit adapters.

    Iterates kit manifests, calls :func:`load_kit_adapters` for each, and
    collects ``IAgentAdapter`` entries into ``agent_registry``,
    ``ILLMProvider`` entries into ``llm_provider`` (config-driven selection
    via ``resolve_llm_provider()``, default: ``litellm``), and
    ``ICoordinationStrategy`` entries into ``coordination_strategy_registry``.

    Args:
        discovery_result: A :class:`KitDiscoveryResult` from ``discover_kits()``.
        no_kits: When *True*, skip adapter loading entirely.

    Returns:
        Tuple of ``(agent_registry, llm_provider, coordination_strategy_registry)``
        where ``agent_registry`` is a dict mapping adapter names to instances,
        ``llm_provider`` is the last-discovered ``ILLMProvider`` instance
        (or ``None``), and ``coordination_strategy_registry`` is a dict
        mapping strategy names to ``ICoordinationStrategy`` instances.
    """
    if no_kits:
        return {}, None, {}

    from beddel.domain.errors import KitDependencyError, KitManifestError
    from beddel.tools.kits import load_kit_adapters

    agent_registry: dict[str, Any] = {}
    coordination_strategy_registry: dict[str, Any] = {}
    llm_provider: Any = None
    llm_provider_names: list[str] = []
    llm_providers: dict[str, Any] = {}

    for manifest in discovery_result.manifests:
        kit_name = manifest.kit.name
        try:
            adapter_map = load_kit_adapters(manifest)
        except KitDependencyError as exc:
            logger.debug(
                "BEDDEL-KIT-658: Kit '%s' skipped — missing dependencies: %s",
                kit_name,
                exc.missing_packages,
            )
            continue
        except KitManifestError as exc:
            logger.debug("Skipping kit '%s' adapters: %s", kit_name, exc.message)
            continue
        except Exception as exc:
            logger.debug("Skipping kit '%s' adapters — instantiation error: %s", kit_name, exc)
            continue

        for (port, name), instance in adapter_map.items():
            if port == "IAgentAdapter":
                agent_registry[name] = instance
            elif port == "ILLMProvider":
                llm_provider_names.append(name)
                llm_providers[name] = instance
            elif port == "ICoordinationStrategy":
                coordination_strategy_registry[name] = instance
                logger.debug(
                    "Kit '%s': registered ICoordinationStrategy '%s'",
                    kit_name,
                    name,
                )

    if len(llm_provider_names) > 1:
        from beddel.cli.config import resolve_llm_provider

        preferred = resolve_llm_provider()
        if preferred in llm_providers:
            llm_provider = llm_providers[preferred]
            logger.warning(
                "Multiple ILLMProvider kits discovered: %s. "
                "Using '%s' (from config.json llm_provider).",
                llm_provider_names,
                preferred,
            )
        else:
            # Preferred not found — fall back to last discovered
            llm_provider = llm_providers[llm_provider_names[-1]]
            logger.warning(
                "Multiple ILLMProvider kits discovered: %s. "
                "Configured llm_provider '%s' not found. "
                "Using '%s' (last discovered).",
                llm_provider_names,
                preferred,
                llm_provider_names[-1],
            )
    elif len(llm_provider_names) == 1:
        llm_provider = llm_providers[llm_provider_names[0]]

    if llm_provider is None:
        logger.debug(
            "No ILLMProvider kit discovered. LLM primitives (llm, chat, guardrail) "
            "will fail at execution time."
        )

    return agent_registry, llm_provider, coordination_strategy_registry


@click.group()
@click.option("-v", "--verbose", is_flag=True, help="Enable debug logging.")
def cli(*, verbose: bool) -> None:
    """Beddel — declarative YAML-based AI workflow engine."""
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")


@cli.command()
def version() -> None:
    """Print the Beddel version."""
    from beddel import __version__

    click.echo(f"beddel {__version__}")


# ---------------------------------------------------------------------------
# beddel init — first-run setup
# ---------------------------------------------------------------------------


def _register_init() -> None:
    from beddel.cli.init import register_init_command

    register_init_command(cli)


_register_init()


# ---------------------------------------------------------------------------
# beddel config — kit/flow path management
# ---------------------------------------------------------------------------


@cli.group("config")
def config_group() -> None:
    """Manage kit and flow path configuration."""


@config_group.command("show")
def config_show() -> None:
    """Display current configuration (project + global)."""
    from beddel.cli.config import (
        GLOBAL_CONFIG_PATH,
        find_project_config,
        load_global_config,
        load_project_config,
    )

    project_cfg_path = find_project_config()
    if project_cfg_path is not None:
        click.echo(f"Project config: {project_cfg_path}")
        cfg = load_project_config(project_cfg_path)
        click.echo(f"  kits_paths: {cfg['kits_paths'] or '(none)'}")
        click.echo(f"  flows_paths: {cfg['flows_paths'] or '(none)'}")
    else:
        click.echo("Project config: not found")

    click.echo(f"Global config:  {GLOBAL_CONFIG_PATH}")
    if GLOBAL_CONFIG_PATH.exists():
        from beddel.cli.config import _SENTINEL

        gcfg = load_global_config()
        click.echo(f"  kits_paths: {gcfg['kits_paths'] or '(none)'}")
        click.echo(f"  flows_paths: {gcfg['flows_paths'] or '(none)'}")
        for _key in ("llm_provider", "default_model", "project_name", "features"):
            if gcfg.get(_key, _SENTINEL) is not _SENTINEL:
                click.echo(f"  {_key}: {gcfg[_key]}")
    else:
        click.echo("  (not created yet)")


@config_group.command("set")
@click.argument("key", type=click.Choice(["kits-path", "flows-path", "llm-provider"]))
@click.argument("value", type=click.STRING)
def config_set(key: str, value: str) -> None:
    """Set a configuration value.

    KEY is 'kits-path', 'flows-path', or 'llm-provider'.
    VALUE is a directory path (for kits/flows) or a string (for llm-provider).
    """
    if key == "llm-provider":
        try:
            from beddel.adapters.index_store import IndexStore

            asyncio.run(IndexStore().set_pref("llm_provider", value))
            click.echo(f"Set llm-provider = {value} (stored in index.db user_prefs)")
        except Exception:
            from beddel.cli.config import _SENTINEL, load_global_config, save_global_config

            cfg = load_global_config()
            cfg["llm_provider"] = value
            # Remove sentinel values before saving
            clean_cfg = {k: v for k, v in cfg.items() if v is not _SENTINEL}
            save_global_config(clean_cfg)
            click.echo(f"Warning: index.db unavailable, wrote llm_provider={value} to config.json")
    else:
        # kits-path / flows-path: resolve symlinks, then validate path exists
        resolved = Path(value).resolve()
        if not resolved.exists():
            raise click.BadParameter(f"Path '{value}' does not exist.", param_hint="'VALUE'")
        from beddel.cli.config import _SENTINEL, load_global_config, save_global_config

        cfg = load_global_config()
        config_key = "kits_paths" if key == "kits-path" else "flows_paths"
        cfg[config_key] = [str(resolved)]
        # Remove sentinel values before saving
        clean_cfg = {k: v for k, v in cfg.items() if v is not _SENTINEL}
        save_global_config(clean_cfg)
        click.echo(f"Set {key} = {resolved}")


@config_group.command("reset")
def config_reset() -> None:
    """Reset global config to empty defaults."""
    from beddel.cli.config import GLOBAL_CONFIG_PATH, save_global_config

    save_global_config({"kits_paths": [], "flows_paths": []})
    click.echo(f"Reset {GLOBAL_CONFIG_PATH}")


@cli.command()
@click.argument("workflow_path", type=click.Path(exists=True, path_type=Path))
def validate(workflow_path: Path) -> None:
    """Validate a YAML workflow file."""
    from beddel.domain.errors import ParseError
    from beddel.domain.parser import WorkflowParser

    yaml_str = workflow_path.read_text()
    try:
        workflow = WorkflowParser.parse(yaml_str)
    except ParseError as exc:
        click.echo(f"INVALID: {exc.message}", err=True)
        for err in exc.details.get("errors", []):
            click.echo(f"  [{exc.code}] {err['field']}: {err['message']}", err=True)
        raise SystemExit(1) from None

    primitives = [s.primitive for s in workflow.steps]
    click.echo(f"OK: {workflow.id}")
    click.echo(f"  name: {workflow.name}")
    click.echo(f"  steps: {len(workflow.steps)}")
    click.echo(f"  primitives: {', '.join(primitives)}")


@cli.command("list-primitives")
def list_primitives() -> None:
    """List all registered built-in primitives."""
    from beddel.domain.registry import PrimitiveRegistry
    from beddel.primitives import register_builtins

    registry = PrimitiveRegistry()
    register_builtins(registry)
    for name in registry.list_primitives():
        click.echo(name)


@cli.command()
@click.argument("workflow_path", type=click.Path(exists=True, path_type=Path))
@click.option("--input", "-i", "inputs", multiple=True, help="Input as key=value.")
@click.option("--json-output", "as_json", is_flag=True, help="Output raw JSON.")
@click.option(
    "--tool",
    "-t",
    "tools",
    multiple=True,
    help="Register tool as name=module:function.",
)
@click.option(
    "--kit",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Load kit from path.",
)
@click.option("--no-kits", is_flag=True, default=False, help="Disable kit discovery.")
def run(
    workflow_path: Path,
    inputs: tuple[str, ...],
    tools: tuple[str, ...],
    kit: tuple[Path, ...],
    *,
    as_json: bool,
    no_kits: bool,
) -> None:
    """Execute a workflow and print results."""
    _ensure_kit_paths()

    from beddel.cli.mcp_composition import MCPWiring, compose_mcp, execute_and_close
    from beddel.domain.errors import BeddelError
    from beddel.domain.executor import WorkflowExecutor
    from beddel.domain.models import DefaultDependencies, Workflow
    from beddel.domain.parser import WorkflowParser
    from beddel.domain.registry import PrimitiveRegistry
    from beddel.primitives import register_builtins
    from beddel.tools.kits import discover_kits

    # Parse inputs
    input_dict: dict[str, Any] = {}
    for item in inputs:
        if "=" not in item:
            click.echo(f"Invalid input format: {item!r} (expected key=value)", err=True)
            raise SystemExit(1)
        key, value = item.split("=", 1)
        input_dict[key] = value

    # Load workflow
    yaml_str = workflow_path.read_text()
    try:
        workflow = WorkflowParser.parse(yaml_str)
    except BeddelError as exc:
        click.echo(f"Error: {exc.message}", err=True)
        for err in exc.details.get("errors", []):
            click.echo(f"  [{exc.code}] {err['field']}: {err['message']}", err=True)
        raise SystemExit(1) from None

    # Pre-flight kit dependency check
    if workflow.requires_kits:
        discovery_result = discover_kits(_resolve_all_kit_paths(kit))
        available_kit_names = {m.kit.name for m in discovery_result.manifests}
        missing_kits = [k for k in workflow.requires_kits if k not in available_kit_names]
        if missing_kits:
            click.echo(
                "Error: This flow requires kits that are not available:\n",
                err=True,
            )
            for mk in missing_kits:
                click.echo(f"  • {mk}", err=True)
            click.echo(
                f"\nInstall with: beddel kit install {' '.join(missing_kits)}",
                err=True,
            )
            raise SystemExit(1)

    # Build executor
    if not workflow.requires_kits:
        discovery_result = discover_kits(_resolve_all_kit_paths(kit))
    agent_registry, llm_provider, coordination_strategy_registry = _build_adapter_registries(
        discovery_result, no_kits=no_kits
    )

    def _safe_workflow_loader(name: str) -> Workflow:
        """Load a sub-workflow by name, confined to the parent directory."""
        target = (workflow_path.parent / name).resolve()
        root = workflow_path.parent.resolve()
        if not target.is_relative_to(root):
            raise BeddelError(
                code="BEDDEL-CLI-001",
                message=f"Workflow path escapes base directory: {name}",
            )
        if not target.exists():
            raise BeddelError(
                code="BEDDEL-CLI-002",
                message=f"Sub-workflow not found: {name} (resolved: {target})",
            )
        return WorkflowParser.parse(target.read_text())

    parsed_tools = _parse_tool_flags(tools)
    merged_tools = _build_tool_registry(
        workflow,
        parsed_tools,
        kit_paths=list(kit) if kit else None,
        no_kits=no_kits,
        discovery_result=discovery_result,
    )
    # Compose the declared MCP servers (AD-21).  Pure of I/O: it validates, loads
    # the kit from its one configured location and constructs the clients; the
    # clients connect on first use.  A workflow without MCP skips all of it.
    wiring = MCPWiring()
    try:
        compose_mcp(
            workflow,
            wiring,
            kit_paths=_resolve_all_kit_paths(kit),
            no_kits=no_kits,
            tool_names=merged_tools.keys(),
            kit_names={m.kit.name for m in discovery_result.manifests},
        )
    except BeddelError as exc:
        if wiring.has_clients:
            # A constructor failed after earlier clients were built: close them.
            asyncio.run(wiring.aclose())
        click.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise SystemExit(1) from None

    registry = PrimitiveRegistry()
    register_builtins(registry, mcp_schema_validator=wiring.schema_validator)
    deps = DefaultDependencies(
        llm_provider=llm_provider,
        agent_registry=agent_registry,
        coordination_strategy_registry=coordination_strategy_registry or None,
        tool_registry=merged_tools,
        workflow_loader=_safe_workflow_loader,
        registry=registry,
        mcp_registry=wiring.registry,
    )
    executor = WorkflowExecutor(registry, deps=deps)

    # Execute (the clients built above are disconnected when this coroutine ends)
    try:
        result = asyncio.run(execute_and_close(executor, workflow, input_dict, wiring))
    except BeddelError as exc:
        click.echo(f"Execution error [{exc.code}]: {exc.message}", err=True)
        raise SystemExit(1) from None

    # Output
    if as_json:
        output = {}
        for step_id, step_result in result.get("step_results", {}).items():
            try:
                json.dumps(step_result)
                output[step_id] = step_result
            except (TypeError, ValueError):
                output[step_id] = str(step_result)
        absorbed_errors = result.get("absorbed_errors")
        if absorbed_errors and "_absorbed_errors" not in output:
            output["_absorbed_errors"] = absorbed_errors
        click.echo(json.dumps(output, indent=2))
    else:
        for step_id, step_result in result.get("step_results", {}).items():
            click.echo(f"[{step_id}]")
            if isinstance(step_result, dict) and "content" in step_result:
                click.echo(step_result["content"])
            else:
                click.echo(str(step_result))
            click.echo()
        absorbed_errors = result.get("absorbed_errors")
        if absorbed_errors:
            click.echo("[absorbed errors]")
            for outcome in absorbed_errors:
                click.echo(f"{outcome['step_id']}: {outcome['error_code']}")
            click.echo()


@cli.command()
def status() -> None:
    """Show connection status for the remote dashboard."""
    _ensure_kit_paths()
    try:
        from beddel_auth_github.provider import (  # type: ignore[import-not-found]
            check_token_validity,
            load_credentials,
        )
    except ImportError:
        click.echo(
            "Missing dependency. Install missing kits: beddel init",
            err=True,
        )
        raise SystemExit(1) from None

    creds = load_credentials()
    if creds is None:
        click.echo("Not connected to any remote server.")
        return

    click.echo(f"Server: {creds.get('server_url') or '(not configured)'}")
    click.echo(f"User: {creds['github_user']}")
    click.echo(f"Created: {creds['created_at']}")

    valid = asyncio.run(check_token_validity(creds["access_token"]))
    if valid:
        click.echo("Token: valid")
    else:
        click.echo("Token: expired. Run `beddel connect` to re-authenticate.")


def _start_runtime(
    host: str,
    port: int,
    workflow_paths: tuple[Path, ...],
) -> tuple[Any, Any, int, list[str]]:
    """Start uvicorn in a daemon thread.

    Returns ``(server, thread, loaded_count, workflow_ids)``.
    """
    import threading

    import uvicorn  # type: ignore[import-not-found, unused-ignore]

    app, loaded, wf_ids = _build_runtime_app(workflow_paths, dashboard=True)
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    uvi_server = uvicorn.Server(config)
    server_thread = threading.Thread(target=uvi_server.run, daemon=True)
    server_thread.start()
    return uvi_server, server_thread, loaded, wf_ids


def _connect_remote_flow(
    *,
    host: str,
    port: int,
    workflow_paths: tuple[Path, ...],
    dashboard_url: str,
    use_relay: bool = False,
) -> None:
    """Run the full remote connect flow: OAuth → token exchange → runtime → tunnel (or relay)."""
    import datetime
    import os

    _ensure_kit_paths()
    try:
        from beddel_auth_github.provider import (
            CredentialData,
            get_github_user,
            initiate_device_flow,
            poll_for_token,
            save_credentials,
        )
    except ImportError:
        click.echo(
            "Missing dependency. Install missing kits: beddel init",
            err=True,
        )
        raise SystemExit(1) from None

    from beddel.domain.errors import BeddelError

    client_id = os.environ.get("BEDDEL_GITHUB_CLIENT_ID", "Ov23lieA07aQzUjKcAHk")

    try:
        flow = asyncio.run(initiate_device_flow(client_id))
        click.echo(f"Enter code: {flow['user_code']}")
        click.echo(f"Open: {flow['verification_uri']}")

        token = asyncio.run(
            poll_for_token(
                client_id,
                flow["device_code"],
                interval=flow["interval"],
                expires_in=flow["expires_in"],
            )
        )

        user = asyncio.run(get_github_user(token))

        save_credentials(
            CredentialData(
                access_token=token,
                github_user=user,
                server_url=dashboard_url,
                created_at=datetime.datetime.now(datetime.UTC).isoformat(),
            )
        )
        click.echo(f"Authenticated as {user}.")

        # Token exchange: establish browser session on dashboard
        browser_url = dashboard_url  # fallback: open dashboard root
        try:
            import httpx  # type: ignore[import-not-found, unused-ignore]

            async def _exchange() -> str | None:
                async with httpx.AsyncClient(timeout=30.0) as http:
                    resp = await http.post(
                        f"{dashboard_url}/api/auth/exchange",
                        json={"access_token": token},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        result: str | None = data.get("session_id")
                        return result
                    return None

            session_id = asyncio.run(_exchange())
            if session_id:
                browser_url = f"{dashboard_url}/auth/callback?code={session_id}"
        except Exception as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            click.echo(
                f"Warning: Could not establish browser session: {exc}",
                err=True,
            )

        import contextlib
        import webbrowser

        with contextlib.suppress(Exception):
            webbrowser.open(browser_url)
        click.echo(f"Dashboard: {dashboard_url}")

        # Start local runtime
        uvi_server, server_thread, loaded, wf_ids = _start_runtime(host, port, workflow_paths)

        click.echo(f"Runtime: http://{host}:{port} — {loaded} workflow(s)")
        for wf_id in wf_ids:
            click.echo(f"  AG-UI: http://{host}:{port}/ag-ui/{wf_id}")

        if use_relay:
            # Explicit opt-in: use HTTP relay (long-poll mode)
            asyncio.run(_relay_loop(dashboard_url, token, user, port, uvicorn_server=uvi_server))
        else:
            # Default: tunnel-based flow — print instructions and wait
            click.echo(f"Expose port {port} via tunnel for remote dashboard access")
            click.echo(f"Example: cloudflared tunnel --url http://localhost:{port}")
            asyncio.run(_wait_for_shutdown(uvicorn_server=uvi_server))

        # Shutdown
        uvi_server.should_exit = True
        server_thread.join(timeout=5.0)
        click.echo("Runtime stopped.")
        return
    except BeddelError as exc:
        click.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise SystemExit(1) from None


@cli.group(invoke_without_command=True)
@click.option("--status", "show_status", is_flag=True, help="Show auth status.")
@click.option("--logout", is_flag=True, help="Remove stored credentials.")
@click.option("--server", type=str, default=None, help="Set dashboard server URL.")
@click.option("--listen", is_flag=True, help="Listen for commands from dashboard.")
@click.option(
    "--url",
    type=str,
    default=None,
    help="[Deprecated] Use 'beddel connect dev' or 'beddel connect remote'.",
)
@click.option("--host", default="127.0.0.1", help="Bind host.")
@click.option("--port", default=8000, type=int, help="Bind port.")
@click.option(
    "--workflow",
    "-w",
    "workflow_paths",
    multiple=True,
    type=click.Path(exists=True, path_type=Path),
    help="Workflow YAML file to serve (repeatable).",
)
@click.option(
    "--relay",
    is_flag=True,
    default=False,
    help="Use WebSocket relay instead of tunnel (fallback mode).",
)
@click.pass_context
def connect(
    ctx: click.Context,
    *,
    show_status: bool,
    logout: bool,
    server: str | None,
    listen: bool,
    url: str | None,
    host: str,
    port: int,
    workflow_paths: tuple[Path, ...],
    relay: bool,
) -> None:
    """Connect to a dashboard for workflow execution.

    Use 'beddel connect dev' for local development (no auth).
    Use 'beddel connect remote' for remote dashboard (GitHub OAuth).
    """
    _ensure_kit_paths()
    # Only the credential flags need auth-github-kit; `connect dev` runs without it.
    if show_status or logout or server is not None or listen:
        try:
            from beddel_auth_github.provider import (
                delete_credentials,
                load_credentials,
                save_credentials,
            )
        except ImportError:
            click.echo(
                "Missing dependency. Install missing kits: beddel init",
                err=True,
            )
            raise SystemExit(1) from None

    if show_status:
        creds = load_credentials()
        if creds is None:
            click.echo("Not authenticated. Run `beddel connect` to authenticate.")
            return
        click.echo(f"User: {creds['github_user']}")
        click.echo(f"Server: {creds.get('server_url') or '(not configured)'}")
        click.echo(f"Created: {creds['created_at']}")
        return

    if logout:
        removed = delete_credentials()
        if removed:
            click.echo("Credentials removed.")
        else:
            click.echo("No credentials found.")
        return

    if server is not None:
        creds = load_credentials()
        if creds is None:
            click.echo("Not authenticated. Run `beddel connect` first.", err=True)
            raise SystemExit(1)
        creds["server_url"] = server
        save_credentials(creds)
        click.echo(f"Server URL updated to {server}")
        return

    if listen:
        creds = load_credentials()
        if creds is None:
            click.echo("Not authenticated. Run `beddel connect` first.", err=True)
            raise SystemExit(1)
        srv = creds.get("server_url")
        if not srv:
            click.echo(
                "Server URL not configured. Run `beddel connect --url <URL>` first.",
                err=True,
            )
            raise SystemExit(1)

        # Start local runtime
        app, loaded, wf_ids = _build_runtime_app(workflow_paths, dashboard=True)

        import threading

        import uvicorn  # type: ignore[import-not-found, unused-ignore]

        config = uvicorn.Config(app, host=host, port=port, log_level="info")
        uvi_server = uvicorn.Server(config)
        server_thread = threading.Thread(target=uvi_server.run, daemon=True)
        server_thread.start()

        click.echo(f"Runtime: http://{host}:{port} — {loaded} workflow(s)")
        for wf_id in wf_ids:
            click.echo(f"  AG-UI: http://{host}:{port}/ag-ui/{wf_id}")

        asyncio.run(_wait_for_shutdown(uvicorn_server=uvi_server))

        uvi_server.should_exit = True
        server_thread.join(timeout=5.0)
        click.echo("Runtime stopped.")
        return

    # Deprecated --url alias: infer mode from URL
    if url is not None:
        click.echo(
            "Warning: --url is deprecated. Use 'beddel connect dev' or "
            "'beddel connect remote' instead.",
            err=True,
        )
        if "localhost" in url or "127.0.0.1" in url:
            ctx.invoke(connect_dev, url=url)
        else:
            ctx.invoke(connect_remote, url=url)
        return

    # No subcommand, no flags: config-driven unified flow
    if ctx.invoked_subcommand is None:
        from beddel.cli.config import resolve_dashboard_url, resolve_dev_mode

        dev_mode = resolve_dev_mode()
        dashboard_url = resolve_dashboard_url()

        if dev_mode:
            # Dev mode: start runtime, no relay
            uvi_server, server_thread, loaded, wf_ids = _start_runtime(host, port, workflow_paths)
            click.echo(f"Runtime: http://{host}:{port} — {loaded} workflow(s)")
            for wf_id in wf_ids:
                click.echo(f"  AG-UI: http://{host}:{port}/ag-ui/{wf_id}")

            # Block until Ctrl+C — dev mode never uses relay
            asyncio.run(_wait_for_shutdown(uvicorn_server=uvi_server))

            uvi_server.should_exit = True
            server_thread.join(timeout=5.0)
            click.echo("Runtime stopped.")
        else:
            # Remote mode: OAuth + token exchange + runtime + relay
            # Relay is always enabled for remote — no tunnel needed.
            # The --relay flag is kept for backward compat but ignored.
            _connect_remote_flow(
                host=host,
                port=port,
                workflow_paths=workflow_paths,
                dashboard_url=dashboard_url,
                use_relay=True,
            )


@connect.command("dev")
@click.option(
    "--url",
    default="http://localhost:3000",
    help="Dashboard URL (default: http://localhost:3000).",
)
@click.pass_context
def connect_dev(ctx: click.Context, *, url: str) -> None:
    """Start local dev mode — no auth, connects to local dashboard."""
    click.echo(
        "Warning: 'beddel connect dev' is deprecated. Configure 'dev: true' "
        "in ~/.config/beddel/config.json and use 'beddel connect'.",
        err=True,
    )
    host: str = ctx.parent.params["host"]  # type: ignore[union-attr]
    port: int = ctx.parent.params["port"]  # type: ignore[union-attr]
    workflow_paths: tuple[Path, ...] = ctx.parent.params["workflow_paths"]  # type: ignore[union-attr]

    # No OAuth — skip auth entirely
    app, loaded, wf_ids = _build_runtime_app(workflow_paths, dashboard=True)

    import threading

    import uvicorn  # type: ignore[import-not-found, unused-ignore]

    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    uvi_server = uvicorn.Server(config)
    # Daemon thread: signal handler in _wait_for_shutdown ensures clean shutdown
    server_thread = threading.Thread(target=uvi_server.run, daemon=True)
    server_thread.start()

    click.echo(f"Runtime: http://{host}:{port} — {loaded} workflow(s)")
    for wf_id in wf_ids:
        click.echo(f"  AG-UI: http://{host}:{port}/ag-ui/{wf_id}")

    # Block until Ctrl+C
    asyncio.run(_wait_for_shutdown(uvicorn_server=uvi_server))

    uvi_server.should_exit = True
    server_thread.join(timeout=5.0)
    click.echo("Runtime stopped.")


@connect.command("remote")
@click.option(
    "--url",
    default="https://connect.beddel.com.br",
    help="Dashboard URL (default: https://connect.beddel.com.br).",
)
@click.pass_context
def connect_remote(ctx: click.Context, *, url: str) -> None:
    """Start remote mode — GitHub OAuth, connects to hosted dashboard."""
    click.echo(
        "Warning: 'beddel connect remote' is deprecated. Configure 'dev: false' "
        "in ~/.config/beddel/config.json and use 'beddel connect'.",
        err=True,
    )
    import datetime
    import os

    host: str = ctx.parent.params["host"]  # type: ignore[union-attr]
    port: int = ctx.parent.params["port"]  # type: ignore[union-attr]
    workflow_paths: tuple[Path, ...] = ctx.parent.params["workflow_paths"]  # type: ignore[union-attr]

    _ensure_kit_paths()
    try:
        from beddel_auth_github.provider import (
            CredentialData,
            get_github_user,
            initiate_device_flow,
            poll_for_token,
            save_credentials,
        )
    except ImportError:
        click.echo(
            "Missing dependency. Install missing kits: beddel init",
            err=True,
        )
        raise SystemExit(1) from None

    from beddel.domain.errors import BeddelError

    dashboard_url = url

    # Client ID is public (same pattern as GitHub CLI — safe to embed).
    # Override via env var for self-hosted GitHub Apps.
    client_id = os.environ.get("BEDDEL_GITHUB_CLIENT_ID", "Ov23lieA07aQzUjKcAHk")

    try:
        flow = asyncio.run(initiate_device_flow(client_id))
        click.echo(f"Enter code: {flow['user_code']}")
        click.echo(f"Open: {flow['verification_uri']}")

        token = asyncio.run(
            poll_for_token(
                client_id,
                flow["device_code"],
                interval=flow["interval"],
                expires_in=flow["expires_in"],
            )
        )

        user = asyncio.run(get_github_user(token))

        save_credentials(
            CredentialData(
                access_token=token,
                github_user=user,
                server_url=dashboard_url,
                created_at=datetime.datetime.now(datetime.UTC).isoformat(),
            )
        )
        click.echo(f"Authenticated as {user}.")

        # Token exchange: establish browser session on dashboard
        browser_url = dashboard_url  # fallback: open dashboard root
        try:
            import httpx  # type: ignore[import-not-found, unused-ignore]

            async def _exchange() -> str | None:
                async with httpx.AsyncClient(timeout=30.0) as http:
                    resp = await http.post(
                        f"{dashboard_url}/api/auth/exchange",
                        json={"access_token": token},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        result: str | None = data.get("session_id")
                        return result
                    return None

            session_id = asyncio.run(_exchange())
            if session_id:
                browser_url = f"{dashboard_url}/auth/callback?code={session_id}"
        except Exception as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            click.echo(
                f"Warning: Could not establish browser session: {exc}",
                err=True,
            )

        import contextlib
        import webbrowser

        with contextlib.suppress(Exception):
            webbrowser.open(browser_url)
        click.echo(f"Dashboard: {dashboard_url}")

        # Start local runtime
        app, loaded, wf_ids = _build_runtime_app(workflow_paths, dashboard=True)

        import threading

        import uvicorn  # type: ignore[import-not-found, unused-ignore]

        config = uvicorn.Config(app, host=host, port=port, log_level="info")
        uvi_server = uvicorn.Server(config)
        server_thread = threading.Thread(target=uvi_server.run, daemon=True)
        server_thread.start()

        click.echo(f"Runtime: http://{host}:{port} — {loaded} workflow(s)")
        for wf_id in wf_ids:
            click.echo(f"  AG-UI: http://{host}:{port}/ag-ui/{wf_id}")

        # Enter relay mode
        asyncio.run(_relay_loop(dashboard_url, token, user, port, uvicorn_server=uvi_server))

        # Shutdown
        uvi_server.should_exit = True
        server_thread.join(timeout=5.0)
        click.echo("Runtime stopped.")
        return
    except BeddelError as exc:
        click.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise SystemExit(1) from None


async def _wait_for_shutdown(*, uvicorn_server: Any | None = None) -> None:
    """Block until SIGINT or SIGTERM, then trigger uvicorn shutdown."""
    import signal

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _handle_signal(*_: object) -> None:
        click.echo("\nShutting down...")
        # A plain set() from a signal handler does not wake a loop blocked in
        # its selector; call_soon_threadsafe does.
        if not loop.is_closed():
            loop.call_soon_threadsafe(stop_event.set)
        if uvicorn_server is not None:
            uvicorn_server.should_exit = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    await stop_event.wait()


# ---------------------------------------------------------------------------
# HTTP relay helpers (used by ``connect remote``)
# ---------------------------------------------------------------------------


async def _handle_relay_run_agent_engine(
    command: dict[str, Any],
    agent_engine_url: str,
    dashboard_url: str,
    token: str,
) -> None:
    """Execute a relay command via Agent Engine and POST events back to the dashboard.

    Gets a Bearer token via Application Default Credentials, calls the
    Agent Engine ``:query`` endpoint, translates the response through the
    two-stage ADK → BeddelEvent → AG-UI pipeline, and POSTs the resulting
    events to the dashboard relay endpoint.
    """
    import httpx

    # Extract message from the relay command input
    run_input: Any = command.get("input", {})
    message = ""
    if isinstance(run_input, dict):
        state = run_input.get("state", {})
        if isinstance(state, dict):
            message = state.get("message", "")
        forwarded = run_input.get("forwarded_props", {})
        if isinstance(forwarded, dict) and not message:
            message = forwarded.get("message", "")

    # Get Bearer token via ADC (lazy imports)
    import google.auth  # type: ignore[import-not-found, unused-ignore]
    import google.auth.transport.requests  # type: ignore[import-not-found, unused-ignore]

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    auth_req = google.auth.transport.requests.Request()
    credentials.refresh(auth_req)  # type: ignore[no-untyped-call, unused-ignore]
    bearer_token: str = credentials.token  # type: ignore[assignment, unused-ignore]

    # Build Agent Engine URL
    # agent_engine_url is like: projects/beddel-beta/locations/us-central1/reasoningEngines/123
    # Extract region from the resource path for the hostname
    _parts = agent_engine_url.split("/")
    _loc_idx = _parts.index("locations") if "locations" in _parts else -1
    _region = (
        _parts[_loc_idx + 1] if _loc_idx >= 0 and _loc_idx + 1 < len(_parts) else "us-central1"
    )
    base_url = f"https://{_region}-aiplatform.googleapis.com/v1beta1/{agent_engine_url}"
    query_url = f"{base_url}:query"

    events_url = f"{dashboard_url.rstrip('/')}/api/relay/events"
    headers = {"Authorization": f"Bearer {token}"}

    try:
        # Call Agent Engine :query
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
            ae_resp = await client.post(
                query_url,
                json={"input": {"message": message}},
                headers={
                    "Authorization": f"Bearer {bearer_token}",
                    "Content-Type": "application/json",
                },
            )
            ae_resp.raise_for_status()
            ae_data = ae_resp.json()

        # Convert Agent Engine response to ADK events
        from beddel_ag_ui.adapter import BeddelAGUIAdapter  # type: ignore[import-not-found]
        from beddel_ag_ui.adk_mapper import map_adk_events  # type: ignore[import-not-found]

        # Build synthetic ADK events from the Agent Engine response
        adk_events_list: list[dict[str, Any]] = []
        output = ae_data.get("output", "")
        if isinstance(output, str) and output:
            adk_events_list.append(
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": output}],
                    },
                }
            )
        elif isinstance(output, dict):
            # Structured output — may contain parts
            content = output.get("content", output)
            if isinstance(content, dict):
                adk_events_list.append({"content": content})
            else:
                adk_events_list.append(
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": str(content)}],
                        },
                    }
                )

        async def _adk_stream() -> AsyncGenerator[dict[str, Any], None]:
            for event in adk_events_list:
                yield event

        # Two-stage pipeline: ADK events → BeddelEvent → AG-UI events
        collected_events: list[dict[str, Any]] = []
        async for agui_event in BeddelAGUIAdapter.stream_events(
            map_adk_events(_adk_stream()),
        ):
            collected_events.append(agui_event.model_dump(mode="json"))

        # POST collected events to the dashboard relay endpoint
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            await client.post(
                events_url,
                json={"events": collected_events},
                headers=headers,
            )
    except Exception as exc:  # noqa: BLE001
        # POST a single error event to the relay endpoint
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
                await client.post(
                    events_url,
                    json={"events": [{"type": "RUN_ERROR", "message": str(exc)}]},
                    headers=headers,
                )
        except Exception:  # noqa: BLE001
            pass


async def _handle_relay_run(
    command: dict[str, Any],
    local_port: int,
    dashboard_url: str,
    token: str,
    *,
    agent_engine_url: str | None = None,
) -> None:
    """Execute a relay command locally and POST events back to the dashboard.

    Extracts the ``RunAgentInput`` from *command* and POSTs it to the
    local AG-UI endpoint.  The SSE response is parsed line-by-line and
    collected events are POSTed to ``/api/relay/events``.

    When *agent_engine_url* is set, delegates to
    :func:`_handle_relay_run_agent_engine` instead of calling the local
    FastAPI runtime.
    """
    if agent_engine_url is not None:
        await _handle_relay_run_agent_engine(command, agent_engine_url, dashboard_url, token)
        return

    import httpx

    agent_name: str = command.get("agent_name", "beddel")
    run_input: Any = command.get("input", {})

    # Extract workflow_id from the coagent state in the RunAgentInput
    workflow_id: str = agent_name
    if isinstance(run_input, dict):
        state = run_input.get("state")
        if isinstance(state, dict) and isinstance(state.get("workflow_id"), str):
            workflow_id = state["workflow_id"]
        forwarded = run_input.get("forwarded_props")
        if isinstance(forwarded, dict) and isinstance(forwarded.get("workflow_id"), str):
            workflow_id = forwarded["workflow_id"]

    url = f"http://127.0.0.1:{local_port}/ag-ui/{workflow_id}"
    events_url = f"{dashboard_url.rstrip('/')}/api/relay/events"
    headers = {"Authorization": f"Bearer {token}"}

    try:
        collected_events: list[dict[str, Any]] = []
        async with (
            httpx.AsyncClient(timeout=None) as client,
            client.stream("POST", url, json=run_input) as resp,
        ):
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data_str = line[len("data: ") :]
                try:
                    event = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                collected_events.append(event)

        # POST collected events to the dashboard relay endpoint
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            await client.post(
                events_url,
                json={"events": collected_events},
                headers=headers,
            )
    except Exception as exc:  # noqa: BLE001
        # POST a single error event to the relay endpoint
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
                await client.post(
                    events_url,
                    json={"events": [{"type": "RUN_ERROR", "message": str(exc)}]},
                    headers=headers,
                )
        except Exception:  # noqa: BLE001
            pass


async def _relay_loop(
    dashboard_url: str,
    token: str,
    username: str,  # noqa: ARG001
    local_port: int,
    *,
    uvicorn_server: Any | None = None,
) -> None:
    """Poll the dashboard for relay commands via HTTP long-poll.

    GETs ``/api/relay/commands`` (server holds up to 30s), executes
    received commands locally, and POSTs events back.  Reconnects with
    exponential backoff on errors.
    """
    import signal

    import httpx

    # Resolve Agent Engine URL from config (project-local → global → None)
    from beddel.cli.config import resolve_agent_engine_url

    agent_engine_url = resolve_agent_engine_url()
    if agent_engine_url:
        click.echo(f"Agent Engine: {agent_engine_url}")

    stop_event = asyncio.Event()

    def _handle_signal(*_: object) -> None:
        click.echo("\nDisconnecting...")
        stop_event.set()
        if uvicorn_server is not None:
            uvicorn_server.should_exit = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    commands_url = f"{dashboard_url.rstrip('/')}/api/relay/commands"
    metadata_url = f"{dashboard_url.rstrip('/')}/api/relay/metadata"
    headers = {"Authorization": f"Bearer {token}"}
    poll_timeout = httpx.Timeout(connect=10.0, read=35.0, write=10.0, pool=10.0)

    # Report available workflows to the dashboard on connect and periodically
    async def _report_metadata() -> None:
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0), follow_redirects=True
            ) as client:
                # Fetch workflow list from local runtime
                resp = await client.get(f"http://127.0.0.1:{local_port}/workflows")
                if resp.status_code == 200:
                    workflows = resp.json()
                    await client.post(
                        metadata_url,
                        json={"workflows": workflows},
                        headers=headers,
                    )
                    click.echo(f"Reported {len(workflows)} workflow(s) to dashboard.")
        except Exception:  # noqa: BLE001
            pass  # Best-effort — don't block the relay loop

    backoff = 0.0
    max_backoff = 8.0
    connected = False
    metadata_interval = 60.0  # Re-report metadata every 60s
    last_metadata_report = 0.0

    while not stop_event.is_set():
        try:
            async with httpx.AsyncClient(timeout=poll_timeout) as client:
                resp = await client.get(commands_url, headers=headers)

            if resp.status_code == 200:
                if not connected:
                    click.echo(f"Connected to {dashboard_url}")
                    connected = True
                    await _report_metadata()
                    last_metadata_report = asyncio.get_event_loop().time()
                backoff = 0.0
                command: dict[str, Any] = resp.json()
                await _handle_relay_run(
                    command,
                    local_port,
                    dashboard_url,
                    token,
                    agent_engine_url=agent_engine_url,
                )

            elif resp.status_code == 204:
                if not connected:
                    click.echo(f"Connected to {dashboard_url}")
                    connected = True
                    await _report_metadata()
                    last_metadata_report = asyncio.get_event_loop().time()
                backoff = 0.0
                # Periodically refresh metadata
                now = asyncio.get_event_loop().time()
                if now - last_metadata_report > metadata_interval:
                    await _report_metadata()
                    last_metadata_report = now
                continue

            elif resp.status_code in (401, 403):
                click.echo(
                    "Authentication failed. Check your token and try again.",
                    err=True,
                )
                raise SystemExit(1)

            else:
                # 5xx or unexpected status — treat as transient error
                backoff = min(max(backoff * 2, 1.0), max_backoff)
                click.echo(
                    f"Reconnecting... (server returned {resp.status_code}, "
                    f"retrying in {backoff:.0f}s)",
                    err=True,
                )
                await asyncio.sleep(backoff)

        except SystemExit:
            raise
        except (httpx.HTTPError, OSError):
            if stop_event.is_set():
                break
            backoff = min(max(backoff * 2, 1.0), max_backoff)
            click.echo(
                f"Reconnecting... (retrying in {backoff:.0f}s)",
                err=True,
            )
            await asyncio.sleep(backoff)

    click.echo("Disconnected.")


# ---------------------------------------------------------------------------
# Auto-migration helper
# ---------------------------------------------------------------------------


def _migrate_llm_provider_to_user_prefs(index_store: IndexStore) -> None:
    """Copy llm_provider from config.json to user_prefs if not already set.

    Best-effort migration — exceptions are silently swallowed so startup
    is never blocked.
    """
    try:
        from beddel.cli.config import _SENTINEL, load_global_config

        _existing_pref = asyncio.run(index_store.get_pref("llm_provider"))
        if _existing_pref is None:
            _global_cfg = load_global_config()
            _cfg_llm = _global_cfg.get("llm_provider", _SENTINEL)
            if _cfg_llm is not _SENTINEL:
                asyncio.run(index_store.set_pref("llm_provider", str(_cfg_llm)))
                click.echo(
                    f"Migrated llm_provider='{_cfg_llm}' from config.json to index.db user_prefs",
                    err=True,
                )
    except Exception:
        pass  # Migration is best-effort — don't block startup


# ---------------------------------------------------------------------------
# Shared runtime builder (used by ``serve`` and ``connect``)
# ---------------------------------------------------------------------------


def _build_runtime_app(
    workflow_paths: tuple[Path, ...],
    *,
    dashboard: bool = False,
    tools: tuple[str, ...] = (),
    kit: tuple[Path, ...] = (),
    no_kits: bool = False,
    a2a_enable: bool = False,
    port: int = 8000,
    a2a_advertise_url: str | None = None,
    bind_host: str = "127.0.0.1",
) -> tuple[Any, int, list[str]]:
    """Build a FastAPI app with workflow handlers and optional AG-UI endpoints.

    Returns (app, loaded_count, workflow_ids).
    """
    try:
        from fastapi import FastAPI, Query  # type: ignore[import-not-found, unused-ignore]
        from fastapi.middleware.cors import (  # type: ignore[import-not-found, unused-ignore]
            CORSMiddleware,
        )
    except ImportError:
        click.echo(
            "Missing dependencies. Install the kit packages: "
            "beddel init --provider <gemini|litellm|adk> --yes",
            err=True,
        )
        raise SystemExit(1) from None

    from beddel import __version__

    _ensure_kit_paths()
    _validate_config_paths()

    try:
        from beddel_serve_fastapi.handler import (  # type: ignore[import-not-found]
            create_beddel_handler,
        )
    except ImportError:
        click.echo(
            "Missing dependency. Install the kit packages: "
            "beddel init --provider <gemini|litellm|adk> --yes",
            err=True,
        )
        raise SystemExit(1) from None

    from beddel.adapters.hooks import LifecycleHookManager as _LifecycleHookManager
    from beddel.domain.errors import BeddelError
    from beddel.domain.models import DefaultDependencies, Workflow
    from beddel.domain.parser import WorkflowParser
    from beddel.domain.registry import PrimitiveRegistry
    from beddel.primitives import register_builtins
    from beddel.tools.kits import discover_kits

    app = FastAPI(title="Beddel", version=__version__)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Standalone A2UI HTML renderer (GET / + favicon). No-op if kit absent.
    try:
        from beddel_serve_fastapi.static_routes import (  # type: ignore[import-not-found]
            register_static_routes,
        )

        register_static_routes(app)
    except ImportError:
        pass

    import sqlite3
    from collections import defaultdict

    from beddel.adapters.index_store import IndexStore
    from beddel.domain.kit import KitCollision, KitDiscoveryResult

    registry = PrimitiveRegistry()
    register_builtins(registry)
    discovery_result = discover_kits(_resolve_all_kit_paths(kit))

    # --- Index sync + kit filtering (graceful degradation) ---
    _index_available = False
    _index_store: IndexStore | None = None
    try:
        _index_store = IndexStore()
        asyncio.run(_index_store.sync_kits(discovery_result.manifests))
        _index_available = True
    except (sqlite3.DatabaseError, OSError):
        click.echo(
            "Warning: index.db unavailable, falling back to filesystem discovery",
            err=True,
        )

    # --- Auto-migrate llm_provider from config.json to user_prefs ---
    if _index_available and _index_store is not None:
        _migrate_llm_provider_to_user_prefs(_index_store)

    if _index_available and _index_store is not None:
        _enabled_kit_names: set[str] = {
            k["name"] for k in asyncio.run(_index_store.list_kits(enabled_only=True))
        }
        _filtered_manifests = [
            m for m in discovery_result.manifests if m.kit.name in _enabled_kit_names
        ]
        # Recalculate collisions from filtered set
        _tool_to_kits: dict[str, list[str]] = defaultdict(list)
        for _m in _filtered_manifests:
            for _td in _m.kit.tools:
                _tool_to_kits[_td.name].append(_m.kit.name)
        _filtered_collisions = [
            KitCollision(tool_name=name, kit_names=kits)
            for name, kits in sorted(_tool_to_kits.items())
            if len(kits) > 1
        ]
        discovery_result = KitDiscoveryResult(
            manifests=_filtered_manifests, collisions=_filtered_collisions
        )
    else:
        # Index unavailable: treat all discovered kits as enabled
        _enabled_kit_names = {m.kit.name for m in discovery_result.manifests}

    agent_registry, llm_provider, coordination_strategy_registry = _build_adapter_registries(
        discovery_result, no_kits=no_kits
    )
    parsed_tools = _parse_tool_flags(tools)

    # Flow discovery: explicit -w flags + config.json flows_paths
    config_flow_dirs = _resolve_all_flow_paths(workflow_paths)
    discovered: list[Path] = []
    seen: set[Path] = set()
    for flow_dir in config_flow_dirs:
        if flow_dir.is_file() and flow_dir.suffix in (".yaml", ".yml"):
            resolved = flow_dir.resolve()
            if resolved not in seen:
                seen.add(resolved)
                discovered.append(flow_dir)
                click.echo(f"  Flow: {flow_dir.name}")
        elif flow_dir.is_dir():
            for pattern in ("**/*.yaml", "**/*.yml"):
                for candidate in flow_dir.glob(pattern):
                    try:
                        content = candidate.read_text()
                    except OSError:
                        continue
                    if "name:" in content and "steps:" in content:
                        resolved = candidate.resolve()
                        if resolved not in seen:
                            seen.add(resolved)
                            discovered.append(candidate)
                            click.echo(f"  Discovered: {candidate.name}")
    effective_paths: tuple[Path, ...] = tuple(discovered)
    if not effective_paths:
        click.echo(
            "Warning: No workflows found. Configure flows_paths in ~/.config/beddel/config.json",
            err=True,
        )

    loaded = 0
    all_workflows: dict[str, tuple[Workflow, Path]] = {}

    # Phase 1: Parse all discovered workflows
    for wf_path in effective_paths:
        yaml_str = wf_path.read_text()
        workflow = WorkflowParser.parse(yaml_str)
        all_workflows[workflow.id] = (workflow, wf_path)

    # Phase 2: Sync flows to index + filter by enabled
    if _index_available and _index_store is not None:
        try:
            asyncio.run(_index_store.sync_flows(list(all_workflows.values())))
            _enabled_flow_ids = {
                f["id"] for f in asyncio.run(_index_store.list_flows(enabled_only=True))
            }
            all_workflows = {
                wf_id: (wf, p)
                for wf_id, (wf, p) in all_workflows.items()
                if wf_id in _enabled_flow_ids
            }
        except (sqlite3.DatabaseError, OSError):
            click.echo(
                "Warning: index.db flow sync failed, using all discovered flows",
                err=True,
            )

    # Phase 3: Pre-flight kit dependency check (warn, don't block)
    _available_kit_names_pf = {m.kit.name for m in discovery_result.manifests}
    for _wf_id, (wf, _wf_p) in all_workflows.items():
        if wf.requires_kits:
            _missing = [k for k in wf.requires_kits if k not in _available_kit_names_pf]
            if _missing:
                click.echo(
                    f"  ⚠ {wf.name}: missing kits {_missing} — flow will appear disabled",
                    err=True,
                )

    # Phase 4: Mount enabled workflows
    for _wf_id, (workflow, wf_path) in all_workflows.items():
        wf_parent = wf_path.parent.resolve()

        def _make_workflow_loader(root: Path) -> Callable[[str], Workflow]:
            """Return a workflow loader scoped to *root*."""

            def _loader(name: str) -> Workflow:
                target = (root / name).resolve()
                if not target.is_relative_to(root):
                    raise BeddelError(
                        code="BEDDEL-CLI-001",
                        message=f"Workflow path escapes base directory: {name}",
                    )
                if not target.exists():
                    raise BeddelError(
                        code="BEDDEL-CLI-002",
                        message=(f"Sub-workflow not found: {name} (resolved: {target})"),
                    )
                return WorkflowParser.parse(target.read_text())

            return _loader

        deps = DefaultDependencies(
            llm_provider=llm_provider,
            agent_registry=agent_registry,
            coordination_strategy_registry=coordination_strategy_registry or None,
            tool_registry=_build_tool_registry(
                workflow,
                parsed_tools,
                kit_paths=list(kit) if kit else None,
                no_kits=no_kits,
                discovery_result=discovery_result,
            ),
            workflow_loader=_make_workflow_loader(wf_parent),
            registry=registry,
            lifecycle_hooks=_LifecycleHookManager(),
        )
        router = create_beddel_handler(
            workflow,
            deps=deps,
        )
        app.include_router(router, prefix=f"/workflows/{workflow.id}")
        click.echo(f"  Mounted: /workflows/{workflow.id} ({wf_path.name})")
        loaded += 1

    # ── Workflow listing endpoint (always mounted — consumed by index.html) ──
    # When dashboard=True, the ag-ui listing router provides a richer GET /workflows.
    # This minimal version serves the standalone launcher (beddel launch).
    if not dashboard:

        @app.get("/workflows")  # type: ignore[untyped-decorator, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
        async def _list_all_workflows() -> list[dict[str, Any]]:
            """Return summary list of all mounted workflows for the launcher."""
            results: list[dict[str, Any]] = []
            for wf_id, (wf, _) in all_workflows.items():
                results.append(
                    {
                        "id": wf_id,
                        "name": wf.name,
                        "description": wf.description or "",
                        "version": wf.version or "1.0",
                        "step_count": len(wf.steps),
                        "input_schema": wf.input_schema if wf.input_schema else None,
                    }
                )
            return results

    if dashboard:
        try:
            from beddel_ag_ui.endpoint import (  # type: ignore[import-not-found]
                create_agui_endpoint,
            )
        except ImportError:
            click.echo(
                "Warning: ag-ui-kit not available. "
                "Install ag-ui-protocol to enable AG-UI endpoints.",
                err=True,
            )
        else:
            for wf_id, (wf, wf_path_) in all_workflows.items():
                wf_deps = DefaultDependencies(
                    llm_provider=llm_provider,
                    agent_registry=agent_registry,
                    coordination_strategy_registry=coordination_strategy_registry or None,
                    tool_registry=_build_tool_registry(
                        wf,
                        parsed_tools,
                        kit_paths=list(kit) if kit else None,
                        no_kits=no_kits,
                        discovery_result=discovery_result,
                    ),
                    workflow_loader=_make_workflow_loader(wf_path_.parent.resolve()),
                    registry=registry,
                    lifecycle_hooks=_LifecycleHookManager(),
                )
                agui_router = create_agui_endpoint(wf, deps=wf_deps)
                app.include_router(agui_router, prefix=f"/ag-ui/{wf_id}")
                click.echo(f"  AG-UI: /ag-ui/{wf_id} ({wf_path_.name})")

            # ── Unified AG-UI endpoint (CopilotKit HttpAgent target) ─────
            from beddel_ag_ui.unified import (  # type: ignore[import-not-found]
                create_unified_agui_endpoint,
            )

            from beddel.domain.executor import WorkflowExecutor as _WFExec

            _agui_executors: dict[str, tuple[Any, Any]] = {}
            for _wf_id, (_wf, _wf_path) in all_workflows.items():
                _wf_deps = DefaultDependencies(
                    llm_provider=llm_provider,
                    agent_registry=agent_registry,
                    coordination_strategy_registry=coordination_strategy_registry or None,
                    tool_registry=_build_tool_registry(
                        _wf,
                        parsed_tools,
                        kit_paths=list(kit) if kit else None,
                        no_kits=no_kits,
                        discovery_result=discovery_result,
                    ),
                    workflow_loader=_make_workflow_loader(_wf_path.parent.resolve()),
                    registry=registry,
                    lifecycle_hooks=_LifecycleHookManager(),
                )
                _executor = _WFExec(registry, deps=_wf_deps)
                _agui_executors[_wf_id] = (_wf, _executor)

            unified_router = create_unified_agui_endpoint(_agui_executors)
            app.include_router(unified_router, prefix="/ag-ui")
            click.echo(f"  AG-UI unified: /ag-ui ({len(_agui_executors)} workflow(s))")

            # ── Workflow listing endpoints (consumed by Live view) ──────────────
            from beddel_ag_ui.listing import (  # type: ignore[import-not-found]
                create_workflow_listing_router,
            )

            listing_router = create_workflow_listing_router(all_workflows)
            app.include_router(listing_router, prefix="/workflows")

    # ── A2A server (Agent Card + JSON-RPC routes) ──────────────────────────
    # Mounts ONLY when:
    #   1. a2a_enable=True (set by serve() only — not connect/launch)
    #   2. serve-a2a-kit is discovered and enabled in the kit index
    #   3. no_kits is False (--no-kits suppresses all kit functionality)
    _a2a_kit_available = (
        (
            not no_kits
            and _index_available
            and _index_store is not None
            and "serve-a2a-kit" in _enabled_kit_names
        )
        if _index_available
        else False
    )

    if a2a_enable and _a2a_kit_available:
        try:
            from a2a.server.request_handlers import (  # type: ignore[import-not-found, unused-ignore]
                DefaultRequestHandler,
            )
            from a2a.server.routes import (  # type: ignore[import-not-found]
                add_a2a_routes_to_fastapi,
                create_agent_card_routes,
                create_jsonrpc_routes,
            )
            from a2a.server.tasks import InMemoryTaskStore  # type: ignore[import-not-found]
            from beddel_serve_a2a import (  # type: ignore[import-not-found]
                BeddelA2AExecutor,
                build_agent_card,
            )

            # Resolve public URL: CLI option (Click resolves env) → default loopback
            _a2a_token = os.environ.get("A2A_AUTH_TOKEN")
            _public_url = a2a_advertise_url or f"http://127.0.0.1:{port}"

            # Parse hostname for loopback detection (not substring match)
            # Also consider bind_host: if listener is on 0.0.0.0/::, it's non-loopback
            from urllib.parse import urlparse as _urlparse

            _loopback_addrs = ("127.0.0.1", "localhost", "::1")
            _parsed_host = _urlparse(_public_url).hostname or ""
            _bind_is_loopback = bind_host in _loopback_addrs
            _is_loopback = _parsed_host in _loopback_addrs and _bind_is_loopback

            # Fail-closed: refuse non-loopback A2A without auth token
            if not _is_loopback and not _a2a_token:
                raise click.ClickException(
                    "A2A_AUTH_TOKEN required for non-loopback A2A. "
                    f"Set the env var or use --a2a-advertise-url http://127.0.0.1:{port}"
                )

            # Build A2A registry from all_workflows (independent of AG-UI executors)
            from beddel.domain.executor import WorkflowExecutor as _A2AExec

            _a2a_registry: dict[str, tuple[Any, Any]] = {}
            for _wf_id, (_wf, _wf_path) in all_workflows.items():
                _a2a_deps = DefaultDependencies(
                    llm_provider=llm_provider,
                    agent_registry=agent_registry,
                    coordination_strategy_registry=coordination_strategy_registry or None,
                    tool_registry=_build_tool_registry(
                        _wf,
                        parsed_tools,
                        kit_paths=list(kit) if kit else None,
                        no_kits=no_kits,
                        discovery_result=discovery_result,
                    ),
                    workflow_loader=_make_workflow_loader(_wf_path.parent.resolve()),
                    registry=registry,
                    lifecycle_hooks=_LifecycleHookManager(),
                )
                _a2a_exec = _A2AExec(registry, deps=_a2a_deps)
                _a2a_registry[_wf_id] = (_wf, _a2a_exec)

            agent_card = build_agent_card(
                workflows=_a2a_registry,
                public_base_url=_public_url,
                include_security=bool(_a2a_token),
            )
            a2a_executor = BeddelA2AExecutor(_a2a_registry)
            task_store = InMemoryTaskStore()
            a2a_handler = DefaultRequestHandler(
                agent_executor=a2a_executor,
                task_store=task_store,
                agent_card=agent_card,
            )

            # Bearer auth middleware for A2A routes (skip if no token = loopback-only)
            if _a2a_token:
                from secrets import compare_digest as _compare_digest

                from starlette.middleware.base import (  # type: ignore[import-not-found, unused-ignore]
                    BaseHTTPMiddleware,
                )
                from starlette.responses import (  # type: ignore[import-not-found, unused-ignore]
                    JSONResponse as _StarletteJSON,
                )

                _token_ref = _a2a_token  # capture for closure

                class _A2ABearerAuthMiddleware(BaseHTTPMiddleware):  # type: ignore[misc, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
                    async def dispatch(self, request: Any, call_next: Any) -> Any:
                        if request.url.path.startswith("/a2a"):
                            auth = request.headers.get("authorization", "")
                            if not auth.startswith("Bearer ") or not _compare_digest(
                                auth[7:], _token_ref
                            ):
                                return _StarletteJSON({"error": "Unauthorized"}, status_code=401)
                        return await call_next(request)

                app.add_middleware(_A2ABearerAuthMiddleware)

            add_a2a_routes_to_fastapi(
                app,
                agent_card_routes=create_agent_card_routes(agent_card),
                jsonrpc_routes=create_jsonrpc_routes(a2a_handler, rpc_url="/a2a"),
            )

            # Legacy alias for backward compat
            from starlette.responses import RedirectResponse as _RedirectResp

            @app.get("/.well-known/agent.json")  # type: ignore[untyped-decorator, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
            async def _legacy_agent_card() -> Any:
                return _RedirectResp("/.well-known/agent-card.json", status_code=301)

            # Register shutdown handler (use on_shutdown list — on_event is deprecated)
            app.router.on_shutdown.append(a2a_handler.aclose)

            if not _a2a_registry:
                click.echo(
                    "  A2A: WARNING — no workflows, Agent Card has zero skills",
                    err=True,
                )
            click.echo(f"  A2A: /.well-known/agent-card.json ({len(_a2a_registry)} workflow(s))")
            click.echo(f"  A2A RPC: POST {_public_url}/a2a")
            if _a2a_token:
                click.echo("  A2A auth: bearer token required")

        except ImportError:
            # serve-a2a-kit enabled in manifest but Python package not importable
            raise click.ClickException(
                "serve-a2a-kit is enabled but beddel_serve_a2a is not importable. "
                "Run: pip install -e repo/kits/serve-a2a-kit/"
            ) from None
        except click.ClickException:
            raise  # re-raise our own errors (auth token missing, etc.)
        except Exception as exc:
            raise click.ClickException(f"A2A kit setup failed: {exc}") from exc
    elif a2a_enable and not _a2a_kit_available:
        logger.debug("A2A not mounted: serve-a2a-kit not discovered or not enabled in kit index")

    # ── Index API endpoints (unconditional — not gated by dashboard flag) ──
    from fastapi.responses import JSONResponse  # type: ignore[import-not-found, unused-ignore]

    @app.get("/api/kits")  # type: ignore[untyped-decorator, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
    async def api_kits(enabled: str | None = Query(None)) -> JSONResponse:
        if _index_store is None:
            return JSONResponse(
                status_code=503,
                content={"error": "Index unavailable. Run beddel connect to build the index."},
            )
        if enabled == "true":
            kits = await _index_store.list_kits(enabled_only=True)
        else:
            kits = await _index_store.list_kits()
        for kit_row in kits:
            kit_row["enabled"] = bool(kit_row["enabled"])
        return JSONResponse(content=kits)

    @app.get("/api/flows")  # type: ignore[untyped-decorator, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
    async def api_flows(enabled: str | None = Query(None)) -> JSONResponse:
        if _index_store is None:
            return JSONResponse(
                status_code=503,
                content={"error": "Index unavailable. Run beddel connect to build the index."},
            )
        if enabled == "true":
            flows = await _index_store.list_flows(enabled_only=True)
        else:
            flows = await _index_store.list_flows()
        for flow_row in flows:
            flow_row["enabled"] = bool(flow_row["enabled"])
        return JSONResponse(content=flows)

    @app.get("/health")  # type: ignore[untyped-decorator, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # Lightweight workflow listing for the standalone A2UI renderer.
    # In dashboard mode the richer listing router is mounted at /workflows.
    if not dashboard:
        # Pre-compute available kit names for pre-flight deps check
        _available_kit_names = {m.kit.name for m in discovery_result.manifests}

        @app.get("/workflows")  # type: ignore[untyped-decorator, unused-ignore]  # shortcut: TD-5 moves concrete web adapters to kits
        async def list_workflows() -> list[dict[str, Any]]:
            results: list[dict[str, Any]] = []
            for wf, _ in all_workflows.values():
                required = wf.requires_kits or []
                missing = [k for k in required if k not in _available_kit_names]
                results.append(
                    {
                        "id": wf.id,
                        "name": wf.name,
                        "description": wf.description or "",
                        "input_schema": wf.input_schema or {},
                        "requires_kits": required,
                        "deps_satisfied": len(missing) == 0,
                        "missing_kits": missing,
                    }
                )
            return results

    # ── Agent Engine sidebar routes (guarded — absent when vertexai not installed) ──
    try:
        from beddel.serve.agent_engine.adapter import _AVAILABLE as _AE_AVAILABLE  # type: ignore[import-not-found, unused-ignore]  # noqa: I001

        if _AE_AVAILABLE:
            _ae_project = "beddel-beta"
            try:
                from beddel_deploy_agent_engine.adc import check_adc as _check_adc_fn  # type: ignore[import-not-found]  # noqa: I001

                _adc_info = _check_adc_fn()
                if _adc_info.get("project_id"):
                    _ae_project = _adc_info["project_id"]
            except ImportError:
                pass
            from beddel.serve.agent_engine import (  # noqa: I001
                VertexAgentEngineAdapter,
                register_agent_engine_routes,
            )

            _ae_adapter = VertexAgentEngineAdapter(project=_ae_project)
            register_agent_engine_routes(app, _ae_adapter)
            click.echo("  Agent Engine sidebar: /api/agent-engine/")
    except Exception:  # noqa: BLE001
        click.echo("Warning: Agent Engine sidebar unavailable (vertexai not configured)", err=True)

    return app, loaded, list(all_workflows.keys())


@cli.command()
@click.option("--host", default="127.0.0.1", help="Bind host.")
@click.option("--port", default=8000, type=int, help="Bind port.")
@click.option(
    "--workflow",
    "-w",
    "workflow_paths",
    multiple=True,
    type=click.Path(exists=True, path_type=Path),
    help="Workflow YAML file to serve (repeatable).",
)
@click.option(
    "--tool",
    "-t",
    "tools",
    multiple=True,
    help="Register tool as name=module:function.",
)
@click.option(
    "--kit",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Load kit from path.",
)
@click.option("--no-kits", is_flag=True, default=False, help="Disable kit discovery.")
@click.option(
    "--mcp",
    is_flag=True,
    default=False,
    help="Start as MCP server instead of FastAPI.",
)
@click.option(
    "--transport",
    type=click.Choice(["stdio", "streamable-http"]),
    default="stdio",
    help="MCP transport (default: stdio).",
)
@click.option(
    "--name",
    "server_name",
    default="Beddel Workflows",
    help="MCP server name.",
)
@click.option(
    "--a2a-advertise-url",
    "a2a_advertise_url",
    default=None,
    envvar="A2A_PUBLIC_URL",
    help="Public URL advertised in A2A Agent Card (env: A2A_PUBLIC_URL).",
)
def serve(
    host: str,
    port: int,
    workflow_paths: tuple[Path, ...],
    tools: tuple[str, ...],
    kit: tuple[Path, ...],
    *,
    mcp: bool,
    transport: str,
    server_name: str,
    no_kits: bool,
    a2a_advertise_url: str | None,
) -> None:
    """Start a FastAPI server exposing workflows as SSE endpoints."""
    # MCP mode — branch early, skip FastAPI
    if mcp:
        _ensure_kit_paths()
        try:
            from beddel_serve_mcp.server import BeddelMCPServer  # type: ignore[import-not-found]
        except ImportError:
            click.echo(
                "Missing dependency. Install missing kits: beddel init",
                err=True,
            )
            raise SystemExit(1) from None

        from beddel.domain.parser import WorkflowParser

        if workflow_paths:
            server = BeddelMCPServer(server_name)
            for wf_path in workflow_paths:
                workflow = WorkflowParser.parse(wf_path.read_text())
                server.register_workflow(workflow)
        else:
            from beddel_serve_mcp.server import create_mcp_server

            server = create_mcp_server(Path("."), name=server_name)

        click.echo(f"Beddel MCP Server: {server_name}", err=True)
        click.echo(f"  Workflows: {server.tool_count}", err=True)
        click.echo(f"  Transport: {transport}", err=True)
        if transport != "stdio":
            click.echo(f"  Listening: http://{host}:{port}", err=True)

        server.run(transport=transport, host=host, port=port)
        return

    try:
        import uvicorn  # type: ignore[import-not-found, unused-ignore]
    except ImportError:
        click.echo(
            "Missing dependencies. Install the kit packages: "
            "beddel init --provider <gemini|litellm|adk> --yes",
            err=True,
        )
        raise SystemExit(1) from None

    from beddel import __version__

    app, loaded, wf_ids = _build_runtime_app(
        workflow_paths,
        tools=tools,
        kit=kit,
        no_kits=no_kits,
        a2a_enable=True,
        port=port,
        a2a_advertise_url=a2a_advertise_url,
        bind_host=host,
    )

    click.echo(f"Beddel v{__version__} — {loaded} workflow(s)")
    click.echo(f"Listening on http://{host}:{port}")
    click.echo(f"Health: http://{host}:{port}/health")

    # Inject BEDDEL_FLOWS_DIR so file_write can save to flows directory
    from beddel.cli.config import resolve_flows_paths as _resolve_fp

    _flows = _resolve_fp()
    if _flows:
        os.environ["BEDDEL_FLOWS_DIR"] = str(_flows[0])

    uvicorn.run(app, host=host, port=port, log_level="info")


@cli.command()
@click.argument("flow_path", type=click.Path(exists=True))
@click.option(
    "--project",
    envvar="GOOGLE_CLOUD_PROJECT",
    default="beddel-beta",
    help="GCP project ID (env: GOOGLE_CLOUD_PROJECT).",
)
@click.option(
    "--region",
    envvar="CLOUD_ML_REGION",
    default="us-central1",
    help="Vertex AI region (env: CLOUD_ML_REGION).",
)
@click.option(
    "--staging-bucket",
    envvar="STAGING_BUCKET",
    default="gs://beddel-workflows",
    help="GCS staging bucket (env: STAGING_BUCKET).",
)
def deploy(flow_path: str, project: str, region: str, staging_bucket: str) -> None:
    """Deploy a Beddel flow to Vertex AI Agent Engine.

    Requires ADC: gcloud auth application-default login
    """
    try:
        from beddel_deploy_agent_engine import (  # type: ignore[import-not-found]
            check_adc,
            deploy_flow_to_agent_engine,
        )
    except ImportError:
        click.echo(
            "Deploy kit not installed. Run: beddel init\n"
            "Or install manually: pip install 'google-adk>=2.0.0' "
            "'google-cloud-aiplatform[adk,agent_engines]'",
            err=True,
        )
        raise SystemExit(1) from None

    # Check ADC credentials
    adc_status = check_adc()
    if not adc_status["configured"]:
        click.echo(f"Error: {adc_status['error']}", err=True)
        raise SystemExit(1)

    # Deploy
    click.echo(f"Deploying {flow_path} to Agent Engine ({project}/{region})...")
    try:
        result = deploy_flow_to_agent_engine(
            flow_path=Path(flow_path),
            project=project,
            region=region,
            staging_bucket=staging_bucket,
        )
    except Exception as exc:
        click.echo(f"Deploy failed: {exc}", err=True)
        raise SystemExit(1) from None

    click.echo("\n✅ Deployed successfully!")
    click.echo(f"  Resource: {result.resource_name}")
    click.echo(f"  Console:  {result.console_url}")


@cli.command()
@click.option("--port", default=8080, type=int, help="Bind port (default: 8080).")
@click.option("--no-browser", is_flag=True, default=False, help="Do not open the browser.")
def launch(port: int, *, no_browser: bool) -> None:
    """Launch the Beddel flow runner in your browser.

    When the environment is not set up — no database, or the kits that
    serve the wizard are missing — this asks for the provider, the kits
    directory and consent to install, then bootstraps.  Declining writes
    nothing.  On first run only the onboarding wizard is served; after
    onboarding, all discovered flows are.

    Opens ``http://localhost:<port>``.  Runs until Ctrl+C.
    """
    import warnings
    import webbrowser

    from beddel import __version__

    # Immediate banner — gives instant feedback before any slow imports
    click.echo(f"\n  Beddel Launch v{__version__}")
    click.echo("  ─────────────────────────")

    # Determine verbose mode from parent logging config
    _verbose = logging.getLogger().level <= logging.DEBUG

    # Pre-flight — BOTH halves must hold: the database must exist AND the
    # kits that serve the wizard must be installed, because the wizard is
    # served by those kits rather than by the wheel itself.
    from beddel.cli.init import is_bootstrapped, prompt_bootstrap

    if not is_bootstrapped() and not prompt_bootstrap():
        raise SystemExit(0)

    try:
        import uvicorn  # type: ignore[import-not-found, unused-ignore]
    except ImportError:
        click.echo(
            "  ✗ The kits are installed but their Python packages are not importable.\n"
            "    Re-run the install: beddel init --provider <name> --kits-dir <DIR> --yes",
            err=True,
        )
        raise SystemExit(1) from None

    # Suppress warnings during startup (litellm, pydantic, authlib, etc.)
    if not _verbose:
        warnings.filterwarnings("ignore")
        logging.disable(logging.WARNING)

    try:
        click.echo("  Loading kits...")

        # Setup belongs to the terminal: the provider choice there decides
        # which provider kit is installed, and a browser form cannot install
        # one.  So the browser serves usage EXAMPLES plus the project's own
        # configured flows — never the setup wizard.
        from beddel.flows import EXAMPLE_WORKFLOWS, get_bundled_workflow_path

        examples = tuple(get_bundled_workflow_path(n) for n in EXAMPLE_WORKFLOWS)
        flow_paths = tuple(_resolve_all_flow_paths(examples))
        click.echo("  Discovering flows...")
        app, loaded, wf_ids = _build_runtime_app(flow_paths)
    finally:
        # Restore warnings/logging regardless of success or failure
        if not _verbose:
            warnings.resetwarnings()
            logging.disable(logging.NOTSET)

    url = f"http://localhost:{port}"

    # Inject BEDDEL_FLOWS_DIR so file_write can save to flows directory
    from beddel.cli.config import resolve_flows_paths as _resolve_fp

    _flows = _resolve_fp()
    if _flows:
        os.environ["BEDDEL_FLOWS_DIR"] = str(_flows[0])

    # Smart browser open — wait for server to actually start
    click.echo(f"  Starting server on port {port}...")

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    async def _serve_and_open() -> None:
        task = asyncio.ensure_future(server.serve())
        # Wait until uvicorn signals it's ready
        while not server.started:
            await asyncio.sleep(0.05)
        click.echo(f"\n  Ready at {url} — {loaded} flow(s)")
        click.echo("  Press Ctrl+C to stop\n")
        if not no_browser:
            webbrowser.open(url)
        await task

    try:
        asyncio.run(_serve_and_open())
    except KeyboardInterrupt:
        click.echo("\n  Stopped.")


# ---------------------------------------------------------------------------
# Kit / Flow shared helpers
# ---------------------------------------------------------------------------


def _check_index_exists() -> IndexStore:
    """Check that index.db exists and return an IndexStore instance.

    Raises SystemExit(1) with error message if index.db is missing.
    """
    from beddel.adapters.index_store import _DEFAULT_DB_PATH, IndexStore

    db_path = Path(_DEFAULT_DB_PATH).expanduser()
    if not db_path.exists():
        click.echo(
            "No index found. Run `beddel connect` first to build the index.",
            err=True,
        )
        raise SystemExit(1)
    return IndexStore(db_path)


# ---------------------------------------------------------------------------
# Kit management commands
# ---------------------------------------------------------------------------


@cli.group()
def kit() -> None:
    """Manage solution kits."""


_OFFICIAL_REPO = "botanarede/beddel"
_OFFICIAL_BRANCH = "main"
_KITS_PREFIX = "kits"
_REGISTRY_URL = (
    f"https://raw.githubusercontent.com/{_OFFICIAL_REPO}"
    f"/{_OFFICIAL_BRANCH}/{_KITS_PREFIX}/registry.json"
)
_REGISTRY_TIMEOUT = 5  # seconds


@dataclasses.dataclass
class _KitEntry:
    name: str
    version: str
    description: str


@dataclasses.dataclass
class _KitManifestLike:
    """Lightweight stand-in for KitManifest when built from registry.json HTTP fetch."""

    kit: _KitEntry


def _fetch_registry_http() -> list[_KitManifestLike]:
    """Fetch kits/registry.json via HTTP and return lightweight manifest objects.

    Raises on any failure (network error, non-200, timeout, bad JSON) so the
    caller can fall back to git.
    """
    import json as _json
    import urllib.request

    with urllib.request.urlopen(_REGISTRY_URL, timeout=_REGISTRY_TIMEOUT) as resp:
        if resp.status != 200:
            raise OSError(f"HTTP {resp.status} from registry URL")
        data = _json.loads(resp.read().decode())

    return [
        _KitManifestLike(
            kit=_KitEntry(
                name=entry["name"],
                version=entry.get("version", "0.1.0"),
                description=entry.get("description", ""),
            )
        )
        for entry in data
    ]


def _resolve_kit_source(source: str) -> Path:
    """Resolve a kit source to a local directory path.

    Supports:
    - Local path: ``./my-kit/`` or ``/abs/path/to/kit``
    - GitHub explicit: ``github:owner/repo/kits/kit-name``
    - Short name: ``provider-litellm-kit`` (resolves to official repo)

    Returns:
        Path to a local directory containing ``kit.yaml``.
    """
    import shutil
    import subprocess
    import tempfile

    local = Path(source)
    if local.is_dir() and (local / "kit.yaml").is_file():
        return local

    # Parse GitHub source
    if source.startswith("github:"):
        # github:owner/repo/kits/kit-name[@branch]
        rest = source[len("github:") :]
        parts = rest.split("/")
        if len(parts) < 3:
            click.echo(
                f"Invalid github source: {source}\nExpected: github:owner/repo/path/to/kit",
                err=True,
            )
            raise SystemExit(1)
        owner_repo = f"{parts[0]}/{parts[1]}"
        kit_path = "/".join(parts[2:])
        branch = _OFFICIAL_BRANCH
        if "@" in parts[-1]:
            last, branch = parts[-1].rsplit("@", 1)
            kit_path = "/".join(parts[2:-1] + [last])
    else:
        # Short name: treat as official repo kit
        owner_repo = _OFFICIAL_REPO
        kit_path = f"{_KITS_PREFIX}/{source}"
        branch = _OFFICIAL_BRANCH

    # Download via git sparse checkout
    tmp = Path(tempfile.mkdtemp(prefix="beddel-kit-"))
    url = f"https://github.com/{owner_repo}.git"
    click.echo(f"Fetching {kit_path} from {owner_repo}@{branch}...")

    git = shutil.which("git")
    if git is None:
        click.echo("Error: git is required for remote kit install", err=True)
        raise SystemExit(1)

    try:
        subprocess.run(
            [
                git,
                "clone",
                "--depth=1",
                "--filter=blob:none",
                "--sparse",
                f"--branch={branch}",
                url,
                str(tmp / "repo"),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [git, "sparse-checkout", "set", "--no-cone", kit_path],
            check=True,
            capture_output=True,
            text=True,
            cwd=str(tmp / "repo"),
        )
    except subprocess.CalledProcessError as exc:
        click.echo(f"Failed to fetch kit: {exc.stderr or exc.stdout}", err=True)
        raise SystemExit(1) from None

    result_dir = tmp / "repo" / kit_path
    if not (result_dir / "kit.yaml").is_file():
        click.echo(
            f"Kit not found at {kit_path} in {owner_repo}@{branch}",
            err=True,
        )
        raise SystemExit(1)

    return result_dir


def _discover_remote_kits() -> list[Any]:
    """Fetch available kit manifests from the official repository.

    Tries HTTP fetch of ``kits/registry.json`` first (fast, no git required).
    Falls back to git sparse-checkout of ``kits/*/kit.yaml`` if HTTP fails.

    Returns a list of objects with ``.kit.name``, ``.kit.version``,
    ``.kit.description`` attributes.
    """
    # --- HTTP path (fast, no git binary needed) ---
    try:
        return _fetch_registry_http()
    except Exception:  # noqa: BLE001
        click.echo(
            "Warning: HTTP registry unavailable, falling back to git…",
            err=True,
        )

    # --- Git fallback (original K3A.6 mechanism) ---
    import shutil
    import subprocess
    import tempfile

    from beddel.domain.errors import KitManifestError
    from beddel.domain.kit import parse_kit_manifest

    git = shutil.which("git")
    if git is None:
        click.echo("Error: git is required for kit discovery", err=True)
        raise SystemExit(1)

    url = f"https://github.com/{_OFFICIAL_REPO}.git"
    tmp_dir = Path(tempfile.mkdtemp(prefix="beddel-discover-"))

    try:
        # 1. Sparse clone (metadata only, no blobs)
        subprocess.run(
            [
                git,
                "clone",
                "--depth=1",
                "--filter=blob:none",
                "--sparse",
                f"--branch={_OFFICIAL_BRANCH}",
                url,
                str(tmp_dir / "repo"),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

        # 2. Set sparse-checkout to only fetch kit manifests
        subprocess.run(
            [
                git,
                "sparse-checkout",
                "set",
                "--no-cone",
                f"{_KITS_PREFIX}/*/kit.yaml",
            ],
            check=True,
            capture_output=True,
            text=True,
            cwd=str(tmp_dir / "repo"),
        )

        # 3. Walk cloned directory for kit.yaml files
        repo_kits = tmp_dir / "repo" / _KITS_PREFIX
        manifests: list[Any] = []

        for manifest_path in sorted(repo_kits.glob("*/kit.yaml")):
            try:
                parsed = parse_kit_manifest(manifest_path)
                manifests.append(parsed)
            except (KitManifestError, Exception) as exc:  # noqa: BLE001
                kit_name = manifest_path.parent.name
                click.echo(
                    f"Warning: skipping invalid manifest for '{kit_name}': {exc}",
                    err=True,
                )

        return manifests

    except subprocess.CalledProcessError as exc:
        click.echo(
            f"Failed to discover kits: {exc.stderr or exc.stdout}",
            err=True,
        )
        raise SystemExit(1) from None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _interactive_kit_discovery(*, as_json: bool = False) -> None:
    """Enter interactive kit discovery mode.

    Lists available kits from the official repository and allows the user
    to select which ones to install. Groups kits by category (derived from
    name prefix), marks already-installed kits, and either:

    - outputs JSON (``--json`` flag),
    - prints the list and exits on non-TTY (CI/pipe),
    - or presents an interactive numbered prompt on TTY.
    """
    import asyncio
    import json

    click.echo("Fetching available kits from official repository…", err=True)
    manifests = _discover_remote_kits()

    if not manifests:
        click.echo("No kits found.", err=True)
        return

    # Determine installed kit names (graceful if index doesn't exist)
    installed_names: set[str] = set()
    try:
        from beddel.adapters.index_store import _DEFAULT_DB_PATH, IndexStore

        db_path = Path(_DEFAULT_DB_PATH).expanduser()
        if db_path.exists():
            store = IndexStore(db_path)
            rows = asyncio.run(store.list_kits())
            installed_names = {r["name"] for r in rows}
    except Exception:  # noqa: BLE001
        pass  # pre-init state — treat all as uninstalled

    # Group by category (infer from name prefix: "provider-", "agent-", etc.)
    def _category(name: str) -> str:
        parts = name.split("-")
        return parts[0] if len(parts) > 1 else "other"

    groups: dict[str, list[Any]] = {}
    for m in manifests:
        cat = _category(m.kit.name)
        groups.setdefault(cat, []).append(m)

    # Build flat numbered list for selection
    flat: list[Any] = []
    for cat in sorted(groups):
        for m in groups[cat]:
            flat.append(m)

    # JSON output mode
    if as_json:
        output = [
            {
                "name": m.kit.name,
                "version": m.kit.version,
                "description": m.kit.description,
                "category": _category(m.kit.name),
                "installed": m.kit.name in installed_names,
            }
            for m in flat
        ]
        click.echo(json.dumps(output, indent=2))
        return

    # Format display list
    def _fmt_row(idx: int, m: Any) -> str:
        installed_marker = " (installed ✓)" if m.kit.name in installed_names else ""
        cat = _category(m.kit.name)
        return f"  {idx:>3}. {m.kit.name:<40} v{m.kit.version:<8} [{cat}]{installed_marker}"

    lines: list[str] = []
    current_cat = None
    for i, m in enumerate(flat, start=1):
        cat = _category(m.kit.name)
        if cat != current_cat:
            lines.append(f"\n[{cat}]")
            current_cat = cat
        lines.append(_fmt_row(i, m))

    click.echo("\n".join(lines))

    # Non-TTY mode: print list and exit
    if not sys.stdin.isatty():
        return

    # TTY interactive mode
    click.echo("\nSelect kits to install (comma-separated numbers, 'a' for all, 'q' to quit):")
    selection = click.prompt("", default="q", prompt_suffix="")

    if not selection or selection.strip().lower() in ("q", "quit"):
        return

    # Parse selection into indices
    selected_indices: list[int] = []
    if selection.strip().lower() in ("a", "all"):
        selected_indices = [
            i for i, m in enumerate(flat, start=1) if m.kit.name not in installed_names
        ]
    else:
        for part in selection.split(","):
            part = part.strip()
            if "-" in part:
                try:
                    lo, hi = part.split("-", 1)
                    selected_indices.extend(range(int(lo), int(hi) + 1))
                except ValueError:
                    click.echo(f"Ignoring invalid range: {part!r}", err=True)
            else:
                try:
                    selected_indices.append(int(part))
                except ValueError:
                    click.echo(f"Ignoring invalid selection: {part!r}", err=True)

    # De-duplicate, validate, and install
    seen: set[int] = set()
    for idx in selected_indices:
        if idx in seen:
            continue
        seen.add(idx)
        if not (1 <= idx <= len(flat)):
            click.echo(f"Skipping out-of-range selection: {idx}", err=True)
            continue
        m = flat[idx - 1]
        if m.kit.name in installed_names:
            click.echo(f"Skipping already-installed kit: {m.kit.name}")
            continue
        click.echo(f"\nInstalling {m.kit.name}…")
        try:
            kit_dir = _resolve_kit_source(m.kit.name)
            from beddel.domain.errors import KitManifestError
            from beddel.domain.kit import KitLanguageTarget, parse_kit_manifest

            manifest = parse_kit_manifest(kit_dir / "kit.yaml")
            deps = manifest.kit.dependencies
            raw_py = manifest.kit.targets.get("python")
            if raw_py:
                try:
                    lt = KitLanguageTarget(**raw_py)
                    if lt.dependencies:
                        deps = lt.dependencies
                except Exception:  # noqa: BLE001
                    pass

            if deps:
                from beddel.cli.init import install_requirements

                if not install_requirements(deps):
                    raise RuntimeError(f"Failed to install dependencies for {m.kit.name}")

            import shutil

            target = Path("./kits") / manifest.kit.name
            shutil.copytree(str(kit_dir), str(target), dirs_exist_ok=True)
            click.echo(f"Installed {manifest.kit.name} v{manifest.kit.version} to {target}")
        except (KitManifestError, SystemExit, Exception) as exc:  # noqa: BLE001
            click.echo(f"Failed to install {m.kit.name}: {exc}", err=True)


@kit.command("install")
@click.argument("source", required=False, default=None)
@click.option("--global", "global_install", is_flag=True, help="Install to ~/.beddel/kits/")
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Output available kits as JSON (discovery mode only).",
)
def kit_install(source: str | None, *, global_install: bool, as_json: bool) -> None:
    """Install a solution kit from a local directory or GitHub.

    SOURCE can be:

    \b
      Local path:    ./my-kit/
      Kit name:      provider-litellm-kit  (fetches from official repo)
      GitHub path:   github:owner/repo/kits/kit-name

    When SOURCE is omitted, enters interactive discovery mode.
    """
    if source is None:
        return _interactive_kit_discovery(as_json=as_json)

    import shutil

    from beddel.domain.errors import KitManifestError
    from beddel.domain.kit import parse_kit_manifest

    # 1. Resolve source to local directory
    kit_dir = _resolve_kit_source(source)
    kit_yaml = kit_dir / "kit.yaml"

    # 2. Validate manifest
    try:
        manifest = parse_kit_manifest(kit_yaml)
    except KitManifestError as exc:
        click.echo(f"Invalid kit manifest: {exc.message}", err=True)
        raise SystemExit(1) from None

    # 3. Install the declared Python package requirements
    #    (prefer targets.python.dependencies)
    from beddel.domain.kit import KitLanguageTarget

    deps = manifest.kit.dependencies  # fallback (top-level)
    raw_py = manifest.kit.targets.get("python")
    if raw_py:
        try:
            lt = KitLanguageTarget(**raw_py)
            if lt.dependencies:
                deps = lt.dependencies
        except Exception:
            pass

    if deps:
        from beddel.cli.init import install_requirements

        if not install_requirements(deps):
            click.echo("Failed to install dependencies", err=True)
            raise SystemExit(1) from None

    # 4. Copy kit directory to target
    kit_name = manifest.kit.name
    if global_install:
        target = Path.home() / ".beddel" / "kits" / kit_name
    else:
        target = Path("./kits") / kit_name

    try:
        shutil.copytree(str(kit_dir), str(target), dirs_exist_ok=True)
    except shutil.Error as exc:
        click.echo(f"Failed to copy kit: {exc}", err=True)
        raise SystemExit(1) from None

    click.echo(f"Installed {kit_name} v{manifest.kit.version} to {target}")


@kit.command("list")
@click.option("--json", "is_json", is_flag=True, default=False, help="Output as JSON array.")
def kit_list(*, is_json: bool = False) -> None:
    """List all indexed solution kits."""
    import json as json_mod

    index_store = _check_index_exists()
    kits = asyncio.run(index_store.list_kits())

    if not kits:
        if is_json:
            click.echo(json_mod.dumps([]))
        else:
            click.echo("No kits found.")
        return

    if is_json:
        data = [
            {
                "name": k["name"],
                "version": k["version"],
                "enabled": bool(k["enabled"]),
                "category": k["category"],
                "port": k["port"],
            }
            for k in kits
        ]
        click.echo(json_mod.dumps(data))
        return

    rows: list[tuple[str, str, str, str, str]] = []
    for k in kits:
        enabled = "\u2713" if k["enabled"] else "\u2717"
        rows.append((k["name"], k["version"], enabled, k["category"], k["port"]))

    headers = ("NAME", "VERSION", "ENABLED", "CATEGORY", "PORT")
    widths = [max(len(h), max(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    click.echo(fmt.format(*headers))
    click.echo(fmt.format(*("-" * w for w in widths)))
    for row in rows:
        click.echo(fmt.format(*row))


@kit.command("enable")
@click.argument("name")
def kit_enable(name: str) -> None:
    """Enable a solution kit by name."""
    index_store = _check_index_exists()
    updated = asyncio.run(index_store.set_kit_enabled(name, True))
    if updated:
        click.echo(f"Enabled kit: {name}")
    else:
        click.echo(f"Kit not found: {name}", err=True)
        raise SystemExit(1)


@kit.command("disable")
@click.argument("name")
def kit_disable(name: str) -> None:
    """Disable a solution kit by name."""
    index_store = _check_index_exists()
    updated = asyncio.run(index_store.set_kit_enabled(name, False))
    if updated:
        click.echo(f"Disabled kit: {name}")
    else:
        click.echo(f"Kit not found: {name}", err=True)
        raise SystemExit(1)


@kit.command("doctor")
def kit_doctor() -> None:
    """Check all registered kits and disable those with missing dependencies.

    Scans the kit_index in SQLite, validates pip dependencies for each
    enabled kit, and marks kits with unresolvable deps as enabled=0.
    Reports a summary of healthy vs disabled kits.
    """
    index_store = _check_index_exists()
    kits = asyncio.run(index_store.list_kits())
    if not kits:
        click.echo("No kits registered. Run: beddel init")
        return

    _ensure_kit_paths()

    from beddel.tools.kits import _validate_dependencies

    healthy: list[str] = []
    disabled: list[str] = []
    already_disabled: list[str] = []

    for kit_entry in kits:
        name = kit_entry["name"]
        if not kit_entry["enabled"]:
            already_disabled.append(name)
            continue

        kit_path = Path(kit_entry["path"])
        kit_yaml = kit_path / "kit.yaml"
        if not kit_yaml.is_file():
            # Kit path no longer exists — disable
            asyncio.run(index_store.set_kit_enabled(name, False))
            disabled.append(name)
            continue

        import yaml as _yaml

        try:
            manifest_data = _yaml.safe_load(kit_yaml.read_text())
        except Exception:
            asyncio.run(index_store.set_kit_enabled(name, False))
            disabled.append(name)
            continue

        # Extract deps from targets.python.dependencies
        targets = manifest_data.get("targets", {}) if isinstance(manifest_data, dict) else {}
        py_target = targets.get("python", {}) if isinstance(targets, dict) else {}
        deps = py_target.get("dependencies", []) if isinstance(py_target, dict) else []

        if deps:
            missing = _validate_dependencies(deps)
            if missing:
                asyncio.run(index_store.set_kit_enabled(name, False))
                disabled.append(name)
                continue

        healthy.append(name)

    # Report
    click.echo("\n🩺 Kit Doctor Report")
    click.echo(f"{'=' * 40}")
    click.echo(f"  Healthy:          {len(healthy)}")
    click.echo(f"  Disabled (now):   {len(disabled)}")
    click.echo(f"  Already disabled: {len(already_disabled)}")
    click.echo()

    if disabled:
        click.echo("  Kits disabled due to missing deps:")
        for name in disabled:
            click.echo(f"    ✗ {name}")
        click.echo()
        click.echo("  Re-enable after installing deps: beddel kit enable <name>")

    if healthy:
        click.echo(f"  ✓ {len(healthy)} kits operational")
    click.echo()


@kit.command("export")
@click.argument("workflow_path", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--format",
    "fmt",
    required=True,
    type=click.Choice(["skill", "kit", "mcp", "endpoint"]),
    help="Output format for the exported workflow.",
)
@click.option(
    "--output",
    "-o",
    "output_dir",
    type=click.Path(path_type=Path),
    default=".",
    help="Output directory (default: current directory).",
)
def kit_export(workflow_path: Path, fmt: str, output_dir: Path) -> None:
    """Export a workflow as a skill, kit, MCP server, or endpoint."""
    import yaml

    from beddel.cli.export import export_endpoint, export_kit, export_mcp, export_skill

    raw = yaml.safe_load(workflow_path.read_text())
    if not isinstance(raw, dict):
        click.echo("Error: workflow file must be a YAML mapping.", err=True)
        raise SystemExit(1)

    workflow_meta: dict[str, Any] = {
        "name": raw.get("name", workflow_path.stem),
        "description": raw.get("description", ""),
        "version": raw.get("version", "1.0"),
        "id": raw.get("id", workflow_path.stem),
        "steps": raw.get("steps", []),
        "source_path": workflow_path.resolve(),
        "input_schema": raw.get("input_schema"),
    }

    generators = {
        "skill": export_skill,
        "kit": export_kit,
        "mcp": export_mcp,
        "endpoint": export_endpoint,
    }

    result_path = generators[fmt](workflow_meta, output_dir.resolve())
    click.echo(f"Exported {fmt}: {result_path}")


# ---------------------------------------------------------------------------
# Flow management commands
# ---------------------------------------------------------------------------


@cli.group()
def flow() -> None:
    """Manage workflow flows."""


@flow.command("list")
@click.option("--json", "is_json", is_flag=True, default=False, help="Output as JSON array.")
def flow_list(*, is_json: bool = False) -> None:
    """List all indexed workflow flows."""
    import json as json_mod

    index_store = _check_index_exists()
    flows = asyncio.run(index_store.list_flows())

    if not flows:
        if is_json:
            click.echo(json_mod.dumps([]))
        else:
            click.echo("No flows found.")
        return

    if is_json:
        data = [
            {
                "id": f["id"],
                "name": f["name"],
                "enabled": bool(f["enabled"]),
                "category": f["category"],
                "step_count": f["step_count"],
            }
            for f in flows
        ]
        click.echo(json_mod.dumps(data))
        return

    rows: list[tuple[str, str, str, str, str]] = []
    for f in flows:
        enabled = "\u2713" if f["enabled"] else "\u2717"
        rows.append((f["id"], f["name"], enabled, f["category"], str(f["step_count"])))

    headers = ("ID", "NAME", "ENABLED", "CATEGORY", "STEPS")
    widths = [max(len(h), max(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    click.echo(fmt.format(*headers))
    click.echo(fmt.format(*("-" * w for w in widths)))
    for row in rows:
        click.echo(fmt.format(*row))


@flow.command("enable")
@click.argument("flow_id")
def flow_enable(flow_id: str) -> None:
    """Enable a workflow flow by ID."""
    index_store = _check_index_exists()
    updated = asyncio.run(index_store.set_flow_enabled(flow_id, True))
    if updated:
        click.echo(f"Enabled flow: {flow_id}")
    else:
        click.echo(f"Flow not found: {flow_id}", err=True)
        raise SystemExit(1)


@flow.command("disable")
@click.argument("flow_id")
def flow_disable(flow_id: str) -> None:
    """Disable a workflow flow by ID."""
    index_store = _check_index_exists()
    updated = asyncio.run(index_store.set_flow_enabled(flow_id, False))
    if updated:
        click.echo(f"Disabled flow: {flow_id}")
    else:
        click.echo(f"Flow not found: {flow_id}", err=True)
        raise SystemExit(1)
