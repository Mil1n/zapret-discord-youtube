"""One manually selected IPv4 target; bounded, foreground-requested ICMP samples.

Windows uses the native ICMP API (locale-independent). Linux uses a fixed
iputils ping command with no shell or hostname lookup. No discovery, scans,
configuration changes, target persistence or background scheduling.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import ipaddress
import math
import os
import re
import subprocess
import sys
import threading
from typing import Callable, Iterable, Literal

Status = Literal["ok", "timeout", "unreachable", "error"]
MAX_PROBES = 20
DEFAULT_TARGET = "127.0.0.1"
DEFAULT_COUNT = 10
MIN_TIMEOUT = 0.2
MAX_TIMEOUT = 3.0
MIN_INTERVAL = 0.25
MAX_INTERVAL = 5.0


@dataclass(frozen=True)
class Sample:
    index: int
    status: Status
    latency_ms: float | None = None
    detail: str = ""


@dataclass(frozen=True)
class LatencySummary:
    # Sent is the number of attempted probes, including local execution errors;
    # errors are not used in the network-loss denominator.
    sent: int
    received: int
    timeouts: int
    unreachable: int
    errors: int
    loss_percent: float | None
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    jitter_ms: float | None


def validate_target(target: str) -> str:
    """Return one normalized IPv4 literal, never a URL, hostname, or range."""
    if not isinstance(target, str) or not target.strip() or len(target) > 40:
        raise ValueError("Введите один IPv4-адрес.")
    try:
        address = ipaddress.IPv4Address(target.strip())
    except ipaddress.AddressValueError as exc:
        raise ValueError("Введите один IPv4-адрес, например 127.0.0.1. Имена, IPv6 и диапазоны не поддерживаются.") from exc
    if address.is_unspecified or address.is_multicast or address.is_reserved or int(address) == 0xffffffff:
        raise ValueError("Нельзя проверять неопределённые, групповые, зарезервированные или широковещательные адреса.")
    return str(address)


def validate_settings(count: int, interval: float, timeout: float) -> None:
    if type(count) is not int or not 1 <= count <= MAX_PROBES:
        raise ValueError("Количество проб должно быть от 1 до 20.")
    for value, lower, upper, label in (
        (interval, MIN_INTERVAL, MAX_INTERVAL, "Интервал"),
        (timeout, MIN_TIMEOUT, MAX_TIMEOUT, "Тайм-аут"),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lower <= value <= upper:
            raise ValueError(f"{label}: от {lower:g} до {upper:g} секунд.")


# Microsoft IcmpSendEcho and ICMP_ECHO_REPLY documented numeric statuses.
# https://learn.microsoft.com/en-us/windows/win32/api/icmpapi/nf-icmpapi-icmpsendecho
# https://learn.microsoft.com/en-us/windows/win32/api/ipexport/ns-ipexport-icmp_echo_reply
_WIN_TIMEOUT = 11010
_WIN_UNREACHABLE = {
    11002: "Сеть недоступна.",
    11003: "Узел недоступен.",
    11004: "Протокол недоступен.",
    11005: "Порт недоступен.",
    11013: "Истёк TTL в пути.",
    11014: "Истёк TTL при сборке пакета.",
}


def classify_windows_reply(index: int, status: int, rtt_ms: int | None = None) -> Sample:
    if status == 0 and type(rtt_ms) is int and rtt_ms >= 0:
        return Sample(index, "ok", float(rtt_ms), "Ответ ICMP.")
    if status == _WIN_TIMEOUT:
        return Sample(index, "timeout", None, "Нет ответа за отведённое время.")
    if status in _WIN_UNREACHABLE:
        return Sample(index, "unreachable", None, _WIN_UNREACHABLE[status])
    return Sample(index, "error", None, f"Ошибка ICMP API (код {status}).")


def _windows_probe(target: str, index: int, timeout: float) -> Sample:
    """IcmpSendEcho handles one IPv4 request with millisecond RTT precision."""
    try:
        # Windows supplies these system DLL functions independently of the
        # display language. No ping.exe parsing or command execution required.
        api = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)
        create = api.IcmpCreateFile
        create.argtypes = []
        create.restype = ctypes.c_void_p
        close = api.IcmpCloseHandle
        close.argtypes = [ctypes.c_void_p]
        close.restype = ctypes.c_int
        send = api.IcmpSendEcho
        send.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint16,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ]
        send.restype = ctypes.c_uint32
        handle = create()
        if handle is None or handle == ctypes.c_void_p(-1).value:
            return Sample(index, "error", None, f"Не удалось открыть ICMP API (код {ctypes.get_last_error()}).")
        try:
            address = int.from_bytes(ipaddress.IPv4Address(target).packed, sys.byteorder)
            payload = ctypes.create_string_buffer(b"MIL1N latency")
            reply = ctypes.create_string_buffer(256)
            ctypes.set_last_error(0)
            count = send(
                handle, address, ctypes.byref(payload), len(payload.raw) - 1,
                None, ctypes.byref(reply), len(reply), int(math.ceil(timeout * 1000)),
            )
            if count == 0:
                code = ctypes.get_last_error()
                # A failed call with no error code is not an ICMP success.
                return classify_windows_reply(index, code)
            # The first three DWORDs (Address, Status, RoundTripTime) are
            # identical in the documented 32/64-bit reply layouts. Ignore
            # subsequent pointer fields; no architecture-specific dereference.
            _, status, rtt = (ctypes.c_uint32 * 3).from_buffer(reply)
            return classify_windows_reply(index, int(status), int(rtt))
        finally:
            close(handle)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return Sample(index, "error", None, "Системный ICMP API недоступен.")


# With LC_ALL=C, the iputils echo line has an icmp_seq, ttl, and RTT.
# Never use the summary line or process wall time as a latency measurement.
_LINUX_ECHO = re.compile(
    r"(?m)^[^\n]*\bicmp_seq[= ]\d+[^\n]*\bttl[= ]\d+[^\n]*\btime\s*([=<])\s*(\d+(?:\.\d+)?)\s*ms\b",
    re.I,
)
_LINUX_UNREACHABLE = re.compile(r"\bDestination (?:Host|Net|Network|Port|Protocol) Unreachable\b|\bTime to live exceeded\b", re.I)
_LINUX_LOSS = re.compile(r"\b1 packets? transmitted,\s*0 (?:packets? )?received\b", re.I)


def classify_linux_result(index: int, returncode: int, stdout: str, stderr: str = "") -> Sample:
    output = stdout + "\n" + stderr
    if returncode == 0:
        match = _LINUX_ECHO.search(stdout)
        if match:
            value = float(match[2])
            if math.isfinite(value) and value >= 0:
                # A reported '<1 ms' is an upper bound, not a measured zero.
                detail = "Ответ ICMP." if match[1] == "=" else f"Ответ ICMP (<{value:g} мс; указана верхняя граница)."
                return Sample(index, "ok", value, detail)
        # Some ping implementations return success without an actual echo
        # (or print a localized/unexpected format). Do not fabricate RTT/loss.
        if _LINUX_UNREACHABLE.search(output):
            return Sample(index, "unreachable", None, "Получено сообщение ICMP о недоступности.")
        return Sample(index, "error", None, "Не удалось разобрать время ICMP-ответа.")
    if returncode == 1:
        if _LINUX_UNREACHABLE.search(output):
            return Sample(index, "unreachable", None, "Получено сообщение ICMP о недоступности.")
        if _LINUX_LOSS.search(output) and not re.search(r"local error|sendmsg|permission|operation not permitted|connect:", output, re.I):
            return Sample(index, "timeout", None, "Нет ответа за отведённое время.")
    return Sample(index, "error", None, f"Локальная ошибка ping (код {returncode}).")


def _linux_probe(target: str, index: int, timeout: float) -> Sample:
    # Ordinary single echo; no DNS, raw packets, broadcast, or custom options.
    argv = ["ping", "-4", "-n", "-c", "1", "-W", f"{timeout:g}", "--", target]
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout + 1.5, check=False, shell=False,
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
    except FileNotFoundError:
        return Sample(index, "error", None, "Утилита ping не установлена.")
    except subprocess.TimeoutExpired:
        # A hung process is not proof of packet loss.
        return Sample(index, "error", None, "Локальный процесс ping не завершился вовремя.")
    except OSError:
        return Sample(index, "error", None, "Не удалось запустить локальную утилиту ping.")
    return classify_linux_result(index, result.returncode, result.stdout, result.stderr)


def probe_once(target: str, index: int = 1, timeout: float = 1.0) -> Sample:
    """Explicit single bounded probe. No automatic fallback or target discovery."""
    target = validate_target(target)
    validate_settings(1, MIN_INTERVAL, timeout)
    if os.name == "nt":
        return _windows_probe(target, index, timeout)
    if sys.platform.startswith("linux"):
        return _linux_probe(target, index, timeout)
    return Sample(index, "error", None, "ICMP-измерения поддерживаются на Windows и Linux.")


def monitor_latency(
    target: str = DEFAULT_TARGET,
    *,
    count: int = DEFAULT_COUNT,
    interval: float = 1.0,
    timeout: float = 1.0,
    stop_event: threading.Event | None = None,
    on_sample: Callable[[Sample], None] | None = None,
) -> list[Sample]:
    """Run exactly one bounded series on the caller's worker thread.

    Stop is checked before each request and during each interval. A request
    already in progress may take up to its configured timeout (Linux process
    deadline adds 1.5 s). No new requests occur after cancellation is observed.
    """
    target = validate_target(target)
    validate_settings(count, interval, timeout)
    stop = stop_event if stop_event is not None else threading.Event()
    results: list[Sample] = []
    for index in range(1, count + 1):
        if stop.is_set():
            break
        sample = probe_once(target, index, timeout)
        results.append(sample)
        if on_sample is not None:
            on_sample(sample)
        # Repeated execution failures are not network data. End early
        # instead of repeatedly launching a missing or blocked utility.
        if sample.status == "error" or index == count or stop.wait(interval):
            break
    return results


def summarize(samples: Iterable[Sample]) -> LatencySummary:
    values: list[float] = []
    timeouts = unreachable = errors = sent = 0
    for sample in samples:
        sent += 1
        if sample.status == "ok" and sample.latency_ms is not None and math.isfinite(sample.latency_ms) and sample.latency_ms >= 0:
            values.append(sample.latency_ms)
        elif sample.status == "timeout":
            timeouts += 1
        elif sample.status == "unreachable":
            unreachable += 1
        else:
            errors += 1
    network_outcomes = len(values) + timeouts + unreachable
    loss = 100.0 * (timeouts + unreachable) / network_outcomes if network_outcomes else None
    # Mean absolute difference between consecutive successful measurements.
    jitter = sum(abs(a - b) for a, b in zip(values, values[1:])) / (len(values) - 1) if len(values) >= 2 else None
    return LatencySummary(
        sent, len(values), timeouts, unreachable, errors, loss,
        sum(values) / len(values) if values else None,
        min(values) if values else None,
        max(values) if values else None,
        jitter,
    )
