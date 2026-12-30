"""战斗视觉状态快照（CombatState）与调试诊断数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class CombatState:
    """单帧视觉识别输出的不可变状态快照，供战斗决策状态机消费。"""

    timestamp: float
    in_team: bool              # 是否处于常规队伍 HUD
    team_size: int             # 队伍人数 (2 或 3; 非队伍 HUD 为 0)
    current_slot: int          # 当前在场角色索引 (0, 1, 2; 未知为 -1)
    has_target: bool           # 是否已锁定敌人
    has_enemy_hp: bool         # 画面中是否存在敌人/Boss 血条
    e_ready: bool              # 共鸣技能就绪
    q_ready: bool              # 声骸技能就绪
    r_ready: bool              # 共鸣解放就绪
    concerto_ratio: float      # 协奏能量填充比 (0.0～1.0)
    forte_full: bool           # 共鸣回路是否高亮可用
    has_pickup_f: bool = False         # 是否检测到高亮可用的 F 交互提示
    has_absorb_prompt: bool = False    # F 提示右侧是否匹配到“吸收”声骸文案
    absorb_need_scroll: bool = False   # “吸收”项位于当前选中行下方，需先向下滚轮
    has_retry_dialog: bool = False     # 是否检测到副本 Esc “确认离开 / 重新挑战”弹窗
    has_boss_hp: bool = False          # 顶部是否存在 Boss 血条
    has_revive_dialog: bool = False    # 是否检测到角色阵亡“选择复苏物品”复活弹窗
    has_reward_dialog: bool = False    # 是否检测到战后误触“领取奖励”确认弹窗

    @property
    def in_combat(self) -> bool:
        """是否存在任意战斗信号（已锁敌或画面存在敌人/Boss 血条）。"""
        return self.has_target or self.has_enemy_hp

    @property
    def concerto_full(self) -> bool:
        """协奏能量环是否已满（覆盖率达到 1.0）。"""
        return self.concerto_ratio >= 0.999


@dataclass(frozen=True)
class DetectionDebugInfo:
    """面向 Dry-Run 可视化与阈值微调的单帧中间指标。"""

    detect_ms: float
    char_key_ratios: Tuple[float, float, float]
    char_key_present: Tuple[bool, bool, bool]
    target_gold_ratio: float
    target_box_px: Optional[Tuple[int, int, int, int]]
    boss_hp_found: bool
    boss_hp_ratio: float
    mob_hp_boxes_px: List[Tuple[int, int, int, int]] = field(default_factory=list)
    skill_white_ratios: Dict[str, float] = field(default_factory=dict)
    concerto_element: Optional[str] = None
    concerto_covered_sectors: int = 0
    forte_white_ratio: float = 0.0
    f_score: float = 0.0
    f_white_ratio: float = 0.0
    f_box_px: Optional[Tuple[int, int, int, int]] = None
    dialog_3_dots_score: float = 0.0
    absorb_score: float = 0.0
    absorb_box_px: Optional[Tuple[int, int, int, int]] = None
    retry_dialog_white_ratio: float = 0.0
    retry_left_dark_ratio: float = 0.0
    retry_right_dark_ratio: float = 0.0
    retry_text_score: float = 0.0
    revive_dialog_white_ratio: float = 0.0
    revive_confirm_dark_ratio: float = 0.0
    revive_title_score: float = 0.0
    reward_dialog_white_ratio: float = 0.0
    reward_cancel_dark_ratio: float = 0.0
    reward_title_score: float = 0.0
