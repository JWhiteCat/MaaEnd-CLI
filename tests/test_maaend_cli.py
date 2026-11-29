"""Unit and integration tests for maaend-cli."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from maaend_cli.cli import main
from maaend_cli.interface import InterfaceSpec, deep_merge, key_name_to_vk
from maaend_cli.mxu_config import MxuConfig, build_execution_plan
from maaend_cli.updater import extract_release_zip, is_protected_path

MAAEND_ROOT = Path(__file__).resolve().parents[2]


def test_key_name_to_vk():
    assert key_name_to_vk("R") == 82
    assert key_name_to_vk("E") == 69
    assert key_name_to_vk("1") == 49
    assert key_name_to_vk("F1") == 0x70
    assert key_name_to_vk("F4") == 0x73
    assert key_name_to_vk("Space") == 0x20
    assert key_name_to_vk("KeyF") == ord("F")
    assert key_name_to_vk("Digit2") == ord("2")
    assert key_name_to_vk("Ctrl+R") == 82


def test_deep_merge():
    base = {"A": {"attach": {"monday": True}, "enabled": False}, "B": [1, 2]}
    deep_merge(base, {"A": {"attach": {"tuesday": True}}, "B": [3]})
    assert base == {"A": {"attach": {"monday": True, "tuesday": True}, "enabled": False}, "B": [3]}


def test_protected_paths_and_zip_extraction(tmp_path: Path):
    assert is_protected_path("config/mxu-MaaEnd.json")
    assert is_protected_path("Config/foo.json")
    assert is_protected_path("debug/maafw.log")
    assert is_protected_path("cache/etag.json")
    assert is_protected_path("cli/pyproject.toml")
    assert is_protected_path("MaaEnd-CLI/pyproject.toml")
    assert is_protected_path("MaaEnd/.git/config")
    assert is_protected_path("../escape.txt")
    assert not is_protected_path("interface.json")
    assert not is_protected_path("resource/pipeline/nodes.json")
    assert not is_protected_path("agent/go-service.exe")
    assert not is_protected_path("maafw/MaaFramework.dll")

    # Prepare existing user files that must survive update
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "mxu-MaaEnd.json").write_text('{"keep": true}', encoding="utf-8")
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli" / "keep.txt").write_text("my-cli", encoding="utf-8")

    # Build a synthetic release zip
    zpath = tmp_path / "release.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("interface.json", '{"version": "v9.9.9"}')
        zf.writestr("resource/pipeline/nodes.json", "{}")
        zf.writestr("config/mxu-MaaEnd.json", '{"overwrite": true}')
        zf.writestr("cli/keep.txt", "overwrite")

    extracted, skipped = extract_release_zip(zpath, tmp_path, log_fn=lambda _: None)
    assert extracted == 2
    assert skipped == 2
    assert json.loads((tmp_path / "interface.json").read_text(encoding="utf-8"))["version"] == "v9.9.9"
    assert (tmp_path / "resource" / "pipeline" / "nodes.json").is_file()
    # Protected files untouched
    assert json.loads((tmp_path / "config" / "mxu-MaaEnd.json").read_text(encoding="utf-8")) == {"keep": True}
    assert (tmp_path / "cli" / "keep.txt").read_text(encoding="utf-8") == "my-cli"


@pytest.mark.skipif(not (MAAEND_ROOT / "interface.json").is_file(), reason="MaaEnd installation not present")
def test_real_interface_and_mxu_full_daily_plan():
    spec = InterfaceSpec.load(MAAEND_ROOT)
    mxu = MxuConfig.load(MAAEND_ROOT)

    assert spec.interface_version == 2
    assert len(spec.tasks) > 30
    assert "LaunchGamePC" in spec.pretasks
    assert len(spec.agents) == 2

    plan = build_execution_plan(spec, mxu, instance_name="全套日常")
    assert plan.controller_name == "Win32-Front"
    assert plan.resource_name == "官服"
    assert len(plan.pretasks) == 1
    assert plan.pretasks[0].name == "LaunchGamePC"
    assert plan.pretasks[0].options["LaunchGamePCRegion"] == "CN"
    assert plan.pretasks[0].options["LaunchGamePCGameSetting"] == "Yes"
    assert len(plan.tasks) >= 10

    # Verify hotkey compilation produced integer Win32 VK codes (no leftover `{...}` placeholders)
    visit = next(t for t in plan.tasks if t.name == "VisitFriends")
    assert visit.entry == "VisitFriendsMain"
    assert visit.pipeline_override["__AutoFightActionComboClick"]["key"] == 69
    assert visit.pipeline_override["__TakePhotoHoldR"]["key"] == 82
    assert visit.pipeline_override["VisitFriendsMenuScanTargetFriendOpen"]["enabled"] is True
    assert visit.pipeline_override["VisitFriendsMenuScanTargetFriendOpenRemark"]["enabled"] is False


@pytest.mark.skipif(not (MAAEND_ROOT / "interface.json").is_file(), reason="MaaEnd installation not present")
def test_cli_task_override_and_opt_override():
    spec = InterfaceSpec.load(MAAEND_ROOT)
    mxu = MxuConfig.load(MAAEND_ROOT)

    # Override task list using Chinese label and English task name, plus --opt override
    plan = build_execution_plan(
        spec,
        mxu,
        instance_name="全套日常",
        only_tasks=["拜访好友", "DailyRewards"],
        opt_overrides=["VisitFriendsRemark=Yes"],
    )
    assert [t.name for t in plan.tasks] == ["VisitFriends", "DailyRewards"]
    assert len(plan.pretasks) == 0
    assert plan.tasks[0].pipeline_override["VisitFriendsMenuScanTargetFriendOpenRemark"]["enabled"] is True


@pytest.mark.skipif(not (MAAEND_ROOT / "interface.json").is_file(), reason="MaaEnd installation not present")
def test_cli_commands_smoke():
    runner = CliRunner()
    res_inst = runner.invoke(main, ["--root", str(MAAEND_ROOT), "instances"])
    assert res_inst.exit_code == 0, res_inst.output
    assert "全套日常" in res_inst.output

    res_plan = runner.invoke(
        main,
        ["--root", str(MAAEND_ROOT), "plan", "-i", "全套日常", "-t", "VisitFriends", "--skip-pretask"],
    )
    assert res_plan.exit_code == 0, res_plan.output
    assert "VisitFriendsMain" in res_plan.output
