"""Network Studio's generic, opt-in version and file integrity utilities.

No startup network calls, downloads, installer, subprocess or legacy engine interaction.
A SHA-256 match confirms bytes against the supplied checksum, not publisher identity.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
from datetime import datetime
import urllib.error
import urllib.request

MAX_FILE_BYTES = 1024 * 1024 * 1024
MAX_RELEASE_BYTES = 1024 * 1024
MAX_RELEASE_ITEMS = 30
MAX_CHANGELOG_CHARS = 6000
MAX_DISPLAY_RELEASES = 10
RELEASES_URL = "https://api.github.com/repos/Mil1n/zapret-discord-youtube/releases?per_page=30"
RELEASE_PAGE = "https://github.com/Mil1n/zapret-discord-youtube/releases/tag/"
CHECKSUM_NOTICE = (
    "SHA-256 совпадает только с введённой контрольной суммой. "
    "Это не доказательство подлинности издателя или безопасности файла."
)
_VERSION = r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
_TAG = re.compile(r"network-studio-v" + _VERSION + r"\Z")
_LOCAL = re.compile(r"(?:network-studio-v|v)?" + _VERSION + r"\Z")
_HASH = re.compile(r"[0-9a-fA-F]{64}\Z")
_CHUNK_BYTES = 1024 * 1024


class UpdateError(ValueError):
    """Invalid checksum, release metadata or unsupported file input."""


class UpdateCancelled(UpdateError):
    """Hash operation cancelled before completion."""


def normalize_checksum(value: str) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value.strip()):
        raise UpdateError("Введите доверенную контрольную сумму SHA-256: ровно 64 шестнадцатеричных символа.")
    return value.strip().lower()


def parse_version(value) -> tuple[int, int, int]:
    if isinstance(value, (tuple, list)):
        if len(value) != 3 or any(type(v) is not int or v < 0 or v > 999999999 for v in value):
            raise UpdateError("Некорректная версия Network Studio.")
        return tuple(value)
    if not isinstance(value, str):
        raise UpdateError("Некорректная версия Network Studio.")
    match = _LOCAL.fullmatch(value.strip())
    if not match:
        raise UpdateError("Некорректная версия Network Studio.")
    return tuple(int(part) for part in match.groups())


def compare_versions(local, remote) -> int:
    left, right = parse_version(local), parse_version(remote)
    return (left > right) - (left < right)


def _clean_text(value, bound: int) -> str:
    if not isinstance(value, str):
        return ""
    # No hyperlink parsing or markup interpretation by this utility.
    prefix = value[:bound]
    prefix = prefix.replace("\r\n", "\n").replace("\r", "\n")
    prefix = "".join(c if c in ("\n", "\t") or unicodedata.category(c) not in ("Cc", "Cf", "Cs") else " " for c in prefix)
    return prefix.strip()


def parse_companion_releases(raw) -> list[dict]:
    """Accept only published stable companion tags, ignore unrelated releases.

    GitHub's list endpoint may include metadata of other project releases;
    this parser does not inspect their body, release assets, URLs or content.
    """
    if not isinstance(raw, list) or len(raw) > MAX_RELEASE_ITEMS:
        raise UpdateError("Некорректный ответ центра версий.")
    releases = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        tag = item.get("tag_name")
        match = _TAG.fullmatch(tag) if isinstance(tag, str) and len(tag) <= 64 else None
        if not match or item.get("draft") is not False or item.get("prerelease") is not False:
            continue
        published = item.get("published_at")
        if not isinstance(published, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", published):
            continue
        try:
            datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            continue
        if tag in seen:
            continue
        seen.add(tag)
        version = tuple(int(part) for part in match.groups())
        releases.append({
            "tag": tag,
            "version": version,
            "name": _clean_text(item.get("name"), 160) or tag,
            "published_at": published,
            "notes": _clean_text(item.get("body"), MAX_CHANGELOG_CHARS),
            # Construct fixed project/tag URL instead of trusting arbitrary release URLs.
            "url": RELEASE_PAGE + tag,
        })
    releases.sort(key=lambda item: item["version"], reverse=True)
    return releases[:MAX_DISPLAY_RELEASES]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise UpdateError("Сервер перенаправил запрос центра версий; переход отменён.")


def fetch_companion_releases(*, opener=None, timeout: float = 8) -> list[dict]:
    """Explicit, one-shot public metadata query. No credentials or release assets.

    A single page of up to 30 releases is examined; only exact stable
    network-studio-vX.Y.Z tags are returned. This is not a full release archive.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 12:
        raise UpdateError("Некорректный лимит ожидания.")
    request = urllib.request.Request(
        RELEASES_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "MIL1N-Network-Studio",
        },
        method="GET",
    )
    if opener is None:
        opener = urllib.request.build_opener(_NoRedirect()).open
    try:
        with opener(request, timeout=timeout) as response:
            if hasattr(response, "geturl") and response.geturl() != RELEASES_URL:
                raise UpdateError("Неожиданный адрес ответа центра версий.")
            status = getattr(response, "status", 200)
            if status != 200:
                raise UpdateError("GitHub не вернул данные о релизах.")
            # HTTPResponse.read1 permits deadline checks even for slow streams.
            deadline = time.monotonic() + timeout
            chunks = bytearray()
            read = getattr(response, "read1", None) or response.read
            while True:
                if time.monotonic() > deadline:
                    raise UpdateError("Истекло время ожидания центра версий.")
                chunk = read(min(65536, MAX_RELEASE_BYTES + 1 - len(chunks)))
                if not isinstance(chunk, bytes):
                    raise UpdateError("Некорректный ответ центра версий.")
                if not chunk:
                    break
                chunks.extend(chunk)
                if len(chunks) > MAX_RELEASE_BYTES:
                    raise UpdateError("Ответ центра версий превышает допустимый размер.")
            body = bytes(chunks)
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise UpdateError("Некорректный ответ центра версий.") from exc
        return parse_companion_releases(data)
    except UpdateError:
        raise
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise UpdateError("Не удалось получить версии Network Studio. Проверка файлов работает локально.") from exc


def _check_plain(st):
    # A Windows junction, symbolic link or any other reparse point is rejected.
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise UpdateError("Символические ссылки и точки повторной обработки не поддерживаются.")
    return st


def _selected_path(path) -> Path:
    try:
        p = Path(path)
    except (TypeError, ValueError) as exc:
        raise UpdateError("Выберите локальный файл.") from exc
    if not p.name or ".." in p.parts or ":" in p.name:
        raise UpdateError("Выберите обычный локальный файл.")
    p = p.absolute()
    if str(p).startswith(("\\\\", "//")):
        raise UpdateError("Сетевые пути и специальные устройства не поддерживаются.")
    if os.name == "nt":
        # Mapped SMB drives also count as network paths, not local files.
        import ctypes
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(p.anchor))
        if drive_type == 4:
            raise UpdateError("Сетевые диски не поддерживаются.")
    for parent in reversed(p.parents):
        if not stat.S_ISDIR(_check_plain(parent.lstat()).st_mode):
            raise UpdateError("Путь к файлу содержит недопустимый каталог.")
    return p


def _same(before, after):
    return (
        os.path.samestat(before, after)
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_ctime_ns == after.st_ctime_ns
    )


def _cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise UpdateCancelled("Проверка отменена.")


def hash_file(path, *, max_bytes: int = MAX_FILE_BYTES, progress=None, cancelled=None) -> str:
    """SHA-256 of exactly one explicitly selected regular local file.

    POSIX uses anchored no-follow traversal; Windows checks all path components
    and opened file identity, avoiding reparse points. Use stable local folders,
    not locations under concurrent modification by an untrusted process.
    progress(done_bytes,total_bytes) optionally reports reading progress.
    """
    if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_FILE_BYTES:
        raise UpdateError("Некорректный лимит размера файла.")
    _cancelled(cancelled)
    parent_fd = None
    try:
        path = _selected_path(path)
        # POSIX descriptor traversal prevents link substitution in parent path.
        use_dirfd = os.open in getattr(os, "supports_dir_fd", set()) and hasattr(os, "O_NOFOLLOW")
        if use_dirfd:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
            parent_fd = os.open(path.anchor, flags)
            for part in path.parts[1:-1]:
                next_fd = os.open(part, flags, dir_fd=parent_fd)
                os.close(parent_fd)
                parent_fd = next_fd
            before = _check_plain(os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False))
        else:
            before = _check_plain(path.lstat())
        if not stat.S_ISREG(before.st_mode):
            raise UpdateError("Проверяются только обычные файлы.")
        if before.st_size > max_bytes:
            raise UpdateError("Файл превышает лимит размера для проверки SHA-256.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path.name, flags, dir_fd=parent_fd) if parent_fd is not None else os.open(path, flags)
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(fd, "rb") as file:
            opened = _check_plain(os.fstat(file.fileno()))
            if not stat.S_ISREG(opened.st_mode) or not _same(before, opened):
                raise UpdateError("Файл изменился перед открытием.")
            if progress is not None:
                progress(0, opened.st_size)
            while True:
                _cancelled(cancelled)
                chunk = file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes or size > opened.st_size:
                    raise UpdateError("Файл изменился или превысил лимит во время проверки.")
                digest.update(chunk)
                if progress is not None:
                    progress(size, opened.st_size)
            _cancelled(cancelled)
            after = _check_plain(os.fstat(file.fileno()))
            if parent_fd is not None:
                current = _check_plain(os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False))
            else:
                _selected_path(path)
                current = _check_plain(path.lstat())
            if size != opened.st_size or not _same(opened, after) or not _same(opened, current):
                raise UpdateError("Файл изменился во время проверки; контрольная сумма не подтверждена.")
        return digest.hexdigest()
    except UpdateError:
        raise
    except (OSError, ValueError) as exc:
        # Avoid exposing absolute local paths in UI error strings.
        raise UpdateError("Не удалось прочитать выбранный локальный файл.") from exc
    finally:
        if parent_fd is not None:
            os.close(parent_fd)


def verify_checksum(path, expected: str, **kwargs) -> dict:
    expected = normalize_checksum(expected)
    actual = hash_file(path, **kwargs)
    return {"sha256": actual, "expected": expected, "matches": hmac.compare_digest(actual, expected)}
