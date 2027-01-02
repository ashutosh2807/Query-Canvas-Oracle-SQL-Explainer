"""Portable BI setup must also work on a disconnected Windows server."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from . import node_runtime as runtime


class PortableNodeTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "Data Canvas"
        root.mkdir()
        self.path = root / "runtime" / runtime.PACKAGE
        self.archive = root / "node.zip"
        with ZipFile(self.archive, "w") as package:
            package.writestr(f"{runtime.PACKAGE}/node.exe", b"runtime")
            package.writestr(f"{runtime.PACKAGE}/LICENSE", b"license")
            package.writestr(f"{runtime.PACKAGE}/npm.cmd", b"unused")
        self.enterContext(patch.multiple(
            runtime, ROOT=root, PORTABLE=self.path,
            ARCHIVE_SHA256=sha256(self.archive.read_bytes()).hexdigest(),
            EXE_SHA256=sha256(b"runtime").hexdigest(), LICENSE_SHA256=sha256(b"license").hexdigest(),
        ))
        self.download = self.enterContext(patch.object(runtime, "urlopen", side_effect=AssertionError("offline")))
        self.enterContext(patch.dict(os.environ, {"DATACANVAS_NODE": ""}))

    def test_offline_install_and_bundle_include_only_runtime_and_license(self):
        runtime.prepare(self.archive)
        runtime.prepare()
        self.download.assert_not_called()
        with ZipFile(runtime.bundle()) as archive:
            base = "runtime/" + runtime.PACKAGE
            self.assertEqual(set(archive.namelist()), {base + "/node.exe", base + "/LICENSE"})
            self.assertEqual(archive.read(base + "/node.exe"), b"runtime")
            self.assertEqual(archive.read(base + "/LICENSE"), b"license")

    def test_only_explicit_setup_downloads_once(self):
        self.download.side_effect = None
        self.download.return_value = BytesIO(self.archive.read_bytes())
        runtime.prepare()
        runtime.prepare()
        self.download.assert_called_once_with(runtime.URL, timeout=60)

    def test_bad_archive_does_not_leave_partial_runtime(self):
        self.archive.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            runtime.prepare(self.archive)
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.path.parent.iterdir()))

    def test_damaged_copy_is_rejected_and_preserved(self):
        runtime.prepare(self.archive)
        node = self.path / "node.exe"
        runtime.verify_selected(node)
        (self.path / "LICENSE").unlink()
        with self.assertRaisesRegex(ValueError, "missing or damaged"):
            runtime.verify_selected(node)
        node.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "missing or damaged"):
            runtime.verify_selected(node)
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            runtime.prepare()
        self.assertEqual(node.read_bytes(), b"unexpected")

    def test_priority_and_no_network_during_discovery(self):
        with patch.object(runtime, "WINDOWS", True), patch.object(runtime.shutil, "which", return_value="system"):
            self.assertEqual(runtime.executable(), "system")
            runtime.prepare(self.archive)
            self.assertEqual(runtime.executable(), str(self.path / "node.exe"))
            with patch.object(runtime, "WINDOWS", False):
                self.assertEqual(runtime.executable(), "system")
            os.environ["DATACANVAS_NODE"] = "managed"
            self.assertEqual(runtime.executable(), "managed")
        self.download.assert_not_called()
