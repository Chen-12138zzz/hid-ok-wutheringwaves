"""Dry-Run 可视化标注渲染器：在游戏画面副本上叠加 ROI 框、视觉状态指标与决策日志。"""

from __future__ import annotations

from typing import Optional, Sequence, Tuple

import cv2
import numpy as np

from pc.capture.window_utils import norm_to_pixel_box

from .config import VisionConfig
from .state import CombatState, DetectionDebugInfo

_COLOR_OK = (80, 240, 100)
_COLOR_ACTIVE = (0, 235, 255)
_COLOR_WARN = (60, 140, 255)
_COLOR_DIM = (130, 130, 130)
_COLOR_MOB = (40, 70, 255)
_COLOR_TEXT = (240, 240, 240)


def _draw_labeled_box(
    canvas: np.ndarray,
    box_px: Tuple[int, int, int, int],
    label: str,
    color: Tuple[int, int, int],
    thickness: int = 2,
) -> None:
    x1, y1, x2, y2 = box_px
    cv2.rectangle(canvas, (x1, y1), (x2, y2), color, thickness)
    if not label:
        return
    font_scale = 0.48 if canvas.shape[1] >= 1600 else 0.40
    ty = max(16, y1 - 5)
    cv2.putText(canvas, label, (x1, ty), cv2.FONT_HERSHEY_SIMPLEX, font_scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(canvas, label, (x1, ty), cv2.FONT_HERSHEY_SIMPLEX, font_scale, color, 1, cv2.LINE_AA)


def render_dry_run_overlay(
    frame_bgr: np.ndarray,
    config: VisionConfig,
    state: CombatState,
    debug: DetectionDebugInfo,
    *,
    fps: float = 0.0,
    fg_ok: bool = False,
    running: bool = False,
    dry_run: bool = True,
    decision_text: str = "",
    active_runtime_s: float = 0.0,
    absorbed_echo_count: int = 0,
    extra_lines: Optional[Sequence[str]] = None,
) -> np.ndarray:
    """将 ROI 框、实时识别结果、耗时与状态汇总绘制到 BGR 画面副本上。"""
    canvas = frame_bgr.copy()
    fh, fw = canvas.shape[:2]
    rois = config.rois

    # 1. 右侧 1/2/3 号位快捷键框
    for idx, key_name in enumerate(("char_1_key", "char_2_key", "char_3_key")):
        if key_name not in rois:
            continue
        box = norm_to_pixel_box(rois[key_name], fw, fh)
        is_active_slot = state.in_team and state.current_slot == idx
        present = debug.char_key_present[idx]
        ratio = debug.char_key_ratios[idx]
        color = _COLOR_ACTIVE if is_active_slot else (_COLOR_OK if present else _COLOR_DIM)
        tag = f"#{idx + 1}:ON" if is_active_slot else f"#{idx + 1}:{ratio:.2f}"
        _draw_labeled_box(canvas, box, tag, color, thickness=2 if is_active_slot else 1)

    # 2. 技能栏 E / Q / R
    skill_specs = (
        ("box_resonance", "E", state.e_ready, debug.skill_white_ratios.get("e", 0.0)),
        ("box_echo", "Q", state.q_ready, debug.skill_white_ratios.get("q", 0.0)),
        ("box_liberation", "R", state.r_ready, debug.skill_white_ratios.get("r", 0.0)),
    )
    for roi_key, label, ready, ratio in skill_specs:
        if roi_key not in rois:
            continue
        box = norm_to_pixel_box(rois[roi_key], fw, fh)
        _draw_labeled_box(
            canvas,
            box,
            f"{label}:{'RDY' if ready else 'CD'} ({ratio:.2f})",
            _COLOR_OK if ready else _COLOR_DIM,
            thickness=2 if ready else 1,
        )

    # 3. 协奏圆环与共鸣回路
    if "box_concerto" in rois:
        box = norm_to_pixel_box(rois["box_concerto"], fw, fh)
        elem = debug.concerto_element or "?"
        label = f"CONC {int(round(state.concerto_ratio * 100))}% [{elem}]"
        _draw_labeled_box(
            canvas,
            box,
            label,
            _COLOR_ACTIVE if state.concerto_full else (255, 130, 220),
            thickness=2,
        )

    if "box_forte_full" in rois:
        box = norm_to_pixel_box(rois["box_forte_full"], fw, fh)
        _draw_labeled_box(
            canvas,
            box,
            f"FORTE:{'FULL' if state.forte_full else f'{debug.forte_white_ratio:.2f}'}",
            _COLOR_ACTIVE if state.forte_full else _COLOR_DIM,
            thickness=2 if state.forte_full else 1,
        )

    # 4. 锁敌、Boss 血条与小怪血条
    if "box_target_std" in rois:
        box = norm_to_pixel_box(rois["box_target_std"], fw, fh)
        _draw_labeled_box(
            canvas,
            box,
            f"LOCK:{'Y' if state.has_target else 'N'} ({debug.target_gold_ratio:.2f})",
            _COLOR_ACTIVE if state.has_target else _COLOR_DIM,
            thickness=2 if state.has_target else 1,
        )

    if "box_boss_hp" in rois:
        box = norm_to_pixel_box(rois["box_boss_hp"], fw, fh)
        _draw_labeled_box(
            canvas,
            box,
            f"BOSS_HP:{'Y' if debug.boss_hp_found else 'N'} ({debug.boss_hp_ratio:.3f})",
            _COLOR_MOB if debug.boss_hp_found else _COLOR_DIM,
            thickness=2 if debug.boss_hp_found else 1,
        )

    for mbox in debug.mob_hp_boxes_px[:8]:
        _draw_labeled_box(canvas, mbox, "MOB", _COLOR_MOB, thickness=2)

    # 5. 战后声骸 F / “吸收” 检测框
    if "box_f_search" in rois:
        box = norm_to_pixel_box(rois["box_f_search"], fw, fh)
        _draw_labeled_box(canvas, box, "", _COLOR_DIM, thickness=1)

    if debug.f_box_px is not None:
        _draw_labeled_box(
            canvas,
            debug.f_box_px,
            f"F:{debug.f_score:.2f} w={debug.f_white_ratio:.2f}",
            _COLOR_ACTIVE if state.has_pickup_f else _COLOR_WARN,
            thickness=2,
        )

    if debug.absorb_box_px is not None:
        tag = f"ABSORB:{debug.absorb_score:.2f}" + (" [SCROLL]" if state.absorb_need_scroll else "")
        _draw_labeled_box(
            canvas,
            debug.absorb_box_px,
            tag,
            _COLOR_WARN if state.absorb_need_scroll else _COLOR_OK,
            thickness=2,
        )

    # 5b. 副本 Esc “确认离开 / 重新挑战”弹窗检测框（仅在非队伍 HUD 且命中弹窗特征时高亮）
    if not state.in_team and debug.retry_dialog_white_ratio >= 0.45:
        if "box_retry_dialog" in rois:
            box = norm_to_pixel_box(rois["box_retry_dialog"], fw, fh)
            _draw_labeled_box(
                canvas,
                box,
                f"RETRY_DLG:{'Y' if state.has_retry_dialog else 'N'} w={debug.retry_dialog_white_ratio:.2f}",
                _COLOR_OK if state.has_retry_dialog else _COLOR_WARN,
                thickness=2,
            )
        if "box_retry_button" in rois:
            box = norm_to_pixel_box(rois["box_retry_button"], fw, fh)
            _draw_labeled_box(
                canvas,
                box,
                f"RETRY_BTN sc={debug.retry_text_score:.2f}",
                _COLOR_ACTIVE if state.has_retry_dialog else _COLOR_DIM,
                thickness=2 if state.has_retry_dialog else 1,
            )

    # 5c. 角色阵亡“选择复苏物品”复活弹窗检测框
    if not state.in_team and debug.revive_dialog_white_ratio >= 0.45:
        if "box_revive_dialog" in rois:
            box = norm_to_pixel_box(rois["box_revive_dialog"], fw, fh)
            _draw_labeled_box(
                canvas,
                box,
                f"REVIVE_DLG:{'Y' if state.has_revive_dialog else 'N'} sc={debug.revive_title_score:.2f}",
                _COLOR_OK if state.has_revive_dialog else _COLOR_WARN,
                thickness=2,
            )
        if "box_revive_confirm_button" in rois:
            box = norm_to_pixel_box(rois["box_revive_confirm_button"], fw, fh)
            _draw_labeled_box(
                canvas,
                box,
                f"REVIVE_OK dark={debug.revive_confirm_dark_ratio:.2f}",
                _COLOR_ACTIVE if state.has_revive_dialog else _COLOR_DIM,
                thickness=2 if state.has_revive_dialog else 1,
            )

    # 5d. 战后误触“领取奖励”确认弹窗检测框
    if not state.in_team and state.has_reward_dialog:
        if "box_reward_dialog" in rois:
            box = norm_to_pixel_box(rois["box_reward_dialog"], fw, fh)
            _draw_labeled_box(
                canvas,
                box,
                f"REWARD_DLG:Y sc={debug.reward_title_score:.2f}",
                _COLOR_WARN,
                thickness=2,
            )
        if "box_reward_cancel_button" in rois:
            box = norm_to_pixel_box(rois["box_reward_cancel_button"], fw, fh)
            _draw_labeled_box(
                canvas,
                box,
                f"CANCEL_BTN dark={debug.reward_cancel_dark_ratio:.2f}",
                _COLOR_ACTIVE,
                thickness=2,
            )

    # 6. 左上角半透明状态信息面板
    mode_tag = "DRY-RUN (NO HID)" if dry_run else ("RUNNING" if running else "PAUSED")
    total_sec = max(0, int(active_runtime_s))
    hrs, rem_sec = divmod(total_sec, 3600)
    mins, secs = divmod(rem_sec, 60)
    f8_hms = f"{hrs:02d}:{mins:02d}:{secs:02d}"
    lines = [
        f"MODE: {mode_tag} | FG: {'OK' if fg_ok else 'BLOCKED'} | {fw}x{fh} | FPS: {fps:.1f} | DETECT: {debug.detect_ms:.2f} ms",
        f"STATS: F8_TIME={f8_hms} | ABSORBED_ECHOES={int(absorbed_echo_count)}",
        f"TEAM: in_team={state.in_team} size={state.team_size} slot={state.current_slot} | COMBAT: target={state.has_target} enemy_hp={state.has_enemy_hp} (boss={debug.boss_hp_found}, mobs={len(debug.mob_hp_boxes_px)})",
        f"SKILLS: E={state.e_ready} Q={state.q_ready} R={state.r_ready} | FORTE={state.forte_full} | CONCERTO={state.concerto_ratio * 100:.0f}% ({debug.concerto_covered_sectors}/72 {debug.concerto_element or '-'})",
        f"ECHO_ABSORB: F={state.has_pickup_f} (sc={debug.f_score:.2f}) ABSORB={state.has_absorb_prompt} (sc={debug.absorb_score:.2f}) SCROLL={state.absorb_need_scroll} 3DOTS={debug.dialog_3_dots_score:.2f} | RETRY={state.has_retry_dialog} REVIVE={state.has_revive_dialog} REWARD={state.has_reward_dialog} (sc={debug.reward_title_score:.2f})",
    ]
    if decision_text:
        lines.append(f"ACTION: {decision_text}")
    if extra_lines:
        lines.extend(extra_lines)

    pad = 8
    line_h = 22
    panel_h = pad * 2 + line_h * len(lines)
    panel_w = min(fw - 20, 920)
    overlay = canvas.copy()
    cv2.rectangle(overlay, (10, 10), (10 + panel_w, 10 + panel_h), (16, 16, 16), -1)
    cv2.addWeighted(overlay, 0.72, canvas, 0.28, 0.0, canvas)

    for idx, line in enumerate(lines):
        y = 10 + pad + 16 + idx * line_h
        color = _COLOR_TEXT
        if idx == 0:
            color = _COLOR_ACTIVE if dry_run else (_COLOR_OK if running else _COLOR_WARN)
        cv2.putText(canvas, line, (18, y), cv2.FONT_HERSHEY_SIMPLEX, 0.50, color, 1, cv2.LINE_AA)

    return canvas
