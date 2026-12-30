"""PC 端纯 OpenCV 战斗视觉状态识别包。"""

from .concerto import ConcertoResult, ConcertoRingAnalyzer
from .config import DEFAULT_ROI_YAML, DEFAULT_TEMPLATES_DIR, ElementColorSpec, VisionConfig
from .detector import CombatDetector
from .echo_absorb import EchoAbsorbDetector, EchoAbsorbResult
from .overlay import render_dry_run_overlay
from .retry_dialog import (
    DEFAULT_CONFIRM_BUTTON_ROI,
    DEFAULT_RETRY_BUTTON_ROI,
    DEFAULT_RETRY_DIALOG_ROI,
    RetryDialogDetector,
    RetryDialogResult,
)
from .revive_dialog import (
    DEFAULT_REVIVE_CONFIRM_BUTTON_ROI,
    DEFAULT_REVIVE_DIALOG_ROI,
    DEFAULT_REVIVE_TITLE_ROI,
    ReviveDialogDetector,
    ReviveDialogResult,
)
from .reward_dialog import (
    DEFAULT_REWARD_CANCEL_BUTTON_ROI,
    DEFAULT_REWARD_CONFIRM_BUTTON_ROI,
    DEFAULT_REWARD_DIALOG_ROI,
    DEFAULT_REWARD_TITLE_ROI,
    RewardDialogDetector,
    RewardDialogResult,
)
from .state import CombatState, DetectionDebugInfo

__all__ = [
    "CombatDetector",
    "CombatState",
    "ConcertoResult",
    "ConcertoRingAnalyzer",
    "DEFAULT_CONFIRM_BUTTON_ROI",
    "DEFAULT_RETRY_BUTTON_ROI",
    "DEFAULT_RETRY_DIALOG_ROI",
    "DEFAULT_REVIVE_CONFIRM_BUTTON_ROI",
    "DEFAULT_REVIVE_DIALOG_ROI",
    "DEFAULT_REVIVE_TITLE_ROI",
    "DEFAULT_REWARD_CANCEL_BUTTON_ROI",
    "DEFAULT_REWARD_CONFIRM_BUTTON_ROI",
    "DEFAULT_REWARD_DIALOG_ROI",
    "DEFAULT_REWARD_TITLE_ROI",
    "DEFAULT_ROI_YAML",
    "DEFAULT_TEMPLATES_DIR",
    "DetectionDebugInfo",
    "EchoAbsorbDetector",
    "EchoAbsorbResult",
    "ElementColorSpec",
    "RetryDialogDetector",
    "RetryDialogResult",
    "ReviveDialogDetector",
    "ReviveDialogResult",
    "RewardDialogDetector",
    "RewardDialogResult",
    "VisionConfig",
    "render_dry_run_overlay",
]
