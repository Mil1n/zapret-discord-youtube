import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import urllib.error

from network_studio.updates import (
    CHECKSUM_NOTICE, MAX_FILE_BYTES, MAX_RELEASE_BYTES, MAX_CHANGELOG_CHARS,
    RELEASES_URL, RELEASE_PAGE, UpdateCancelled, UpdateError,
    normalize_checksum, hash_file, verify_checksum, parse_version, compare_versions,
    parse_companion_releases, fetch_companion_releases,
)


def release(tag, **extra):
    return dict(tag_name=tag, draft=False, prerelease=False,
                published_at="2026-12-28T10:00:00Z", name="Synthetic release",
                body="Fixture changes", assets=[{"browser_download_url": "https://invalid.example/file"}],
                html_url="https://invalid.example/", **extra)


class FakeResponse(io.BytesIO):
    status = 200

    def geturl(self):
        return RELEASES_URL


class UpdatesTests(unittest.TestCase):
    def test_hash_and_compare_explicit_file_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample.bin"
            data = b"synthetic fixture" * 100
            path.write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()
            progress = []
            self.assertEqual(hash_file(path, progress=lambda *event: progress.append(event)), expected)
            self.assertEqual(progress, [(0, len(data)), (len(data), len(data))])
            self.assertEqual(verify_checksum(path, expected.upper()), {"sha256": expected, "expected": expected, "matches": True})
            self.assertFalse(verify_checksum(path, "0" * 64)["matches"])
            self.assertEqual(path.read_bytes(), data)
            self.assertIn("не доказательство", CHECKSUM_NOTICE)

    def test_checksums_and_file_limits(self):
        for value in ("", "x" * 64, "sha256:" + "a" * 64, "a" * 65, None):
            with self.assertRaises(UpdateError):
                normalize_checksum(value)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "file"
            path.write_bytes(b"xx")
            with self.assertRaises(UpdateError):
                hash_file(path, max_bytes=1)
            with self.assertRaises(UpdateError):
                hash_file(path, max_bytes=MAX_FILE_BYTES + 1)
            with self.assertRaises(UpdateError):
                hash_file(root)
            with self.assertRaises(UpdateError):
                hash_file(root / "missing")
            with self.assertRaises(UpdateError):
                hash_file(root / ".." / "outside")
            empty = root / "empty"
            empty.write_bytes(b"")
            self.assertEqual(hash_file(empty, max_bytes=0), hashlib.sha256(b"").hexdigest())

    def test_file_and_parent_symlinks_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "folder"
            folder.mkdir()
            path = folder / "sample"
            path.write_bytes(b"synthetic")
            try:
                (root / "link").symlink_to(path)
                (root / "folder-link").symlink_to(folder, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not available on this platform")
            with self.assertRaises(UpdateError):
                hash_file(root / "link")
            with self.assertRaises(UpdateError):
                hash_file(root / "folder-link" / "sample")

    def test_hash_cancel_and_change_not_reported_as_verified(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample"
            path.write_bytes(b"synthetic")
            with self.assertRaises(UpdateCancelled):
                hash_file(path, cancelled=lambda: True)
            def change(done, total):
                if done == total:
                    path.write_bytes(b"modified")
            with self.assertRaises(UpdateError):
                hash_file(path, progress=change)

    def test_semver_strict_numeric_version_comparison(self):
        self.assertEqual(parse_version("network-studio-v1.2.3"), (1, 2, 3))
        self.assertEqual(compare_versions("1.2.9", "1.10.0"), -1)
        self.assertEqual(compare_versions("v2.0.0", (2, 0, 0)), 0)
        self.assertEqual(compare_versions("3.0.0", "2.9.9"), 1)
        for version in ("1.02.0", "1.2", "1.2.3-beta", "engine-v1.2.3", True, [1, True, 2]):
            with self.assertRaises(UpdateError):
                parse_version(version)

    def test_release_parser_filters_only_stable_published_companion_tags(self):
        unrelated = release("v99.0.0")
        valid = release("network-studio-v1.10.0")
        lower = release("network-studio-v1.2.0")
        draft = {**release("network-studio-v9.0.0"), "draft": True}
        prerelease = {**release("network-studio-v8.0.0"), "prerelease": True}
        malformed = release("network-studio-v01.0.0")
        no_date = {**release("network-studio-v7.0.0"), "published_at": None}
        result = parse_companion_releases([unrelated, lower, valid, draft, prerelease, malformed, no_date, valid])
        self.assertEqual([r["version"] for r in result], [(1, 10, 0), (1, 2, 0)])
        self.assertEqual(result[0]["url"], RELEASE_PAGE + valid["tag_name"])
        self.assertNotIn("assets", result[0])
        self.assertNotIn("invalid.example", json.dumps(result))
        self.assertEqual(parse_companion_releases([unrelated]), [])
        long = {**valid, "body": "x" * (MAX_CHANGELOG_CHARS + 100)}
        self.assertEqual(len(parse_companion_releases([long])[0]["notes"]), MAX_CHANGELOG_CHARS)
        with self.assertRaises(UpdateError):
            parse_companion_releases({"message": "bad"})

    def test_explicit_metadata_fetch_fixed_url_timeout_and_no_credentials(self):
        body = json.dumps([release("network-studio-v1.0.0"), release("v99.0.0")]).encode()
        opener = Mock(return_value=FakeResponse(body))
        data = fetch_companion_releases(opener=opener, timeout=5)
        self.assertEqual(len(data), 1)
        req = opener.call_args.args[0]
        self.assertEqual(req.full_url, RELEASES_URL)
        self.assertEqual(req.get_method(), "GET")
        self.assertIsNone(req.get_header("Authorization"))
        self.assertEqual(opener.call_args.kwargs, {"timeout": 5})

    def test_invalid_or_oversized_response_and_redirect_are_safe_errors(self):
        for content in (b"not json", b'{"error":"x"}', b"x" * (MAX_RELEASE_BYTES + 1)):
            with self.assertRaises(UpdateError):
                fetch_companion_releases(opener=Mock(return_value=FakeResponse(content)))
        response = FakeResponse(b"[]")
        response.geturl = lambda: "https://other.invalid/"
        with self.assertRaises(UpdateError):
            fetch_companion_releases(opener=Mock(return_value=response))
        with self.assertRaises(UpdateError):
            fetch_companion_releases(opener=Mock(side_effect=urllib.error.URLError("fixture timeout")))
        with self.assertRaises(UpdateError):
            fetch_companion_releases(opener=Mock(), timeout=99)


if __name__ == "__main__":
    unittest.main()
