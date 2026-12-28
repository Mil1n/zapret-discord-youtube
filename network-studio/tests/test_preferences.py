import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from network_studio.preferences import (DEFAULTS,MAX_BYTES,Preferences,apply_import,export_preferences,load_preferences,preview_import,save_preferences,settings_path)


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.target = self.root / "MIL1N" / "NetworkStudio" / "settings.json"
        self.selected = Preferences("en", "light", "manual")

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_default_and_localappdata_path(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}):
            self.assertEqual(settings_path(), self.target)
            self.assertEqual(load_preferences(), (DEFAULTS, None))
        self.assertFalse(self.target.exists())

    def test_save_round_trip_exact_companion_fields(self):
        save_preferences(self.selected, self.target)
        self.assertEqual(load_preferences(self.target), (self.selected, None))
        self.assertEqual(json.loads(self.target.read_text()), {"version":1,"language":"en","theme":"light","update_check":"manual"})
        self.assertEqual(list(self.target.parent.glob("*.tmp")), [])

    def test_corrupt_file_untouched_and_invalid_save_rejected(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"not JSON")
        before = self.target.read_bytes()
        prefs, warning = load_preferences(self.target)
        self.assertEqual(prefs, DEFAULTS)
        self.assertTrue(warning)
        with self.assertRaises(ValueError):
            save_preferences(Preferences("en", "blue", "manual"), self.target)
        self.assertEqual(self.target.read_bytes(), before)

    def test_strict_preview_rejects_all_extra_fields_bad_types_and_size(self):
        candidate = self.root / "candidate.json"
        good = {"version":1,"language":"en","theme":"light","update_check":"manual"}
        for change in ({"version":True},{"version":2},{"language":[]},{"theme":"Dark"},{"update_check":"automatic"},{"secret":"not saved"},{"target":"example.invalid"}):
            candidate.write_text(json.dumps({**good, **change}), encoding="utf-8")
            with self.assertRaises(ValueError):
                preview_import(candidate)
        candidate.write_text('{"version":1,"language":"en","language":"ru","theme":"light","update_check":"manual"}')
        with self.assertRaises(ValueError):
            preview_import(candidate)
        candidate.write_bytes(b" " * (MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            preview_import(candidate)
        candidate.write_text(json.dumps(good), encoding="utf-8-sig")
        self.assertEqual(preview_import(candidate), self.selected)
        self.assertFalse(self.target.exists())

    def test_preview_confirmation_and_no_overwrite_export(self):
        save_preferences(DEFAULTS, self.target)
        backup = self.root / "backup.json"
        export_preferences(self.selected, backup)
        with self.assertRaises(FileExistsError):
            export_preferences(DEFAULTS, backup)
        self.assertEqual(preview_import(backup), self.selected)
        preview = preview_import(backup)
        self.assertEqual(load_preferences(self.target), (DEFAULTS,None))
        with self.assertRaises(PermissionError):
            apply_import(preview, path=self.target)
        self.assertEqual(load_preferences(self.target), (DEFAULTS,None))
        apply_import(preview, confirmed=True, path=self.target)
        self.assertEqual(load_preferences(self.target), (self.selected,None))
        export_preferences(DEFAULTS, backup, overwrite=True)
        self.assertEqual(preview_import(backup), DEFAULTS)

    def test_atomic_failure_preserves_existing_file(self):
        save_preferences(DEFAULTS, self.target)
        before = self.target.read_bytes()
        with patch("network_studio.preferences.os.replace", side_effect=OSError("fixture failure")):
            with self.assertRaises(OSError):
                save_preferences(self.selected, self.target)
        self.assertEqual(self.target.read_bytes(), before)
        self.assertFalse(list(self.target.parent.glob("*.tmp")))

    def test_non_regular_paths_not_imported(self):
        with self.assertRaises(ValueError):
            preview_import(self.root)
        with self.assertRaises((ValueError, FileExistsError)):
            export_preferences(DEFAULTS, self.root, overwrite=True)


if __name__ == "__main__":
    unittest.main()
