"""Utility helpers shared by the UI and validation layers."""

from enum import Enum
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable
from urllib.parse import urlparse

from app.constants import (
    CLEAR_SIZE_ELONGATION,
    DECAL_SIZE_PRESETS,
    URL_PATTERN,
    WALLPAPER_SIZE_PRESETS,
)

Translator = Callable[[str], str]
HintSets = tuple[list[str], list[str]]


def get_hint_sets(
    print_type_value: str | None,
    translate: Translator,
) -> HintSets:
    """Return width and height hints for the selected print type."""

    if not print_type_value:
        return [""], [""]

    if print_type_value == "wallpapers":
        width_hints = [str(width) for width, _ in WALLPAPER_SIZE_PRESETS]
        height_hints = [str(height) for _, height in WALLPAPER_SIZE_PRESETS]
        return width_hints, height_hints

    width_hints = [str(width) for width, _ in DECAL_SIZE_PRESETS]
    height_hints = [str(height) for _, height in DECAL_SIZE_PRESETS]
    return width_hints, height_hints


def extract_hint_value(hint_text: str | None) -> str:
    """Extract the first numeric token from a hint string."""

    if not hint_text:
        return ""
    match = re.search(r"\d+(?:[.,]\d+)?", hint_text)
    return match.group(0).replace(",", ".") if match else ""


def contains_link(value: str) -> bool:
    """Return ``True`` when the text looks like it contains a URL."""

    return bool(URL_PATTERN.search(value))


def is_valid_url(value: str) -> bool:
    """Validate a URL against the schemes accepted by the form."""

    parsed = urlparse(value.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def open_file(path: Path) -> None:
    """Open a file with the operating system's default application."""

    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def reveal_file(path: Path) -> None:
    """Show a file selected in Finder or Explorer, or open its folder."""

    if sys.platform == "win32":
        subprocess.Popen(["explorer", f"/select,{path}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


class Orientation(Enum):
    """Which side of a size or design is longer."""

    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"
    SQUARE = "square"


def size_orientation(width: int, height: int) -> Orientation:
    """Return the orientation of an entered width x height size."""

    if width > height:
        return Orientation.HORIZONTAL
    if width < height:
        return Orientation.VERTICAL
    return Orientation.SQUARE


def clear_orientation(ratio: float, threshold: float) -> Orientation | None:
    """Return the orientation of a width/height ratio that is clearly not square."""

    if ratio >= threshold:
        return Orientation.HORIZONTAL
    if 0 < ratio <= 1 / threshold:
        return Orientation.VERTICAL
    return None


def orientation_conflict(width: int, height: int, design: Orientation | None) -> bool:
    """Return ``True`` when a size clearly runs the other way than the design.

    Only an elongated design can be contradicted, and only by a size that is
    itself clearly elongated: the AI check is too rough to judge anything finer.
    """

    if design not in (Orientation.HORIZONTAL, Orientation.VERTICAL):
        return False
    if width <= 0 or height <= 0:
        return False
    entered = clear_orientation(width / height, CLEAR_SIZE_ELONGATION)
    return entered is not None and entered is not design
