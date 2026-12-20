"""Application-wide constants used by the Flet UI."""

import re
from re import Pattern

LanguageOption = tuple[str, str]
SizePreset = tuple[int, int]

SUPPORTED_LANGUAGES: tuple[LanguageOption, ...] = (
    ("ru", "Русский"),
    ("uk", "Українська"),
    ("en", "English"),
    ("sq", "Shqip"),
)

URL_PATTERN: Pattern[str] = re.compile(r"(?i)(https?://|www\.|dropbox\.com)")

ERROR_HIGHLIGHT_DURATION_SECONDS: int = 5
ERROR_SNACKBAR_DURATION_MS: int = 7000
SUCCESS_SNACKBAR_DURATION_MS: int = 10000

# (width, height). The price sheet and part numbers list wallpapers as
# height x width ("50x75" is 50 high and 75 wide), so the pairs are flipped here.
WALLPAPER_SIZE_PRESETS: tuple[SizePreset, ...] = (
    (10, 8),
    (75, 50),
    (96, 60),
    (100, 70),
    (120, 80),
    (120, 100),
    (144, 100),
    (165, 110),
    (165, 120),
)

DECAL_SIZE_PRESETS: tuple[SizePreset, ...] = (
    (10, 14),
    (22, 24),
    (35, 35),
    (55, 22),
    (75, 35),
    (95, 50),
)

MAIN_IMAGE_WARNING: str = (
    "Image Link #1 warning: the design must cover at least 75 percent of the full "
    "room/staged image."
)

# Wayfair's main-image rule; the AI check only warns, it never blocks export.
MIN_MAIN_IMAGE_DESIGN_COVERAGE_PERCENT: int = 75
MAIN_IMAGE_CHECK_DELAY_SECONDS: float = 1.0
# The AI's design box is rough, so a size is questioned only when the design is
# clearly longer one way (by this factor) and the entered size is clearly longer
# the other way. Near-square designs and sizes never raise a warning.
CLEAR_DESIGN_ELONGATION: float = 1.3
CLEAR_SIZE_ELONGATION: float = 1.1

AUTOFILL_HELPER_TEXT: str = "Press Enter to autofill."
