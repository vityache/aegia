"""SG guidance reaches Hermes' real session prompt without a provider call."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

# AIAgent initializes process-wide auth/tool registries. Keep that native
# lifecycle out of other tests, following Hermes' own prompt-section tests.
PROBE = r'''
import importlib.util
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("aegia_plugin", root / "__init__.py", submodule_search_locations=[str(root)])
plugin = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin
spec.loader.exec_module(plugin)

from hermes_cli import plugins
from hermes_cli.plugins_manifest import parse_manifest_file
from agent.system_prompt import build_system_prompt
from run_agent import AIAgent
from aegia_plugin.core.action_state import GUIDANCE, SECTION_ID
from aegia_plugin.surfaces import ACTION_STATE_PROMPT_POSITION

manager = plugins.PluginManager()
manager._discovered = True
plugins.get_plugin_manager = lambda: manager
plugin.register(plugins.PluginContext(parse_manifest_file(root / "plugin.yaml", root, "test", ""), manager))

def agent(session):
    return AIAgent(api_key="test-key", base_url="https://openrouter.ai/api/v1",
                   model="test/model", provider="openrouter", platform="telegram",
                   quiet_mode=True, skip_context_files=True, skip_memory=True,
                   session_id=session)

if sys.argv[2] == "render":
    section = next(s for s in manager.render_system_prompt_sections({"session_id": "contract"}) if s.id == SECTION_ID)
    assert section.plugin == "aegia"
    assert section.position == ACTION_STATE_PROMPT_POSITION == "after_memory"
    assert section.content == GUIDANCE
    real = agent("action-state-new")
    prompt = build_system_prompt(real)
    assert GUIDANCE in prompt
    assert prompt.index("## Plugin Context: " + SECTION_ID) < prompt.index("Conversation started:")
    assert GUIDANCE not in real._cached_system_prompt_static
else:
    existing = agent("action-state-existing")
    assert GUIDANCE in build_system_prompt(existing)
    manager._system_prompt_sections.pop(SECTION_ID)
    assert GUIDANCE in build_system_prompt(existing)
    assert GUIDANCE not in build_system_prompt(agent("action-state-after-removal"))
manager.unload()
print(json.dumps({"verified": sys.argv[2]}))
'''


@pytest.mark.parametrize("mode", ["render", "remove"])
def test_action_state_native_prompt_contract(tmp_path, mode):
    env = dict(os.environ, HERMES_HOME=str(tmp_path / "native-home"),
               HERMES_DISABLE_LAZY_INSTALLS="1", PYTHONDONTWRITEBYTECODE="1",
               OPENROUTER_API_KEY="test-key", OPENAI_API_KEY="test-key")
    result = subprocess.run([sys.executable, "-c", PROBE, str(Path(__file__).resolve().parents[1]), mode],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr[-6000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"verified": mode}
