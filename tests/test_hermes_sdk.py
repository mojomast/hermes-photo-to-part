import importlib.util
import sys
from pathlib import Path

from hermes_sdk import tool
from hermes_sdk.testing import FakeServices, TestHost


def test_sdk_approval_and_tool_hooks(tmp_path):
    root = Path(__file__).resolve().parents[1] / "plugin"
    spec = importlib.util.spec_from_file_location(
        "photo_sdk_hooks", root / "__init__.py", submodule_search_locations=[str(root)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    services = FakeServices(session_id="photo-sdk")
    with TestHost(module.plugin, services=services) as host:
        approved = host.fire_hook(tool.before_call, {
            "tool_name": "photo_part_build",
            "args": {"script": str(tmp_path / "build.py")},
            "session_id": "photo-sdk",
        })
        assert any(isinstance(item, dict) and item.get("action") == "approve" for item in approved), approved
        unrelated = host.fire_hook(tool.before_call, {
            "tool_name": "read_file",
            "args": {"path": str(tmp_path / "note.txt")},
            "session_id": "other",
        })
        assert not any(item is not None for item in unrelated)
