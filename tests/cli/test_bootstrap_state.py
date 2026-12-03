"""Tests for the bootstrap pre-flight state and flow isolation.

The ``beddel launch`` pre-flight asks two questions, not one: is the
database provisioned, and are the kits that serve the wizard installed?
These tests pin both halves, the removal of the legacy config.json
shortcut, and the first-run isolation of configured flow paths.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from beddel.cli.commands import cli
from beddel.cli.init import (
    PROVIDER_KITS,
    REQUIRED_KITS,
    base_kits_present,
    is_bootstrapped,
)

_ALL_GEMINI_KITS = [k["name"] for k in REQUIRED_KITS + PROVIDER_KITS["gemini"]]


def _install_fake_kits(kits_dir: Path, names: list[str]) -> None:
    """Create the minimum on-disk shape that counts as an installed kit."""
    for name in names:
        kit = kits_dir / name
        kit.mkdir(parents=True, exist_ok=True)
        (kit / "kit.yaml").write_text(f"name: {name}\nversion: 0.1.0\n")


# ---------------------------------------------------------------------------
# base_kits_present — the half the original guard forgot
# ---------------------------------------------------------------------------


def test_base_kits_absent_when_nothing_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no kits_paths configured there is nothing to discover."""
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [])
    assert base_kits_present() is False


def test_base_kits_absent_when_only_some_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A partial install does not satisfy the pre-flight."""
    _install_fake_kits(tmp_path, [REQUIRED_KITS[0]["name"]])
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [tmp_path])
    assert base_kits_present("gemini") is False


def test_base_kits_absent_without_the_provider_kit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The provider kit is required: without an LLM the example flows fail.

    This is the case the first version of the check missed — the two base
    kits are enough to SERVE a page, so the environment looked ready while
    every flow with an ``llm`` step would fail.
    """
    _install_fake_kits(tmp_path, [k["name"] for k in REQUIRED_KITS])
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [tmp_path])
    assert base_kits_present("gemini") is False


def test_base_kits_present_when_all_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Base kits plus the provider kit satisfy the check."""
    _install_fake_kits(tmp_path, _ALL_GEMINI_KITS)
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [tmp_path])
    assert base_kits_present("gemini") is True


def test_base_kits_follows_the_configured_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no provider argument, the configured provider decides the check."""
    _install_fake_kits(tmp_path, _ALL_GEMINI_KITS)
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [tmp_path])

    monkeypatch.setattr("beddel.cli.config.resolve_llm_provider", lambda: "gemini")
    assert base_kits_present() is True

    # litellm needs a kit that is not installed here
    monkeypatch.setattr("beddel.cli.config.resolve_llm_provider", lambda: "litellm")
    assert base_kits_present() is False


def test_is_bootstrapped_needs_both_halves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A provisioned database alone is not enough — the kits serve the runner."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr("beddel.cli.init.BEDDEL_DATA_DIR", data_dir)
    monkeypatch.setattr("beddel.cli.config.resolve_llm_provider", lambda: "gemini")

    kits_dir = tmp_path / "kits"
    _install_fake_kits(kits_dir, _ALL_GEMINI_KITS)

    # Database missing, kits present
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [kits_dir])
    assert is_bootstrapped() is False

    # Database present, kits missing
    (data_dir / "index.db").write_text("")
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [tmp_path / "empty"])
    assert is_bootstrapped() is False

    # Both present
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [kits_dir])
    assert is_bootstrapped() is True


# ---------------------------------------------------------------------------
# Legacy shortcut removal
# ---------------------------------------------------------------------------


def test_onboarding_not_complete_from_config_project_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``project_name`` in config.json no longer skips the wizard.

    The old fallback treated an unreadable store plus a legacy config key
    as proof of a finished onboarding, which silently suppressed the
    wizard on any machine carrying an older config file.
    """
    from beddel.cli import config as config_mod

    monkeypatch.setattr(
        config_mod, "load_global_config", lambda: {"project_name": "legacy-project"}
    )

    class _Boom:
        def __init__(self, *_a, **_k):
            raise OSError("store unreadable")

    monkeypatch.setattr("beddel.adapters.index_store.IndexStore", _Boom)

    assert config_mod.is_onboarding_complete() is False


# ---------------------------------------------------------------------------
# init: the non-interactive path requires an explicit provider
# ---------------------------------------------------------------------------


def test_init_requires_explicit_provider() -> None:
    """There is no silent default provider — the caller must choose one."""
    result = CliRunner().invoke(cli, ["init", "--yes"])

    assert result.exit_code != 0
    assert "--provider" in result.output


def test_init_rejects_unknown_provider() -> None:
    """An unsupported provider is refused rather than silently accepted."""
    result = CliRunner().invoke(cli, ["init", "--yes", "--provider", "nope"])

    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# initialize — kits already present still get their declared dependencies
# ---------------------------------------------------------------------------

_LITELLM_REQ = "litellm>=1.93,<2"


def _install_kits_with_deps(kits_dir: Path, deps: dict[str, list[str]]) -> None:
    """Create kits whose manifests declare Python dependencies."""
    for name, requirements in deps.items():
        kit = kits_dir / name
        kit.mkdir(parents=True, exist_ok=True)
        dep_lines = "".join(f"      - '{req}'\n" for req in requirements)
        (kit / "kit.yaml").write_text(
            f"name: {name}\nversion: 0.1.0\ntargets:\n  python:\n    dependencies:\n{dep_lines}"
        )


def _litellm_kit_deps() -> dict[str, list[str]]:
    names = [k["name"] for k in REQUIRED_KITS + PROVIDER_KITS["litellm"]]
    deps = {name: [f"{name}-dep>=1.0"] for name in names}
    deps["provider-litellm-kit"] = [_LITELLM_REQ]
    return deps


@pytest.fixture
def isolated_init(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """Point init at a temp data dir and record every dependency install."""
    from beddel.cli import init as init_mod

    monkeypatch.setattr(init_mod, "BEDDEL_DATA_DIR", tmp_path / "data")
    monkeypatch.delenv("BEDDEL_KIT_PATHS", raising=False)

    def _no_download(*_a: object, **_k: object) -> bool:
        raise AssertionError("present kits must not be downloaded again")

    monkeypatch.setattr(init_mod, "install_required_kits", _no_download)

    calls: list[list[str]] = []

    def _record(packages: list[str], *, quiet: bool = False) -> bool:
        calls.append(list(packages))
        return True

    monkeypatch.setattr(init_mod, "install_requirements", _record)
    return calls


def test_init_installs_deps_of_kits_already_present(
    isolated_init: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Present kits are not just registered: their declared deps get installed."""
    from beddel.cli.init import initialize

    kits_dir = tmp_path / "kits"
    deps = _litellm_kit_deps()
    _install_kits_with_deps(kits_dir, deps)
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [kits_dir])

    initialize("litellm", kits_dir)

    assert sorted(map(tuple, isolated_init)) == sorted(tuple(v) for v in deps.values())
    assert [_LITELLM_REQ] in isolated_init, "a comma requirement stays one element"


def test_init_installs_deps_of_kits_found_via_env_paths(
    isolated_init: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The BEDDEL_KIT_PATHS branch installs declared deps as well."""
    from beddel.cli.init import initialize

    env_dir = tmp_path / "env-kits"
    _install_kits_with_deps(env_dir, _litellm_kit_deps())
    monkeypatch.setenv("BEDDEL_KIT_PATHS", str(env_dir))
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [])

    initialize("litellm", tmp_path / "unused")

    assert [_LITELLM_REQ] in isolated_init


def test_init_exits_1_when_a_present_kit_dep_fails(
    isolated_init: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed dependency install of a present kit is a failed init."""
    from beddel.cli import init as init_mod

    kits_dir = tmp_path / "kits"
    _install_kits_with_deps(kits_dir, _litellm_kit_deps())
    monkeypatch.setattr("beddel.cli.config.resolve_kits_paths", lambda: [kits_dir])
    monkeypatch.setattr(init_mod, "install_requirements", lambda *_a, **_k: False)

    with pytest.raises(SystemExit) as exc_info:
        init_mod.initialize("litellm", kits_dir)

    assert exc_info.value.code == 1


def test_install_required_kits_keeps_comma_requirement_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A downloaded kit's ``litellm>=1.93,<2`` reaches the installer as one element."""
    from beddel.cli import init as init_mod

    calls: list[list[str]] = []

    def _record(packages: list[str], *, quiet: bool = False) -> bool:
        calls.append(list(packages))
        return True

    kits_dir = tmp_path / "kits"

    def _fake_install_kit(name: str, dest: Path, mode: str = "full") -> Path:
        _install_kits_with_deps(dest, {name: [_LITELLM_REQ]})
        return dest / name

    monkeypatch.setattr(init_mod, "install_requirements", _record)
    monkeypatch.setattr("beddel.kit_manager.sources.install_kit", _fake_install_kit)
    db_path = tmp_path / "data" / "index.db"
    monkeypatch.setattr(init_mod, "BEDDEL_DATA_DIR", tmp_path / "data")
    init_mod.provision_sqlite()

    kits = [{"name": "provider-litellm-kit", "reason": "test"}]
    assert init_mod.install_required_kits(db_path, kits_dir, kits) is True
    assert calls == [[_LITELLM_REQ]]


def test_bundled_flows_name_no_retired_gemini_model() -> None:
    """Bundled flows must not name a Gemini model that was shut down."""
    from beddel.flows import BUNDLED_WORKFLOWS, get_bundled_workflow_path

    for name in BUNDLED_WORKFLOWS:
        text = get_bundled_workflow_path(name).read_text()
        assert "gemini-2.5-flash" not in text, name
        assert "gemini-2.0-flash" not in text, name


# ---------------------------------------------------------------------------
# _persist_kits_dir — the chosen directory is the consent
# ---------------------------------------------------------------------------


def test_persist_kits_dir_writes_global_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The chosen directory replaces kits_paths in the global config."""
    from beddel.cli import config as config_mod
    from beddel.cli.init import _persist_kits_dir

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"kits_paths": ["/old/place"], "dev": True}) + "\n")
    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_PATH", cfg_path)
    monkeypatch.setattr(config_mod, "find_project_config", lambda *_a, **_k: None)

    chosen = tmp_path / "chosen"
    _persist_kits_dir(chosen)

    written = json.loads(cfg_path.read_text())
    assert written["kits_paths"] == [str(chosen)]
    assert written["dev"] is True, "unrelated keys survive the write"


def test_persist_kits_dir_respects_project_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A project-local kits_paths wins, so the global file is left alone."""
    from beddel.cli import config as config_mod
    from beddel.cli.init import _persist_kits_dir

    project_cfg = tmp_path / ".beddel.json"
    project_cfg.write_text(json.dumps({"kits_paths": ["kits"]}) + "\n")
    global_cfg = tmp_path / "config.json"
    global_cfg.write_text(json.dumps({"kits_paths": ["/untouched"]}) + "\n")

    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_PATH", global_cfg)
    monkeypatch.setattr(config_mod, "find_project_config", lambda *_a, **_k: project_cfg)

    _persist_kits_dir(tmp_path / "ignored")

    assert json.loads(global_cfg.read_text())["kits_paths"] == ["/untouched"]


# ---------------------------------------------------------------------------
# only_explicit — configured flows must not reach the wizard menu
# ---------------------------------------------------------------------------


def _write_flow(path: Path, flow_id: str) -> Path:
    """Write a schema-valid minimal workflow."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""id: {flow_id}
name: {flow_id.replace("_", " ").title()}
description: Minimal workflow used as a discovery fixture.
version: "1.0"
input_schema:
  type: object
  properties: {{}}
  required: []
steps:
  - id: noop
    primitive: tool
    config:
      tool: noop_tool
      arguments: {{}}
"""
    )
    return path


def test_example_workflows_exclude_the_setup_wizard() -> None:
    """Setup is configured in the terminal, so it is not a browser example.

    The provider question decides which provider kit gets installed, and a
    browser form cannot install a kit — so re-asking there would let a user
    select a provider whose kit is absent.
    """
    from beddel.flows import BUNDLED_WORKFLOWS, EXAMPLE_WORKFLOWS

    assert "setup" not in EXAMPLE_WORKFLOWS
    assert "setup" in BUNDLED_WORKFLOWS, "still runnable via: beddel run --bundled setup"
    assert len(EXAMPLE_WORKFLOWS) == 3
    assert set(EXAMPLE_WORKFLOWS) <= set(BUNDLED_WORKFLOWS)


def test_every_example_workflow_ships_in_the_package() -> None:
    """Each advertised example resolves to a real bundled file."""
    from beddel.flows import EXAMPLE_WORKFLOWS, get_bundled_workflow_path

    for name in EXAMPLE_WORKFLOWS:
        path = get_bundled_workflow_path(name)
        assert path.exists(), f"example '{name}' is advertised but missing"
        assert path.suffix == ".yaml"


# ---------------------------------------------------------------------------
# beddel init — safe and truthful about where the kits live
# ---------------------------------------------------------------------------


@pytest.fixture
def init_config(
    isolated_init: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """Keep the global config inside tmp_path and ignore any project config."""
    from beddel.cli import config as config_mod

    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_PATH", cfg_path)
    monkeypatch.setattr(config_mod, "find_project_config", lambda *_a, **_k: None)
    return cfg_path


def _invoke_init(*extra: str) -> Result:
    result = CliRunner().invoke(cli, ["init", "--provider", "gemini", "--yes", *extra])
    assert result.exit_code == 0, result.output
    return result


async def test_register_kit_in_db_on_index_created_by_index_store(tmp_path: Path) -> None:
    """The IndexStore table has no default timestamps, so init must write them."""
    import sqlite3

    from beddel.adapters.index_store import IndexStore
    from beddel.cli.init import register_kit_in_db

    db_path = tmp_path / "index.db"
    await IndexStore(db_path).list_kits()

    register_kit_in_db(db_path, "core-kit", tmp_path / "core-kit")

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT name, discovered_at, updated_at FROM kit_index").fetchall()
    assert [row[0] for row in rows] == ["core-kit"]
    assert all(row[1] and row[2] for row in rows)


def test_init_force_keeps_the_kits_dir_when_kits_come_from_elsewhere(
    init_config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--force recreates the database only; it never deletes a kits directory."""
    env_dir = tmp_path / "env-kits"
    _install_fake_kits(env_dir, _ALL_GEMINI_KITS)
    monkeypatch.setenv("BEDDEL_KIT_PATHS", str(env_dir))
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "SENTINEL").touch()

    result = _invoke_init("--force", "--kits-dir", str(mine))

    assert (mine / "SENTINEL").exists()
    assert "Removed stale local kits" not in result.output


def test_init_header_names_the_download_target_and_creates_nothing(
    init_config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The header line is the download target; it is not created when unused."""
    env_dir = tmp_path / "env-kits"
    _install_fake_kits(env_dir, _ALL_GEMINI_KITS)
    monkeypatch.setenv("BEDDEL_KIT_PATHS", str(env_dir))
    target = tmp_path / "target"

    result = _invoke_init("--kits-dir", str(target))

    assert f"Kits (download target): {target}" in result.output
    assert not target.exists()


def test_install_manifest_deps_reports_an_invalid_kit_yaml(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A broken manifest is a failed kit with its path named, not a traceback."""
    from beddel.cli.init import install_manifest_deps

    kit = tmp_path / "ag-ui-kit"
    kit.mkdir()
    (kit / "kit.yaml").write_text("name: [unclosed\n")

    assert install_manifest_deps(kit) is False
    assert str(kit / "kit.yaml") in capsys.readouterr().err


def test_init_with_env_kit_paths_leaves_global_kits_paths_unchanged(
    init_config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kits found via BEDDEL_KIT_PATHS are not recorded as --kits-dir."""
    init_config.write_text(json.dumps({"kits_paths": [str(tmp_path / "pre")]}) + "\n")
    env_dir = tmp_path / "env-kits"
    _install_fake_kits(env_dir, _ALL_GEMINI_KITS)
    monkeypatch.setenv("BEDDEL_KIT_PATHS", str(env_dir))

    _invoke_init("--kits-dir", str(tmp_path / "other"))

    assert json.loads(init_config.read_text())["kits_paths"] == [str(tmp_path / "pre")]


def test_init_with_global_kits_paths_keeps_it_and_downloads_nothing(
    init_config: Path, tmp_path: Path
) -> None:
    """A global kits_paths that holds every kit is used, not overwritten."""
    configured = tmp_path / "configured"
    _install_fake_kits(configured, _ALL_GEMINI_KITS)
    init_config.write_text(json.dumps({"kits_paths": [str(configured)]}) + "\n")
    default_dir = tmp_path / "default"

    result = _invoke_init("--kits-dir", str(default_dir))

    assert json.loads(init_config.read_text())["kits_paths"] == [str(configured)]
    assert f"already present in {configured}" in result.output
    assert not default_dir.exists()


def test_init_uses_a_kits_dir_that_already_holds_every_kit(
    init_config: Path, tmp_path: Path
) -> None:
    """A populated --kits-dir is used as is and recorded, never downloaded over."""
    mine = tmp_path / "mine"
    _install_fake_kits(mine, _ALL_GEMINI_KITS)
    for name in _ALL_GEMINI_KITS:
        (mine / name / "SENTINEL").touch()

    result = _invoke_init("--kits-dir", str(mine))

    assert f"already present in {mine}" in result.output
    assert all((mine / name / "SENTINEL").exists() for name in _ALL_GEMINI_KITS)
    assert json.loads(init_config.read_text())["kits_paths"] == [str(mine)]


def test_register_kit_in_db_keeps_discovered_at_on_reregistration(tmp_path: Path) -> None:
    """A re-registration moves updated_at but keeps the first discovered_at."""
    import sqlite3

    from beddel.cli import init as init_mod

    db_path = tmp_path / "index.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE kit_index (name TEXT PRIMARY KEY, version TEXT NOT NULL, "
            "path TEXT NOT NULL, discovered_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO kit_index VALUES ('core-kit', '0.1.0', '/old', 'first', 'first')"
        )

    init_mod.register_kit_in_db(db_path, "core-kit", tmp_path / "core-kit")

    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT discovered_at, updated_at, path FROM kit_index").fetchone()
    assert row[0] == "first"
    assert row[1] != "first"
    assert row[2] == str(tmp_path / "core-kit")
