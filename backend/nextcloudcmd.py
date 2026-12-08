"""Locating the nextcloudcmd binary and the constants its runs share."""
import os
import shutil
from datetime import datetime

SYNC_TIMEOUT_S = 6 * 3600
NICE = 10


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def resolve():
    """Candidate list -> argv prefix, or None if absent.

    1. /usr/bin/nextcloudcmd   2. PATH   3. flatpak (the verified route on
    ArmadaOS), probed only if a flatpak binary exists.
    """
    fixed = "/usr/bin/nextcloudcmd"
    if os.path.isfile(fixed) and os.access(fixed, os.X_OK):
        return [fixed]
    found = shutil.which("nextcloudcmd")
    if found:
        return [found]
    if shutil.which("flatpak"):
        return ["flatpak", "run", "--command=nextcloudcmd",
                "com.nextcloud.desktopclient.nextcloud"]
    return None