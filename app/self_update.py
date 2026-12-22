"""Replace the running app with a newer build: download, verify, swap, restart.

Windows builds are a single ``.exe`` (``flet pack``) and macOS builds are an
``.app`` bundle (``flet build``). The new build is staged next to the installed
one, so the swap is a rename on the same disk and never leaves a half-written
app. Nothing here touches the UI; ``app/update_ui.py`` drives these steps.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import zipfile

from app.diagnostics import get_logger

logger = get_logger("update")

# Archive names in the release's checksum file; the CI workflow uploads builds
# under the same names.
ARCHIVE_NAMES = {
    "darwin": "WayfairFlatMakerByDK_macOS.zip",
    "win32": "WayfairFlatMakerByDK_Windows.zip",
}
DOWNLOAD_TIMEOUT_SECONDS = 30
DOWNLOAD_CHUNK_BYTES = 256 * 1024
# The macOS helper gives the old app this long to quit before it gives up.
QUIT_TIMEOUT_SECONDS = 60
OLD_BUILD_SUFFIX = ".old"
NEW_BUILD_SUFFIX = ".new"
STAGING_PREFIX = ".WayfairFlatMakerByDK-update-"
USER_AGENT = "WayfairFlatMaker-updater"

ProgressHandler = Callable[[int, int | None], None]


class UpdateBlocker(Enum):
    """Why the app cannot replace itself where it is installed."""

    # macOS runs a quarantined app from a hidden read-only copy until the user
    # moves it out of the folder it was downloaded to.
    TRANSLOCATED = "translocated"
    NO_WRITE_ACCESS = "no_write_access"


class UpdateFailure(Enum):
    """What went wrong, so the UI can explain it."""

    DOWNLOAD = "download"
    CHECKSUM = "checksum"
    INSTALL = "install"


class UpdateError(Exception):
    """An update step failed; the installed app is still intact."""

    def __init__(self, failure: UpdateFailure, detail: str) -> None:
        """Store the failure kind and a technical detail for the log."""

        super().__init__(detail)
        self.failure = failure


@dataclass(frozen=True)
class Installation:
    """The packaged app on disk: the ``.exe`` on Windows, the ``.app`` on macOS."""

    path: Path
    blocker: UpdateBlocker | None = None


def find_installation() -> Installation | None:
    """Return the packaged app this process runs from, or ``None`` from source."""

    if sys.platform == "win32":
        if not getattr(sys, "frozen", False):
            return None
        path = Path(sys.executable).resolve()
    elif sys.platform == "darwin":
        bundle = enclosing_app_bundle(Path(__file__).resolve())
        if bundle is None:
            return None
        path = bundle
    else:
        return None
    return Installation(path=path, blocker=find_blocker(path))


def enclosing_app_bundle(path: Path) -> Path | None:
    """Return the outermost ``.app`` bundle that contains ``path``."""

    for parent in reversed(path.parents):
        if parent.suffix == ".app" and (parent / "Contents" / "MacOS").is_dir():
            return parent
    return None


def find_blocker(path: Path) -> UpdateBlocker | None:
    """Return why the app at ``path`` cannot be replaced, if anything."""

    if "AppTranslocation" in path.parts:
        return UpdateBlocker.TRANSLOCATED
    if not can_write_to(path.parent):
        return UpdateBlocker.NO_WRITE_ACCESS
    if path.is_dir() and not os.access(path, os.W_OK):
        return UpdateBlocker.NO_WRITE_ACCESS
    return None


def can_write_to(folder: Path) -> bool:
    """Return whether files can really be created in ``folder``.

    Permission bits do not tell the whole story (Windows ACLs, macOS privacy
    prompts), so this creates and removes a hidden temporary folder.
    """

    try:
        probe = tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=folder)
    except OSError:
        return False
    shutil.rmtree(probe, ignore_errors=True)
    return True


def parse_checksums(text: str) -> dict[str, str]:
    """Parse ``sha256sum`` output into ``{file name: lowercase hex digest}``."""

    checksums: dict[str, str] = {}
    for line in text.splitlines():
        digest, _, name = line.strip().partition(" ")
        name = name.strip().lstrip("*")
        if len(digest) == 64 and name:
            try:
                int(digest, 16)
            except ValueError:
                continue
            checksums[name] = digest.lower()
    return checksums


def fetch_expected_checksum(checksums_url: str, platform: str = sys.platform) -> str:
    """Return the published SHA-256 of this platform's archive."""

    archive_name = ARCHIVE_NAMES.get(platform, "")
    request = Request(checksums_url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            text = response.read(64 * 1024).decode("utf-8", errors="replace")
    except (OSError, URLError) as exc:
        raise UpdateError(UpdateFailure.DOWNLOAD, f"checksums: {exc}") from exc
    checksum = parse_checksums(text).get(archive_name)
    if checksum is None:
        raise UpdateError(
            UpdateFailure.CHECKSUM, f"no checksum published for {archive_name}"
        )
    return checksum


def download_archive(
    url: str,
    destination: Path,
    expected_sha256: str,
    on_progress: ProgressHandler | None = None,
) -> None:
    """Download ``url`` to ``destination`` and verify its SHA-256.

    A file that fails the check is deleted, so nothing unverified is installed.
    """

    digest = hashlib.sha256()
    received = 0
    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with (
            urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response,
            destination.open("wb") as file,
        ):
            length = response.headers.get("Content-Length", "")
            total = int(length) if length.isdigit() else None
            while chunk := response.read(DOWNLOAD_CHUNK_BYTES):
                file.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if on_progress is not None:
                    on_progress(received, total)
    except (OSError, URLError) as exc:
        destination.unlink(missing_ok=True)
        raise UpdateError(UpdateFailure.DOWNLOAD, f"download: {exc}") from exc

    if total is not None and received != total:
        destination.unlink(missing_ok=True)
        raise UpdateError(
            UpdateFailure.DOWNLOAD, f"download stopped at {received} of {total} bytes"
        )
    actual = digest.hexdigest()
    if actual != expected_sha256.lower():
        destination.unlink(missing_ok=True)
        raise UpdateError(
            UpdateFailure.CHECKSUM,
            f"checksum mismatch after {received} bytes: got {actual}",
        )
    logger.info("Update downloaded and verified: %s bytes", received)


def install_and_restart(installation: Installation, archive: Path) -> None:
    """Swap in the build from ``archive`` and start it; the caller then quits.

    The archive is deleted as soon as it is unpacked. On Windows the swap
    happens here and the new app is already starting when this returns. On
    macOS a detached helper does the swap once this process has quit.
    """

    try:
        if sys.platform == "win32":
            install_windows(installation.path, archive)
        else:
            install_macos(installation.path, archive)
    except UpdateError:
        raise
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        raise UpdateError(UpdateFailure.INSTALL, f"install: {exc!r}") from exc
    finally:
        archive.unlink(missing_ok=True)


def install_windows(executable: Path, archive: Path) -> None:
    """Replace the running ``.exe`` and start the new one.

    Windows lets a running program be renamed but not overwritten, so the old
    file moves aside and the new build takes its name. The new app deletes the
    old file when it starts (see ``clean_up_previous_build``).
    """

    staged = executable.with_name(executable.name + NEW_BUILD_SUFFIX)
    backup = executable.with_name(executable.name + OLD_BUILD_SUFFIX)
    with zipfile.ZipFile(archive) as bundle:
        members = [name for name in bundle.namelist() if name.lower().endswith(".exe")]
        if len(members) != 1:
            raise UpdateError(
                UpdateFailure.INSTALL, f"expected one .exe in the archive: {members}"
            )
        with bundle.open(members[0]) as source, staged.open("wb") as target:
            shutil.copyfileobj(source, target)
    archive.unlink(missing_ok=True)

    try:
        backup.unlink(missing_ok=True)
        os.replace(executable, backup)
    except OSError:
        staged.unlink(missing_ok=True)
        raise
    try:
        os.replace(staged, executable)
        hide_on_windows(backup)
        start_windows_app(executable)
    except OSError:
        # Put the working version back; the operator keeps a usable app.
        executable.unlink(missing_ok=True)
        os.replace(backup, executable)
        staged.unlink(missing_ok=True)
        raise
    logger.info("Update installed; the new version is starting")


def start_windows_app(executable: Path) -> None:
    """Start the new ``.exe`` as an independent process."""

    environment = {
        name: value
        for name, value in os.environ.items()
        # The running app's Flet and PyInstaller settings point at this
        # process's server and unpacked files; the new app must set its own.
        if not name.upper().startswith(("FLET_", "_PYI", "_MEI"))
    }
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        try:
            import ctypes

            # PyInstaller points the DLL search path at this app's unpacked
            # files, and child processes inherit it; give the new app a clean one.
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        except (OSError, AttributeError):
            pass
    detached = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        [str(executable)],
        cwd=str(executable.parent),
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=detached,
    )


def hide_on_windows(path: Path) -> None:
    """Hide a leftover file in Explorer until it is deleted."""

    if sys.platform != "win32":
        return
    try:
        import ctypes

        file_attribute_hidden = 0x2
        ctypes.windll.kernel32.SetFileAttributesW(str(path), file_attribute_hidden)
    except (OSError, AttributeError):
        pass


MACOS_HELPER_SCRIPT = """#!/bin/sh
# Finishes an update once the old app has quit:
#   $1 pid of the old app, $2 installed .app, $3 new .app, $4 staging folder
pid=$1; app=$2; new=$3; staging=$4
waited=0
while kill -0 "$pid" 2>/dev/null; do
    if [ "$waited" -ge __QUIT_TIMEOUT_TICKS__ ]; then
        rm -rf "$staging"
        exit 1
    fi
    sleep 0.2
    waited=$((waited + 1))
done
# Let the system notice that the old app is gone before starting the new one.
sleep 0.5
previous="$staging/previous.app"
if mv "$app" "$previous"; then
    if ! mv "$new" "$app"; then
        mv "$previous" "$app"
    fi
fi
/usr/bin/open -n "$app"
# Removes the previous version, anything left of the download, and this script.
rm -rf "$staging"
"""


def install_macos(bundle: Path, archive: Path) -> None:
    """Unpack the new ``.app`` beside the installed one and hand over to a helper.

    A running app must not be swapped under its own feet (it loads files from
    its bundle lazily), so a detached shell script waits for this process to
    quit, moves the bundles, starts the new app, and removes what is left.
    """

    staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=bundle.parent))
    try:
        # ditto keeps symlinks, permissions, and the code signature intact.
        subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(archive), str(staging)],
            check=True,
            capture_output=True,
            timeout=300,
        )
        archive.unlink(missing_ok=True)
        new_bundle = find_unpacked_bundle(staging, bundle)
        # Not set for files this app downloads itself, but a quarantine flag
        # would make macOS block the new version, so make sure it is gone.
        subprocess.run(
            ["/usr/bin/xattr", "-dr", "com.apple.quarantine", str(new_bundle)],
            check=False,
            capture_output=True,
            timeout=120,
        )
        script = staging / "install.sh"
        script.write_text(
            MACOS_HELPER_SCRIPT.replace(
                "__QUIT_TIMEOUT_TICKS__", str(QUIT_TIMEOUT_SECONDS * 5)
            ),
            encoding="utf-8",
        )
        subprocess.Popen(
            [
                "/bin/sh",
                str(script),
                str(os.getpid()),
                str(bundle),
                str(new_bundle),
                str(staging),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    logger.info("Update unpacked; it will be installed when the app quits")


def find_unpacked_bundle(staging: Path, installed: Path) -> Path:
    """Return the ``.app`` unpacked into ``staging`` after checking it is ours."""

    bundles = [path for path in staging.iterdir() if path.suffix == ".app"]
    if len(bundles) != 1:
        raise UpdateError(
            UpdateFailure.INSTALL, f"expected one .app in the archive: {bundles}"
        )
    new_info = read_bundle_info(bundles[0])
    installed_info = read_bundle_info(installed)
    new_identifier = new_info.get("CFBundleIdentifier")
    if not new_identifier or new_identifier != installed_info.get("CFBundleIdentifier"):
        raise UpdateError(
            UpdateFailure.INSTALL, f"unexpected app in the archive: {new_identifier}"
        )
    return bundles[0]


def read_bundle_info(bundle: Path) -> dict[str, object]:
    """Read an app bundle's ``Info.plist``."""

    try:
        with (bundle / "Contents" / "Info.plist").open("rb") as file:
            info: dict[str, object] = plistlib.load(file)
    except (OSError, plistlib.InvalidFileException) as exc:
        raise UpdateError(
            UpdateFailure.INSTALL, f"unreadable Info.plist: {exc}"
        ) from exc
    return info


def clean_up_previous_build() -> None:
    """Delete what an earlier update left beside the app, in the background.

    On Windows the previous ``.exe`` cannot be deleted while it is still shutting
    down, so the new version removes it after start-up. A ``.new`` file or a
    staging folder is only left when an update was interrupted.
    """

    try:
        installation = find_installation()
    except OSError:
        return
    if installation is None or installation.blocker is not None:
        return
    threading.Thread(
        target=remove_leftovers, args=(installation.path,), daemon=True
    ).start()


def remove_leftovers(path: Path, attempts: int = 30, delay: float = 2.0) -> None:
    """Remove leftovers of ``path``, retrying while the old app still runs."""

    leftovers = [
        path.with_name(path.name + OLD_BUILD_SUFFIX),
        path.with_name(path.name + NEW_BUILD_SUFFIX),
    ]
    try:
        leftovers += [
            item
            for item in path.parent.iterdir()
            if item.name.startswith(STAGING_PREFIX) and item.is_dir()
        ]
    except OSError:
        pass
    for _ in range(attempts):
        remaining = []
        for leftover in leftovers:
            try:
                if leftover.is_dir():
                    shutil.rmtree(leftover)
                else:
                    leftover.unlink(missing_ok=True)
            except OSError:
                remaining.append(leftover)
        if not remaining:
            return
        leftovers = remaining
        time.sleep(delay)
    logger.warning("Could not remove update leftovers: %s", leftovers)
