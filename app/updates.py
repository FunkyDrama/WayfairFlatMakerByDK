"""Check GitHub Releases for a newer application version."""

from dataclasses import dataclass
import json
import re
import sys
from urllib.error import URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

GITHUB_REPOSITORY = "FunkyDrama/WayfairFlatMakerByDK"
LATEST_RELEASE_API_URL = (
    f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
)
UPDATE_CHECK_TIMEOUT_SECONDS = 10
# Release asset with the SHA-256 of each build archive. The archives themselves
# are private (they contain the API key), but their checksums are public, so
# the app can verify a download before installing it.
CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"


@dataclass(frozen=True)
class ReleaseInfo:
    """The newest published release and its instructions page."""

    version: str
    page_url: str
    # ``None`` for releases published before the app could update itself.
    checksums_url: str | None = None


def parse_version(value: str) -> tuple[int, ...]:
    """Parse a version such as ``v7.1.0`` into comparable numbers."""

    return tuple(int(part) for part in re.findall(r"\d+", value))


def is_newer_version(candidate: str, current: str) -> bool:
    """Return whether ``candidate`` is a later version than ``current``."""

    candidate_parts = parse_version(candidate)
    current_parts = parse_version(current)
    if not candidate_parts or not current_parts:
        return False
    width = max(len(candidate_parts), len(current_parts))
    return candidate_parts + (0,) * (width - len(candidate_parts)) > (
        current_parts + (0,) * (width - len(current_parts))
    )


def fetch_latest_release() -> ReleaseInfo | None:
    """Return the latest GitHub release, or ``None`` when it is unavailable."""

    request = Request(
        LATEST_RELEASE_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "WayfairFlatMaker-update-check",
        },
    )
    try:
        with urlopen(request, timeout=UPDATE_CHECK_TIMEOUT_SECONDS) as response:
            data = json.load(response)
    except (OSError, URLError, ValueError):
        return None

    version = data.get("tag_name")
    page_url = data.get("html_url")
    if not isinstance(version, str) or not isinstance(page_url, str):
        return None
    return ReleaseInfo(
        version=version.lstrip("v"),
        page_url=page_url,
        checksums_url=find_checksums_url(data.get("assets")),
    )


def find_checksums_url(assets: object) -> str | None:
    """Return the download link of the release's checksum file, if it has one."""

    if not isinstance(assets, list):
        return None
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == CHECKSUMS_ASSET_NAME:
            url = asset.get("browser_download_url")
            if isinstance(url, str) and url.startswith("https://"):
                return url
    return None


def direct_download_url(url: str) -> str:
    """Make a Dropbox share link start the download instead of a preview page."""

    parts = urlsplit(url)
    if not parts.netloc.lower().endswith("dropbox.com"):
        return url
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["dl"] = "1"
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


def platform_download_url(
    macos_url: str, windows_url: str, platform: str = sys.platform
) -> str:
    """Return the build link for the running platform, or ``""`` if none is set."""

    url = {"darwin": macos_url, "win32": windows_url}.get(platform, "").strip()
    if urlsplit(url).scheme not in {"http", "https"}:
        return ""
    return direct_download_url(url)


def find_available_update(current_version: str) -> ReleaseInfo | None:
    """Return the latest release when it is newer than ``current_version``."""

    release = fetch_latest_release()
    if release is None or not is_newer_version(release.version, current_version):
        return None
    return release
