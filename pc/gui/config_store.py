"""GUI 配置读写模块：安全加载与保存 hardware.yaml 与 team_rotation.yaml 常用参数。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Tuple

import yaml

from pc.combat.config import DEFAULT_ROTATION_YAML, FarmMode, RotationConfig
from pc.hid.controller import HumanizedConfig

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HARDWARE_YAML = _REPO_ROOT / "pc" / "config" / "hardware.yaml"


@dataclass
class GuiSettings:
    """图形界面展示与编辑的核心运行参数集合。"""

    # 运行与采集选项
    dry_run: bool = True
    show_preview: bool = False
    debug_log: bool = False
    backend: str = "auto"
    monitor: int | None = None
    fps: int = 30

    # 硬件串口配置（映射 hardware.yaml）
    port: str = "auto"
    baudrate: int = 921600

    # 战斗与声骸吸收策略（映射 team_rotation.yaml）
    rotation_order: Tuple[int, ...] = (0, 1, 2)
    enable_echo: bool = True
    max_on_field_s: float = 6.5
    absorb_enabled: bool = True
    absorb_search_walk: bool = True
    absorb_spiral_loops: int = 3
    absorb_max_search_s: float = 22.0
    zoom_out_on_combat_start: bool = False
    farm_mode: str = FarmMode.RESPAWN_IN_PLACE.value
    walk_forward_after_reload: bool = True
    boss_intro_wait_s: float = 13.0


def parse_rotation_text(text: str) -> Tuple[int, ...]:
    """将用户输入的 '1,2,3' 或 '1 3 2' 转为 0-based 槽位元组 (0, 1, 2)。"""
    cleaned = text.replace("，", ",").replace("->", ",").replace(" ", ",")
    result: list[int] = []
    for token in cleaned.split(","):
        tok = token.strip()
        if not tok:
            continue
        val = int(tok)
        if val not in (1, 2, 3):
            raise ValueError(f"角色槽位必须为 1、2 或 3，收到: {tok}")
        idx = val - 1
        if idx not in result:
            result.append(idx)
    if not result:
        raise ValueError("轮切顺序不能为空，例如填写 1,2,3")
    return tuple(result)


def format_rotation_text(order: Tuple[int, ...]) -> str:
    """将 0-based 槽位元组格式化为 '1,2,3'。"""
    valid = [str(i + 1) for i in order if i in (0, 1, 2)]
    return ",".join(valid) if valid else "1,2,3"


def load_gui_settings(
    hardware_yaml: Path = DEFAULT_HARDWARE_YAML,
    rotation_yaml: Path = DEFAULT_ROTATION_YAML,
) -> GuiSettings:
    """从现有 YAML 配置文件加载 GUI 初始参数。"""
    hw = HumanizedConfig.from_yaml(hardware_yaml) if hardware_yaml.exists() else HumanizedConfig()
    rot = RotationConfig.from_yaml(rotation_yaml) if rotation_yaml.exists() else RotationConfig()
    return GuiSettings(
        port=hw.serial.port,
        baudrate=hw.serial.baudrate,
        rotation_order=rot.rotation_order,
        enable_echo=rot.enable_echo,
        max_on_field_s=rot.max_on_field_s,
        absorb_enabled=rot.post_combat_absorb.enabled,
        absorb_search_walk=rot.post_combat_absorb.enable_search_walk,
        absorb_spiral_loops=rot.post_combat_absorb.spiral_max_loops,
        absorb_max_search_s=rot.post_combat_absorb.max_search_s,
        zoom_out_on_combat_start=rot.camera.zoom_out_on_combat_start,
        farm_mode=rot.farming.mode.value,
        walk_forward_after_reload=rot.farming.walk_forward_after_reload,
        boss_intro_wait_s=rot.farming.boss_intro_wait_s,
    )


def _read_yaml_dict(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _write_yaml_dict(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(
        data,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    path.write_text(rendered, encoding="utf-8")


def save_gui_settings(
    settings: GuiSettings,
    hardware_yaml: Path = DEFAULT_HARDWARE_YAML,
    rotation_yaml: Path = DEFAULT_ROTATION_YAML,
) -> None:
    """将 GUI 修改的常用参数回写到 hardware.yaml 与 team_rotation.yaml，保留其余高级项。"""
    hw_raw = _read_yaml_dict(hardware_yaml)
    serial_sec = dict(hw_raw.get("serial") or {})
    serial_sec["port"] = settings.port.strip() or "auto"
    serial_sec["baudrate"] = int(settings.baudrate)
    hw_raw["serial"] = serial_sec
    _write_yaml_dict(hardware_yaml, hw_raw)

    rot_raw = _read_yaml_dict(rotation_yaml)
    combat_sec = dict(rot_raw.get("combat") or {})
    combat_sec["rotation_order"] = [int(i) for i in settings.rotation_order]
    combat_sec["enable_echo"] = bool(settings.enable_echo)
    combat_sec["max_on_field_s"] = round(max(1.0, float(settings.max_on_field_s)), 2)
    rot_raw["combat"] = combat_sec

    cam_sec = dict(rot_raw.get("camera") or {})
    cam_sec["zoom_out_on_combat_start"] = bool(settings.zoom_out_on_combat_start)
    rot_raw["camera"] = cam_sec

    absorb_sec = dict(rot_raw.get("post_combat_absorb") or {})
    absorb_sec["enabled"] = bool(settings.absorb_enabled)
    absorb_sec["enable_search_walk"] = bool(settings.absorb_search_walk)
    absorb_sec["spiral_max_loops"] = max(1, int(settings.absorb_spiral_loops))
    absorb_sec["max_search_s"] = round(max(2.0, float(settings.absorb_max_search_s)), 1)
    rot_raw["post_combat_absorb"] = absorb_sec

    farm_sec = dict(rot_raw.get("farming") or {})
    farm_sec["mode"] = FarmMode.parse(settings.farm_mode).value
    farm_sec["walk_forward_after_reload"] = bool(settings.walk_forward_after_reload)
    farm_sec["boss_intro_wait_s"] = round(max(1.0, float(settings.boss_intro_wait_s)), 1)
    rot_raw["farming"] = farm_sec

    _write_yaml_dict(rotation_yaml, rot_raw)
