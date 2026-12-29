"""Show the cover as Finder icon on macOS.

Finder has no previews for covers embedded in FLAC files. A custom icon is
stored next to the file's contents (resource fork), the audio file itself is
not modified.
"""

import logging
import subprocess
import sys

logger = logging.getLogger(__name__)

_SCRIPT = """
ObjC.import("AppKit");
function run(argv) {
    const image = $.NSImage.alloc.initWithContentsOfFile(argv[0]);
    if (image.isNil()) throw new Error("cover not readable");
    for (const path of argv.slice(1)) {
        if (!$.NSWorkspace.sharedWorkspace.setIconForFileOptions(image, path, 0))
            throw new Error("icon not set");
    }
}
"""


def set_finder_icon(cover, *paths):
    """Use the image `cover` as icon of the files. Never raises: a
    missing icon must not stop a download. Returns True if it worked."""
    if sys.platform != "darwin":
        return False
    try:
        subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _SCRIPT, cover, *paths],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return True
    except (OSError, subprocess.SubprocessError) as e:
        logger.info(f"Could not set the Finder icon ({type(e).__name__})")
        return False
