"""The installed package and MCP handshake must identify the same release."""
import json
from pathlib import Path
import tomllib

from orchestrator import __version__
from orchestrator.config import Settings
from orchestrator.mcp_shim import create_mcp_server


def test_mode_enhancement_release_identity():
    assert __version__ == '1.0.4'


def test_package_and_mcp_release_versions_match(tmp_path):
    root = Path(__file__).parents[1]
    plugin = root / 'plugin'
    assert create_mcp_server(Settings(data_dir=tmp_path)).create_initialization_options().server_version == __version__
    assert not (plugin / 'plugin.json').exists(), 'Legacy root plugin/plugin.json must be removed for single-manifest convergence'
    manifest_path = plugin / '.codex-plugin' / 'plugin.json'
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    assert manifest['name'] == 'tri-orchestrator'
    assert manifest['version'] == __version__
    assert manifest['hooks'] == './hooks/hooks.json'
    assert manifest['skills'] == './skills/'
    assert manifest['mcpServers'] == './.mcp.json'
    assert isinstance(manifest.get('interface'), dict) and manifest['interface'].get('displayName')
    hooks_path = plugin / 'hooks' / 'hooks.json'
    assert hooks_path.is_file()
    hooks_cfg = json.loads(hooks_path.read_text(encoding='utf-8'))
    assert set(hooks_cfg.get('hooks', {}).keys()) == {'SessionStart', 'PostCompact', 'UserPromptSubmit', 'Stop'}
    assert tomllib.loads((plugin / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version'] == __version__
    for lock in (plugin / 'uv.lock', root / 'uv.lock'):
        packages = tomllib.loads(lock.read_text(encoding='utf-8'))['package']
        assert next(p for p in packages if p['name'] == 'tri-orchestrator')['version'] == __version__


def test_local_verification_collector_console_entry():
    plugin = Path(__file__).parents[1] / 'plugin'
    scripts = tomllib.loads((plugin / 'pyproject.toml').read_text(encoding='utf-8'))['project']['scripts']
    assert scripts == {
        'tri-orchestrator-mcp': 'orchestrator.mcp_shim:main',
        'tri-orchestrator-daemon': 'orchestrator.daemon:main',
        'tri-orchestrator-verify': 'orchestrator.verify_runner:main',
        'tri-orchestrator-hook': 'orchestrator.hook_runner:main',
        'tri-orchestrator-challenge': 'orchestrator.challenge_runner:main',
    }
    mcp_cfg = json.loads((plugin / '.mcp.json').read_text(encoding='utf-8'))
    env_vars = set(mcp_cfg['mcpServers']['tri_orchestrator']['env_vars'])
    assert 'TRI_ORCH_GIT_BACKEND' in env_vars
    assert 'TRI_ORCH_TOOL_TIER' in env_vars
    assert 'TRI_ORCH_HOST_WAKE' in env_vars


def test_every_daemon_env_setting_is_forwarded_by_the_mcp_allow_list():
    """Codex starts the shim with only ``env_vars``; the shim-spawned daemon inherits that filtered env."""
    import re

    plugin = Path(__file__).parents[1] / 'plugin'
    src = plugin / 'src' / 'orchestrator'
    read = set()
    for path in src.glob('*.py'):
        read |= set(re.findall(r'TRI_ORCH_[A-Z0-9_]+', path.read_text(encoding='utf-8')))
    # Hook-only (hooks.json launches tri-orchestrator-hook) and test/debug-only switches.
    not_forwarded = {
        'TRI_ORCH_BASE_URL', 'TRI_ORCH_HOOK_TIMEOUT_SEC',
        'TRI_ORCH_HOOK_PROJECTION_CHECK', 'TRI_ORCH_MANIFEST_AUDIT', 'TRI_ORCH_MANIFEST_INLINE_THRESHOLD',
    }
    mcp_cfg = json.loads((plugin / '.mcp.json').read_text(encoding='utf-8'))
    env_vars = set(mcp_cfg['mcpServers']['tri_orchestrator']['env_vars'])
    assert {'TRI_ORCH_STALE_BACKGROUND', 'TRI_ORCH_STARTUP_COMPACT_SEC',
            'TRI_ORCH_UPGRADE_BACKUP_RETENTION_DAYS'} <= read
    assert sorted(read - not_forwarded - env_vars) == []
