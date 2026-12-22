"""The "Update available" dialog and the one-click update behind it."""

import asyncio
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import TYPE_CHECKING

import flet as ft

from app.diagnostics import get_logger
from app.self_update import (
    ARCHIVE_NAMES,
    Installation,
    UpdateBlocker,
    UpdateError,
    UpdateFailure,
    download_archive,
    fetch_expected_checksum,
    find_installation,
    install_and_restart,
)
from app.settings import settings
from app.updates import ReleaseInfo, platform_download_url
from app.version import get_app_version

if TYPE_CHECKING:
    from app.flat_maker import WayfairFlatMaker

logger = get_logger("update")

# Remembered across the restart so the new version can confirm the update.
UPDATED_FROM_KEY = "updated_from_version"
DIALOG_WIDTH = 440
PROGRESS_REFRESH_SECONDS = 0.25
# The window normally takes the app down with it; this is the safety net.
QUIT_GRACE_SECONDS = 3


def blocker_message(maker: "WayfairFlatMaker", blocker: UpdateBlocker) -> str:
    """Explain why the app cannot update itself and what the operator can do."""

    if blocker is UpdateBlocker.TRANSLOCATED:
        return maker._(
            "The app cannot update itself from here: macOS is running it from a "
            "temporary copy. Move the app to the Applications folder, open it "
            "from there, and the Update button will appear. For now you can "
            "download the new version manually."
        )
    if sys.platform == "darwin":
        return maker._(
            "The app cannot update itself here: it has no permission to change "
            "the folder it is in. Move it to the Applications folder, or "
            "download the new version manually."
        )
    return maker._(
        "The app cannot update itself here: it has no permission to change the "
        "folder it is in. Move it to a folder of your own, such as Desktop or "
        "Documents, or download the new version manually."
    )


def failure_message(maker: "WayfairFlatMaker", failure: UpdateFailure) -> str:
    """Return the operator-facing reason an update did not go through."""

    if failure is UpdateFailure.DOWNLOAD:
        return maker._(
            "Could not download the update. Check the internet connection and "
            "try again."
        )
    if failure is UpdateFailure.CHECKSUM:
        return maker._(
            "The downloaded update did not pass the integrity check, so it was "
            "not installed. Try again later."
        )
    return maker._("Could not install the update.")


def build_update_dialog(
    maker: "WayfairFlatMaker", release: ReleaseInfo
) -> ft.AlertDialog:
    """Build the dialog that announces a newer version and can install it."""

    # Builds are private, so the link comes from .env; without it the
    # release page explains how to get the new version.
    download_url = platform_download_url(
        settings.download_url_macos, settings.download_url_windows
    )
    installation = find_installation() if download_url else None
    can_self_update = (
        installation is not None
        and installation.blocker is None
        and bool(release.checksums_url)
    )
    blocker = installation.blocker if installation and release.checksums_url else None
    if blocker is not None:
        logger.info("Self-update is not possible here: %s", blocker.value)

    dialog = ft.AlertDialog(modal=True, actions_alignment=ft.MainAxisAlignment.END)

    async def open_link(e: ft.Event[ft.Button]) -> None:
        maker.page.pop_dialog()
        logger.info(
            "Update %s: opening the %s",
            release.version,
            "download link" if download_url else "release page",
        )
        await maker.url_launcher.launch_url(download_url or release.page_url)

    async def install(e: ft.Event[ft.Button]) -> None:
        assert installation is not None
        await run_self_update(maker, dialog, release, installation, download_url)

    async def skip_version(e: ft.Event[ft.TextButton]) -> None:
        maker.page.pop_dialog()
        await maker.prefs.set("skipped_update_version", release.version)

    def later(e: ft.Event[ft.TextButton]) -> None:
        maker.page.pop_dialog()

    if can_self_update:
        hint = maker._(
            "The app will download the update, install it, and restart by itself."
        )
        main_button = ft.FilledButton(
            maker._("Update"), icon=ft.Icons.SYSTEM_UPDATE_ALT, on_click=install
        )
    elif download_url:
        hint = maker._(
            "Download the archive, close the app, and replace "
            "the old version with the new one."
        )
        main_button = ft.FilledButton(
            maker._("Download"), icon=ft.Icons.DOWNLOAD, on_click=open_link
        )
    else:
        hint = ""
        main_button = ft.FilledButton(
            maker._("How to update"), icon=ft.Icons.OPEN_IN_NEW, on_click=open_link
        )

    dialog.title = ft.Text(maker._("Update available"))
    dialog.content = ft.Column(
        [
            ft.Text(
                maker._(
                    "Version %(new)s is available. You are using version %(current)s."
                )
                % {"new": release.version, "current": get_app_version()}
            ),
            ft.Text(
                blocker_message(maker, blocker) if blocker else "",
                color=ft.Colors.ORANGE_800,
                visible=blocker is not None,
            ),
            ft.Text(hint, visible=bool(hint) and blocker is None),
        ],
        tight=True,
        width=DIALOG_WIDTH,
    )
    dialog.actions = [
        ft.TextButton(maker._("Skip this version"), on_click=skip_version),
        ft.TextButton(maker._("Later"), on_click=later),
        main_button,
    ]
    return dialog


async def run_self_update(
    maker: "WayfairFlatMaker",
    dialog: ft.AlertDialog,
    release: ReleaseInfo,
    installation: Installation,
    download_url: str,
) -> None:
    """Download, verify, and install the release, showing progress in ``dialog``."""

    status = ft.Text(maker._("Downloading the update..."))
    bar = ft.ProgressBar(value=None)
    dialog.title = ft.Text(maker._("Updating the app"))
    dialog.content = ft.Column([status, bar], tight=True, width=DIALOG_WIDTH)
    dialog.actions = []
    maker.page.update()
    logger.info("Update %s: started from %s", release.version, get_app_version())

    progress: list[int | None] = [0, None]

    def on_progress(received: int, total: int | None) -> None:
        progress[0], progress[1] = received, total

    work_folder = Path(tempfile.mkdtemp(prefix="WayfairFlatMakerUpdate-"))
    archive = work_folder / ARCHIVE_NAMES[sys.platform]
    try:
        expected = await asyncio.to_thread(
            fetch_expected_checksum, release.checksums_url or ""
        )
        download = asyncio.ensure_future(
            asyncio.to_thread(
                download_archive, download_url, archive, expected, on_progress
            )
        )
        while not download.done():
            received, total = progress
            if received and total:
                percent = min(100, received * 100 // total)
                bar.value = percent / 100
                status.value = maker._("Downloading the update... %(percent)s%%") % {
                    "percent": percent
                }
                maker.page.update()
            await asyncio.sleep(PROGRESS_REFRESH_SECONDS)
        await download

        status.value = maker._("Installing the update...")
        bar.value = None
        maker.page.update()
        await maker.prefs.set(UPDATED_FROM_KEY, get_app_version())
        await asyncio.to_thread(install_and_restart, installation, archive)
    except UpdateError as exc:
        logger.warning("Update %s failed: %s", release.version, exc)
        await maker.prefs.remove(UPDATED_FROM_KEY)
        show_failure(maker, dialog, release, exc.failure, download_url)
        return
    except Exception:
        logger.exception("Update %s failed unexpectedly", release.version)
        await maker.prefs.remove(UPDATED_FROM_KEY)
        show_failure(maker, dialog, release, UpdateFailure.INSTALL, download_url)
        return
    finally:
        # The downloaded archive never outlives the attempt.
        shutil.rmtree(work_folder, ignore_errors=True)

    status.value = maker._("Restarting the app...")
    maker.page.update()
    await quit_app(maker.page)


def show_failure(
    maker: "WayfairFlatMaker",
    dialog: ft.AlertDialog,
    release: ReleaseInfo,
    failure: UpdateFailure,
    download_url: str,
) -> None:
    """Turn the progress dialog into an error with a manual way out."""

    async def download_manually(e: ft.Event[ft.Button]) -> None:
        maker.page.pop_dialog()
        logger.info("Update %s: opening the download link", release.version)
        await maker.url_launcher.launch_url(download_url)

    def close(e: ft.Event[ft.TextButton]) -> None:
        maker.page.pop_dialog()

    dialog.title = ft.Text(maker._("Update failed"))
    dialog.content = ft.Column(
        [
            ft.Text(failure_message(maker, failure)),
            ft.Text(maker._("Your current version keeps working.")),
        ],
        tight=True,
        width=DIALOG_WIDTH,
    )
    dialog.actions = [
        ft.TextButton(maker._("Close"), on_click=close),
        ft.FilledButton(
            maker._("Download manually"),
            icon=ft.Icons.DOWNLOAD,
            on_click=download_manually,
        ),
    ]
    maker.page.update()


async def quit_app(page: ft.Page) -> None:
    """Close the window and end the process so the new version can take over."""

    try:
        await asyncio.wait_for(page.window.destroy(), timeout=QUIT_GRACE_SECONDS)
    except Exception:
        logger.warning("Could not close the window before restarting", exc_info=True)
    await asyncio.sleep(QUIT_GRACE_SECONDS)
    logging.shutdown()
    os._exit(0)


async def announce_finished_update(maker: "WayfairFlatMaker") -> None:
    """After a self-update, tell the operator which version is now running."""

    previous = await maker.prefs.get(UPDATED_FROM_KEY)
    if not previous:
        return
    await maker.prefs.remove(UPDATED_FROM_KEY)
    current = get_app_version()
    if previous == current:
        logger.warning("Update from %s did not take effect", previous)
        return
    logger.info("Updated from %s to %s", previous, current)
    maker.page.show_dialog(
        ft.SnackBar(
            ft.Text(
                maker._("The app was updated to version %(version)s.")
                % {"version": current}
            ),
            bgcolor=ft.Colors.GREEN_100,
        )
    )
