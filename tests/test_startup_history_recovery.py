"""Regression coverage for the December v1.0.2 stabilization."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from sidedock import autostart
from sidedock.storage import atomic_write_json, partition_history


class HistoryRecoveryTests(unittest.TestCase):
    def test_partition_preserves_invalid_and_unknown_rows(self):
        valid = [
            {"type": "text", "content": "fixture"},
            {"type": "note", "content": "note", "pinned": True},
            {"type": "file", "name": "old.txt", "path": "missing.txt"},
            {"type": "image", "path": "missing.png"},
        ]
        invalid = [None, 4, {"type": "text", "content": 42},
                   {"type": "file", "path": "missing.txt"},
                   {"type": "image", "path": None},
                   {"type": "future", "payload": {"keep": True}}]
        readable, unreadable = partition_history(valid + invalid)
        self.assertEqual(readable, valid)
        self.assertEqual(unreadable, invalid)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "items.json"
            atomic_write_json(path, [*readable, *unreadable])
            self.assertEqual(json.loads(path.read_text()), valid + invalid)


class StartupMigrationTests(unittest.TestCase):
    def setUp(self):
        self.registry = MagicMock()
        self.enterContext(patch.dict(sys.modules, {"winreg": self.registry}))
        self.enterContext(patch.object(sys, "frozen", True, create=True))
        self.enterContext(patch.object(autostart, "current_startup_command",
                                      return_value=r"C:\SideDock\SideDock.exe"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.legacy = self.root / "SideDock.vbs"
        self.legacy.write_text("obsolete fixture")
        self.other = self.root / "OtherApp.vbs"
        self.other.write_text("unrelated fixture")
        self.enterContext(patch.object(autostart, "legacy_launcher", return_value=self.legacy))

    def test_quoted_current_entry_migrates_only_legacy_script(self):
        self.registry.QueryValueEx.return_value = ('"C:\\SideDock\\SideDock.exe"', 1)
        self.assertTrue(autostart.is_enabled())
        autostart.remove_duplicate_legacy_launcher()
        self.assertFalse(self.legacy.exists())
        self.assertTrue(self.other.exists())

    def test_stale_entry_does_not_enable_startup_or_remove_legacy(self):
        self.registry.QueryValueEx.return_value = (r"C:\old\SideDock.exe", 1)
        self.assertFalse(autostart.is_enabled())
        autostart.remove_duplicate_legacy_launcher()
        self.assertTrue(self.legacy.exists())

    def test_missing_entry_does_not_enable_startup(self):
        self.registry.QueryValueEx.side_effect = FileNotFoundError
        self.assertFalse(autostart.is_enabled())
        autostart.remove_duplicate_legacy_launcher()
        self.registry.SetValueEx.assert_not_called()

    def test_explicit_enable_and_disable_remove_legacy(self):
        autostart.set_enabled(True)
        self.registry.SetValueEx.assert_called_once()
        self.assertFalse(self.legacy.exists())
        self.legacy.write_text("obsolete fixture")
        autostart.set_enabled(False)
        self.registry.DeleteValue.assert_called_once()
        self.assertFalse(self.legacy.exists())
        self.assertTrue(self.other.exists())


if __name__ == "__main__":
    unittest.main()
