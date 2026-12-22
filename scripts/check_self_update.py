"""Smoke-test the self-update swap on a freshly built app, before it is uploaded.

Usage (from the repository root, in the build job):
    python scripts/check_self_update.py ARCHIVE

``ARCHIVE`` is the zip that is about to be published. The script installs the
build into a temporary folder, starts it, and updates it with the same archive
through ``app.self_update``, the way a running app updates itself. It fails
the build when the swap, the restart, or the clean-up does not work, so a
release whose updater is broken never reaches the operators.
"""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import self_update  # noqa: E402

START_SECONDS = 15
SWAP_SECONDS = 90


def fail(message: str) -> None:
    """Stop with an error the workflow log shows clearly."""

    raise SystemExit(f"Self-update check failed: {message}")


def running_images(name: str) -> int:
    """Return how many Windows processes run the image ``name``."""

    listing = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return sum(1 for line in listing.splitlines() if name.lower() in line.lower())


def check_windows(archive: Path, folder: Path) -> None:
    """Replace a running ``.exe`` and confirm the new one starts."""

    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(folder)
    executables = list(folder.glob("*.exe"))
    if len(executables) != 1:
        fail(f"expected one .exe in the archive, found {executables}")
    executable = executables[0]
    old_size = executable.stat().st_size

    self_update.start_windows_app(executable)
    time.sleep(START_SECONDS)
    before = running_images(executable.name)
    if before == 0:
        fail("the app was not running, so the swap would prove nothing")

    update = folder / "update.zip"
    shutil.copy(archive, update)
    try:
        # The real thing: rename the running .exe, move the new one in, start it.
        self_update.install_and_restart(self_update.Installation(executable), update)
        backup = executable.with_name(executable.name + self_update.OLD_BUILD_SUFFIX)
        if update.exists():
            fail("the downloaded archive was not deleted")
        if not executable.is_file() or executable.stat().st_size != old_size:
            fail("the new .exe is not in place")
        if not backup.is_file():
            fail("the previous .exe was not kept until the new one started")
        time.sleep(START_SECONDS)
        after = running_images(executable.name)
        if after <= before:
            fail(
                f"the new app did not start ({before} processes before, {after} after)"
            )
    finally:
        subprocess.run(
            ["taskkill", "/F", "/T", "/IM", executable.name],
            capture_output=True,
            check=False,
        )
    self_update.remove_leftovers(executable, attempts=20, delay=1.0)
    leftovers = sorted(path.name for path in folder.iterdir() if path != executable)
    if leftovers:
        fail(f"update leftovers were not removed: {leftovers}")
    print(f"Windows self-update works: {before} -> {after} processes, no leftovers")


def check_macos(archive: Path, folder: Path) -> None:
    """Hand an update to the helper script and confirm it swaps the bundle."""

    subprocess.run(
        ["/usr/bin/ditto", "-x", "-k", str(archive), str(folder)], check=True
    )
    bundles = list(folder.glob("*.app"))
    if len(bundles) != 1:
        fail(f"expected one .app in the archive, found {bundles}")
    bundle = bundles[0]
    marker = bundle / "Contents" / "old-build-marker"
    marker.write_text("previous version", encoding="utf-8")

    update = folder / "update.zip"
    shutil.copy(archive, update)
    # A short-lived stand-in for the running app: it hands over and quits, as
    # the app does. The helper then waits for it, swaps, and starts the build.
    stand_in = (
        "import sys; from pathlib import Path; from app import self_update as u; "
        "u.install_and_restart(u.Installation(Path(sys.argv[1])), Path(sys.argv[2]))"
    )
    subprocess.run(
        [sys.executable, "-c", stand_in, str(bundle), str(update)],
        check=True,
        cwd=Path(__file__).resolve().parent.parent,
    )
    started = False
    try:
        deadline = time.monotonic() + SWAP_SECONDS
        while time.monotonic() < deadline:
            # The restarted app shows up as a process running from the bundle.
            started = started or (
                subprocess.run(
                    ["/usr/bin/pgrep", "-f", f"{bundle}/Contents/MacOS/"],
                    capture_output=True,
                    check=False,
                ).returncode
                == 0
            )
            staged = [p for p in folder.iterdir() if p.name.startswith(".")]
            if started and not marker.exists() and not staged and bundle.is_dir():
                break
            time.sleep(0.2)
        else:
            fail(
                "the helper did not finish: "
                f"old build still there={marker.exists()}, new app started={started}, "
                f"left in the folder={sorted(p.name for p in folder.iterdir())}"
            )
        if update.exists():
            fail("the downloaded archive was not deleted")
        self_update.read_bundle_info(bundle)
    finally:
        subprocess.run(["/usr/bin/pkill", "-f", str(bundle)], check=False)
    print("macOS self-update works: bundle swapped, app restarted, no leftovers")


def main() -> None:
    """Run the check for the platform this build is for."""

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("archive", type=Path)
    archive = parser.parse_args().archive.resolve()
    if not archive.is_file():
        fail(f"not a file: {archive}")

    folder = Path(tempfile.mkdtemp(prefix="self-update-check-"))
    try:
        if sys.platform == "win32":
            check_windows(archive, folder)
        elif sys.platform == "darwin":
            check_macos(archive, folder)
        else:
            fail(f"unsupported platform: {sys.platform}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
