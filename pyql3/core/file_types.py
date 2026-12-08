"""File-name tests that must stay cheap to import: `main.py` reaches this module, through
the poller, before the splash screen is shown. Import nothing slow here."""
import os

ASDF_SUFFIXES = (".asdf",)


def is_asdf_path(path):
    """True for a name ending in `.asdf`, in any case. Hidden files are excluded, as
    `poller.is_fits_path` excludes them."""
    name = os.path.basename(path)
    return not name.startswith(".") and name.lower().endswith(ASDF_SUFFIXES)
