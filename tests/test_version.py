"""The version the application reports (`pyql3.__version__`)."""
import importlib.metadata
import os
import sys
import types

import pyql3


def test_outside_a_checkout_the_version_file_outranks_the_installed_metadata(monkeypatch):
    """A bundle has no `.git`. `QuickLook3.spec` writes the version being built to
    `pyql3/_version.py`; the package metadata PyInstaller collects is whatever the last
    `uv sync` installed, which can be several releases old (`BUGS.md` R98: a 3.1.2 bundle
    reported `3.1.1.dev1`)."""
    real_exists = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda path: False if str(path).endswith(".git") else real_exists(path))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "3.1.1.dev1+stale")
    monkeypatch.setitem(sys.modules, "pyql3._version",
                        types.SimpleNamespace(version="3.1.4"))

    assert pyql3._determine_version() == "3.1.4"


def test_without_a_version_file_the_installed_metadata_is_used(monkeypatch):
    real_exists = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda path: False if str(path).endswith(".git") else real_exists(path))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "3.1.4")
    monkeypatch.setitem(sys.modules, "pyql3._version", None)     # importing it raises ImportError

    assert pyql3._determine_version() == "3.1.4"
