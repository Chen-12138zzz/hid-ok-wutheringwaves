"""第 3 阶段单元测试：七大视觉识别器双分辨率精度、抗误触逻辑与 <5ms 纯 CPU 耗时验证。"""

from __future__ import annotations

import math
from pathlib import Path
import time
import unittest

import cv2
import numpy as np

from pc.capture.window_utils import norm_to_pixel_box
from pc.vision import CombatDetector, DEFAULT_TEMPLATES_DIR, render_dry_run_overlay


def _paint_box(
    frame: np.ndarray,
    norm_box: tuple[float, float, float, float],
    bgr: tuple[int, int, int],
    inset_ratio: float = 0.25,
) -> tuple[int, int, int, int]:
    """在指定归一化 ROI 内部填充颜色块（模拟图标高亮像素）。"""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = norm_to_pixel_box(norm_box, w, h)
    dx = max(1, int((x2 - x1) * inset_ratio))
    dy = max(1, int((y2 - y1) * inset_ratio))
    frame[y1 + dy : max(y1 + dy + 1, y2 - dy), x1 + dx : max(x1 + dx + 1, x2 - dx)] = bgr
    return (x1, y1, x2, y2)


def _draw_concerto_arc(
    frame: np.ndarray,
    norm_box: tuple[float, float, float, float],
    bgr: tuple[int, int, int],
    coverage: float,
    skip_single_tick: bool = False,
) -> None:
    """在 box_concerto 圆环径向带内按给定覆盖率绘制指定属性色弧段。"""
    fh, fw = frame.shape[:2]
    x1, y1, x2, y2 = norm_to_pixel_box(norm_box, fw, fh)
    roi = frame[y1:y2, x1:x2]
    h, w = roi.shape[:2]
    cy = (h - 1) * 0.5
    cx = (w - 1) * 0.5
    r_in = 0.355 * h
    r_out = 0.418 * h

    ys, xs = np.indices((h, w), dtype=np.float32)
    rad = np.hypot(xs - cx, ys - cy)
    ang = (np.arctan2(ys - cy, xs - cx) + math.pi) / (2.0 * math.pi)  # [0, 1)
    ring = (rad >= r_in) & (rad <= r_out) & (ang <= coverage)

    if skip_single_tick:
        # 模拟单个 5° 刻度线缺口（第 18 扇区）
        sec = np.floor(ang * 72).astype(np.int32)
        ring = ring & (sec != 18)

    roi[ring] = bgr


def _paste_binary_template(
    frame: np.ndarray,
    tmpl_path: Path,
    top_left_xy: tuple[int, int],
    scale: float,
    fg_bgr: tuple[int, int, int] = (250, 250, 250),
    bg_bgr: tuple[int, int, int] = (25, 25, 25),
) -> tuple[int, int, int, int]:
    """将 1080p 二值模板按目标分辨率缩放后贴入合成帧。"""
    img = cv2.imread(str(tmpl_path), cv2.IMREAD_GRAYSCALE)
    assert img is not None
    if abs(scale - 1.0) > 0.01:
        nw = max(4, int(round(img.shape[1] * scale)))
        nh = max(4, int(round(img.shape[0] * scale)))
        img = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    _, binary = cv2.threshold(img, 100, 255, cv2.THRESH_BINARY)
    th, tw = binary.shape[:2]
    x, y = top_left_xy
    patch = frame[y : y + th, x : x + tw]
    patch[:, :] = bg_bgr
    patch[binary > 0] = fg_bgr
    return (x, y, x + tw, y + th)


class TestPhase3Vision(unittest.TestCase):
    def setUp(self) -> None:
        self.detector = CombatDetector()
        self.rois = self.detector.config.rois

    def test_team_hud_3p_2p_and_ult_hidden(self) -> None:
        # 3 人队：数字 1 和 3 存在 -> 当前在场为 2 号位 (slot=1)
        frame = np.full((1080, 1920, 3), 20, dtype=np.uint8)
        _paint_box(frame, self.rois["char_1_key"], (245, 245, 245))
        _paint_box(frame, self.rois["char_3_key"], (245, 245, 245))
        st = self.detector.detect(frame)
        self.assertTrue(st.in_team)
        self.assertEqual(st.team_size, 3)
        self.assertEqual(st.current_slot, 1)

        # 2 人队：仅数字 1 存在 -> 当前在场为 2 号位 (slot=1)
        frame2 = np.full((720, 1280, 3), 20, dtype=np.uint8)
        _paint_box(frame2, self.rois["char_1_key"], (245, 245, 245))
        st2 = self.detector.detect(frame2)
        self.assertTrue(st2.in_team)
        self.assertEqual(st2.team_size, 2)
        self.assertEqual(st2.current_slot, 1)

        # 大招动画 / 全白转场 -> in_team=False
        blank = np.full((1080, 1920, 3), 20, dtype=np.uint8)
        white_flash = np.full((1080, 1920, 3), 255, dtype=np.uint8)
        self.assertFalse(self.detector.detect(blank).in_team)
        self.assertFalse(self.detector.detect(white_flash).in_team)

    def test_target_lock_and_enemy_hp_bars(self) -> None:
        frame = np.full((1080, 1920, 3), 25, dtype=np.uint8)
        # 1. 标准位金色锁敌（BGR: B=40, G=200, R=240 -> HSV 金黄色）
        _paint_box(frame, self.rois["box_target_std"], (40, 200, 240), inset_ratio=0.15)
        # 2. 小怪红血条（RGB 200, 70, 65 -> BGR 65, 70, 200，宽 96 高 8）
        frame[400:408, 600:696] = (65, 70, 200)
        st, dbg = self.detector.detect_with_debug(frame)
        self.assertTrue(st.has_target)
        self.assertTrue(st.has_enemy_hp)
        self.assertFalse(dbg.boss_hp_found)
        self.assertEqual(len(dbg.mob_hp_boxes_px), 1)

        # 3. Boss 顶部血条 + 宽搜区锁敌（720p）
        frame720 = np.full((720, 1280, 3), 25, dtype=np.uint8)
        bx1, by1, bx2, by2 = norm_to_pixel_box(self.rois["box_boss_hp"], 1280, 720)
        # RGB (250, 90, 30) -> BGR (30, 90, 250)
        frame720[by1 + 18 : by1 + 26, bx1 + 20 : bx2 - 20] = (30, 90, 250)
        # 宽搜区左侧偏移锁敌图标
        sx1, sy1, _, _ = norm_to_pixel_box(self.rois["box_target_scan"], 1280, 720)
        frame720[sy1 + 6 : sy1 + 24, sx1 + 10 : sx1 + 28] = (40, 200, 240)
        st720, dbg720 = self.detector.detect_with_debug(frame720)
        self.assertTrue(st720.has_target)
        self.assertTrue(st720.has_enemy_hp)
        self.assertTrue(st720.has_boss_hp)
        self.assertTrue(dbg720.boss_hp_found)

        # 4. 负样本抗误报：宽搜区大面积零散金色光粒 + 场景极短红色噪点 -> 均应过滤
        noise_frame = np.full((1080, 1920, 3), 25, dtype=np.uint8)
        sx1, sy1, sx2, sy2 = norm_to_pixel_box(self.rois["box_target_scan"], 1920, 1080)
        # 在宽搜区均匀稀疏点缀金色像素（总数 > 50 但任意标准锁敌窗内均稀疏）
        for x in range(sx1 + 2, sx2 - 2, 16):
            for y in range(sy1 + 2, sy2 - 2, 16):
                noise_frame[y : y + 2, x : x + 2] = (40, 200, 240)
        # 在战场区绘制 18x5 的极短红点（满足 3:1 宽高比但远窄于真实小怪血条）
        noise_frame[420:425, 700:718] = (65, 70, 200)
        st_noise = self.detector.detect(noise_frame)
        self.assertFalse(st_noise.has_target)
        self.assertFalse(st_noise.has_enemy_hp)
        self.assertFalse(st_noise.in_combat)

    def test_skills_ready_vs_cooldown_and_forte_full(self) -> None:
        frame = np.full((1080, 1920, 3), 20, dtype=np.uint8)
        # E 就绪（高亮纯白）、Q 压暗 CD（灰度 137）、R 就绪、回路满
        _paint_box(frame, self.rois["box_resonance"], (252, 250, 248), inset_ratio=0.25)
        _paint_box(frame, self.rois["box_echo"], (137, 137, 137), inset_ratio=0.15)
        _paint_box(frame, self.rois["box_liberation"], (252, 250, 248), inset_ratio=0.25)
        _paint_box(frame, self.rois["box_forte_full"], (252, 250, 248), inset_ratio=0.20)

        st = self.detector.detect(frame)
        self.assertTrue(st.e_ready)
        self.assertFalse(st.q_ready)
        self.assertTrue(st.r_ready)
        self.assertTrue(st.forte_full)

    def test_concerto_72_sector_1080p_and_720p_with_gap_bridging(self) -> None:
        # 导电紫 BGR: (230, 118, 170) & 热熔红 BGR: (90, 115, 215)
        for res_w, res_h, bgr, expected_elem in (
            (1920, 1080, (230, 118, 170), "electro"),
            (1280, 720, (90, 115, 215), "fusion"),
        ):
            self.detector.reset_caches()
            # 50% 覆盖
            f_half = np.full((res_h, res_w, 3), 20, dtype=np.uint8)
            _paint_box(f_half, self.rois["char_2_key"], (245, 245, 245))
            _paint_box(f_half, self.rois["char_3_key"], (245, 245, 245))
            _draw_concerto_arc(f_half, self.rois["box_concerto"], bgr, coverage=0.50)
            st_half, dbg_half = self.detector.detect_with_debug(f_half)
            self.assertEqual(dbg_half.concerto_element, expected_elem)
            self.assertGreater(st_half.concerto_ratio, 0.42)
            self.assertLess(st_half.concerto_ratio, 0.58)
            self.assertFalse(st_half.concerto_full)

            # 100% 满协奏且含单格刻度缺口 -> 桥接后准确判定 1.0
            f_full = np.full((res_h, res_w, 3), 20, dtype=np.uint8)
            _paint_box(f_full, self.rois["char_2_key"], (245, 245, 245))
            _paint_box(f_full, self.rois["char_3_key"], (245, 245, 245))
            _draw_concerto_arc(
                f_full, self.rois["box_concerto"], bgr, coverage=1.0, skip_single_tick=True
            )
            st_full, dbg_full = self.detector.detect_with_debug(f_full)
            self.assertEqual(dbg_full.concerto_covered_sectors, 72)
            self.assertAlmostEqual(st_full.concerto_ratio, 1.0, places=4)
            self.assertTrue(st_full.concerto_full)

    def test_echo_absorb_normal_scroll_and_npc_anti_misclick(self) -> None:
        f_tmpl = DEFAULT_TEMPLATES_DIR / "f_key.png"
        abs_tmpl = DEFAULT_TEMPLATES_DIR / "absorb_zh_cn.png"
        dots_tmpl = DEFAULT_TEMPLATES_DIR / "dialog_3_dots.png"

        for res_w, res_h in ((1920, 1080), (1280, 720)):
            scale = res_h / 1080.0
            fx, fy, _, _ = norm_to_pixel_box(self.rois["box_pickup_f"], res_w, res_h)

            # 1. 标准单行 F + 吸收 -> 命中且无需滚轮
            f1 = np.full((res_h, res_w, 3), 25, dtype=np.uint8)
            f_box = _paste_binary_template(f1, f_tmpl, (fx, fy), scale)
            fw = f_box[2] - f_box[0]
            fh = f_box[3] - f_box[1]
            _paste_binary_template(f1, abs_tmpl, (int(fx + 5.6 * fw), fy), scale)
            st1 = self.detector.detect(f1)
            self.assertTrue(st1.has_pickup_f)
            self.assertTrue(st1.has_absorb_prompt)
            self.assertFalse(st1.absorb_need_scroll)

            # 2. 多行列表：“吸收”位于 F 框下方真实第二选项行（+3.4 * f_h，且亮度略低于首行选中态）-> absorb_need_scroll=True
            f2 = np.full((res_h, res_w, 3), 25, dtype=np.uint8)
            _paste_binary_template(f2, f_tmpl, (fx, fy), scale)
            # 模拟首行高亮卡片白边框（如“领取奖励”）以及首行带 NPC 三点图标时的非同行隔离
            f2[max(0, fy - int(round(0.5 * fh))) : max(1, fy - int(round(0.4 * fh))), int(fx + 5.2 * fw) : int(fx + 10.5 * fw)] = (245, 245, 245)
            _paste_binary_template(f2, dots_tmpl, (int(fx + 3.0 * fw), fy + 2), scale)
            _paste_binary_template(
                f2,
                abs_tmpl,
                (int(fx + 5.8 * fw), int(round(fy + 3.4 * fh))),
                scale,
                fg_bgr=(205, 205, 205),
            )
            st2 = self.detector.detect(f2)
            self.assertTrue(st2.has_pickup_f)
            self.assertTrue(st2.has_absorb_prompt)
            self.assertTrue(st2.absorb_need_scroll)

            # 3. 同行 NPC 对话三点防误触 -> has_absorb_prompt=False
            f3 = np.full((res_h, res_w, 3), 25, dtype=np.uint8)
            _paste_binary_template(f3, f_tmpl, (fx, fy), scale)
            _paste_binary_template(f3, dots_tmpl, (int(fx + 3.0 * fw), fy + 2), scale)
            _paste_binary_template(f3, abs_tmpl, (int(fx + 5.6 * fw), fy), scale)
            st3 = self.detector.detect(f3)
            self.assertTrue(st3.has_pickup_f)
            self.assertFalse(st3.has_absorb_prompt)

            # 4. 淡入半透明 F（亮度 180 < 220）-> 过滤不触发
            f4 = np.full((res_h, res_w, 3), 25, dtype=np.uint8)
            _paste_binary_template(f4, f_tmpl, (fx, fy), scale, fg_bgr=(180, 180, 180))
            st4 = self.detector.detect(f4)
            self.assertFalse(st4.has_pickup_f)
            self.assertFalse(st4.has_absorb_prompt)

    def test_retry_dialog_detection_1080p_and_720p(self) -> None:
        retry_tmpl = DEFAULT_TEMPLATES_DIR / "retry_challenge_zh_cn.png"
        self.assertTrue(retry_tmpl.exists())

        for res_w, res_h in ((1920, 1080), (1280, 720)):
            scale = res_h / 1080.0
            frame = np.full((res_h, res_w, 3), 30, dtype=np.uint8)
            # 绘制中央白色弹窗卡片与左右两个深色按钮
            _paint_box(frame, self.rois["box_retry_dialog"], (248, 248, 248), inset_ratio=0.0)
            _paint_box(frame, self.rois["box_retry_button"], (28, 28, 28), inset_ratio=0.0)
            _paint_box(frame, self.rois["box_confirm_button"], (28, 28, 28), inset_ratio=0.0)

            # 左按钮居中贴上“重新挑战”模板，右按钮绘制白色文字块模拟“确认”
            lx1, ly1, lx2, ly2 = norm_to_pixel_box(self.rois["box_retry_button"], res_w, res_h)
            tw = int(round(120 * scale))
            th = int(round(34 * scale))
            tx = lx1 + max(0, (lx2 - lx1 - tw) // 2)
            ty = ly1 + max(0, (ly2 - ly1 - th) // 2)
            _paste_binary_template(frame, retry_tmpl, (tx, ty), scale, fg_bgr=(245, 245, 245))

            rx1, ry1, rx2, ry2 = norm_to_pixel_box(self.rois["box_confirm_button"], res_w, res_h)
            rcx, rcy = (rx1 + rx2) // 2, (ry1 + ry2) // 2
            frame[rcy - 6 : rcy + 6, rcx - 24 : rcx + 24] = (245, 245, 245)

            st, dbg = self.detector.detect_with_debug(frame)
            self.assertFalse(st.in_team)
            self.assertTrue(st.has_retry_dialog, f"{res_w}x{res_h} 未识别重新挑战弹窗: {dbg}")
            self.assertGreaterEqual(dbg.retry_text_score, 0.70)

            # 负样本：左按钮替换为简单白条（模拟“取消”）-> 必须拒判
            neg = frame.copy()
            _paint_box(neg, self.rois["box_retry_button"], (28, 28, 28), inset_ratio=0.0)
            lcx, lcy = (lx1 + lx2) // 2, (ly1 + ly2) // 2
            neg[lcy - 6 : lcy + 6, lcx - 20 : lcx + 20] = (245, 245, 245)
            st_neg = self.detector.detect(neg)
            self.assertFalse(st_neg.has_retry_dialog)
            self.assertFalse(st_neg.has_revive_dialog)

    def test_revive_dialog_detection_1080p_and_720p(self) -> None:
        revive_tmpl = DEFAULT_TEMPLATES_DIR / "revive_title_zh_cn.png"
        self.assertTrue(revive_tmpl.exists())

        for res_w, res_h in ((1920, 1080), (1280, 720)):
            scale = res_h / 1080.0
            frame = np.full((res_h, res_w, 3), 30, dtype=np.uint8)
            # 绘制“选择复苏物品”大号白色弹窗卡片与右下角单“确认”深色按钮
            _paint_box(frame, self.rois["box_revive_dialog"], (248, 248, 248), inset_ratio=0.0)
            _paint_box(
                frame, self.rois["box_revive_confirm_button"], (28, 28, 28), inset_ratio=0.0
            )
            # 在按钮居中绘制白色文字模拟“确认”
            cx1, cy1, cx2, cy2 = norm_to_pixel_box(
                self.rois["box_revive_confirm_button"], res_w, res_h
            )
            ccx, ccy = (cx1 + cx2) // 2, (cy1 + cy2) // 2
            frame[ccy - 6 : ccy + 6, ccx - 24 : ccx + 24] = (245, 245, 245)

            # 在左上角标题搜索区贴入“选择复苏物品”深色文字模板
            tx1, ty1, _, _ = norm_to_pixel_box(self.rois["box_revive_title"], res_w, res_h)
            _paste_binary_template(
                frame,
                revive_tmpl,
                (tx1 + int(round(12 * scale)), ty1 + int(round(10 * scale))),
                scale,
                fg_bgr=(25, 25, 25),
                bg_bgr=(248, 248, 248),
            )

            st, dbg = self.detector.detect_with_debug(frame)
            self.assertFalse(st.in_team)
            self.assertTrue(st.has_revive_dialog, f"{res_w}x{res_h} 未识别复苏弹窗: {dbg}")
            self.assertFalse(st.has_retry_dialog)
            self.assertGreaterEqual(dbg.revive_title_score, 0.70)

            # 负样本 1：替换标题为普通黑条（模拟其他带“确认”按钮的弹窗）-> 必须拒判
            neg_title = frame.copy()
            _paint_box(neg_title, self.rois["box_revive_title"], (248, 248, 248), inset_ratio=0.0)
            neg_title[
                ty1 + int(round(14 * scale)) : ty1 + int(round(28 * scale)),
                tx1 + int(round(12 * scale)) : tx1 + int(round(90 * scale)),
            ] = (25, 25, 25)
            self.assertFalse(self.detector.detect(neg_title).has_revive_dialog)

            # 负样本 2：左下对称区也存在深色按钮（双按钮弹窗）-> 必须拒判
            neg_two_btn = frame.copy()
            _paint_box(neg_two_btn, (0.2100, 0.7014, 0.4000, 0.7483), (28, 28, 28), inset_ratio=0.0)
            self.assertFalse(self.detector.detect(neg_two_btn).has_revive_dialog)

    def test_reward_dialog_detection_1080p_and_720p(self) -> None:
        reward_tmpl = DEFAULT_TEMPLATES_DIR / "reward_title_zh_cn.png"
        self.assertTrue(reward_tmpl.exists())

        for res_w, res_h in ((1920, 1080), (1280, 720)):
            scale = res_h / 1080.0
            frame = np.full((res_h, res_w, 3), 30, dtype=np.uint8)
            # 绘制“领取奖励”白色弹窗卡片与左“取消”、右“确认”两个深色按钮
            _paint_box(frame, self.rois["box_reward_dialog"], (248, 248, 248), inset_ratio=0.0)
            _paint_box(frame, self.rois["box_reward_cancel_button"], (28, 28, 28), inset_ratio=0.0)
            _paint_box(frame, self.rois["box_confirm_button"], (28, 28, 28), inset_ratio=0.0)

            # 左右按钮居中绘制白色文字块模拟“取消”与“确认”
            for btn_key in ("box_reward_cancel_button", "box_confirm_button"):
                bx1, by1, bx2, by2 = norm_to_pixel_box(self.rois[btn_key], res_w, res_h)
                bcx, bcy = (bx1 + bx2) // 2, (by1 + by2) // 2
                frame[bcy - 6 : bcy + 6, bcx - 24 : bcx + 24] = (245, 245, 245)

            # 叠加双倍奖励金条，验证有无活动金条均能稳定识别
            _paint_box(frame, (0.2400, 0.5300, 0.7530, 0.5700), (105, 165, 190), inset_ratio=0.0)

            # 左上角标题区贴入“领取奖励”深色文字模板
            tx1, ty1, _, _ = norm_to_pixel_box(self.rois["box_reward_title"], res_w, res_h)
            _paste_binary_template(
                frame,
                reward_tmpl,
                (tx1 + int(round(12 * scale)), ty1 + int(round(10 * scale))),
                scale,
                fg_bgr=(25, 25, 25),
                bg_bgr=(248, 248, 248),
            )

            st, dbg = self.detector.detect_with_debug(frame)
            self.assertFalse(st.in_team)
            self.assertTrue(st.has_reward_dialog, f"{res_w}x{res_h} 未识别领取奖励弹窗: {dbg}")
            self.assertFalse(st.has_retry_dialog)
            self.assertFalse(st.has_revive_dialog)
            self.assertGreaterEqual(dbg.reward_title_score, 0.70)

            # 负样本 1：替换标题为普通黑条（模拟其他双按钮弹窗如“确认离开”）-> 必须拒判
            neg_title = frame.copy()
            _paint_box(neg_title, self.rois["box_reward_title"], (248, 248, 248), inset_ratio=0.0)
            neg_title[
                ty1 + int(round(14 * scale)) : ty1 + int(round(28 * scale)),
                tx1 + int(round(12 * scale)) : tx1 + int(round(90 * scale)),
            ] = (25, 25, 25)
            self.assertFalse(self.detector.detect(neg_title).has_reward_dialog)

            # 负样本 2：仅存在右侧单个按钮 -> 必须拒判
            neg_single = frame.copy()
            _paint_box(neg_single, self.rois["box_reward_cancel_button"], (248, 248, 248), inset_ratio=0.0)
            self.assertFalse(self.detector.detect(neg_single).has_reward_dialog)

    def test_overlay_and_cpu_latency_under_5ms(self) -> None:
        for res_w, res_h in ((1920, 1080), (1280, 720)):
            frame = np.full((res_h, res_w, 3), 30, dtype=np.uint8)
            _paint_box(frame, self.rois["char_1_key"], (245, 245, 245))
            _paint_box(frame, self.rois["char_2_key"], (245, 245, 245))
            _paint_box(frame, self.rois["box_resonance"], (252, 250, 248))
            _paint_box(frame, self.rois["box_target_std"], (40, 200, 240))
            _draw_concerto_arc(frame, self.rois["box_concerto"], (230, 118, 170), coverage=0.85)
            frame[400:408, 500:590] = (65, 70, 200)

            # 预热查找表与模板缩放缓存
            st, dbg = self.detector.detect_with_debug(frame)
            overlay = render_dry_run_overlay(frame, self.detector.config, st, dbg, fps=30.0, fg_ok=True)
            self.assertEqual(overlay.shape, frame.shape)

            # 连续 50 帧纯 CPU 基准测试：要求单帧平均耗时 < 5.0 ms
            t0 = time.perf_counter()
            n_runs = 50
            for _ in range(n_runs):
                self.detector.detect(frame)
            avg_ms = ((time.perf_counter() - t0) * 1000.0) / n_runs
            self.assertLess(
                avg_ms,
                5.0,
                f"{res_w}x{res_h} 单帧识别平均耗时 {avg_ms:.2f} ms 超过 5.0 ms 上限",
            )


if __name__ == "__main__":
    unittest.main()
