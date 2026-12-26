"""
Process discovery module — auto-detect running Antigravity LanguageServer instances.

Known issues addressed:
- CSRF Token changes on every restart → extracted from process cmdline args in real-time
- Port is dynamically assigned → scanned via netstat (Win) / lsof (Mac)
- Multiple workspaces = multiple language_server instances → scan all, test each
- macOS: Electron binds Unix Domain Sockets (not TCP) → lsof -i finds nothing → hang
- CSRF token no longer in cmdline (Antigravity 2.35): read it from
  ~/.gemini/antigravity/daemon/hub_<httpPort>.json (pid/httpsPort/httpPort/csrfToken)
- HTTPS port disabled in Antigravity 2.41.2+/2.42+ (httpsPort=0, HTTP-only):
  probe both https and http schemes and carry scheme on each endpoint
  Fix: all subprocess calls have explicit timeout; Unix socket paths surfaced for future use
"""

import glob
import json
import os
import platform
import re
import subprocess
from typing import Optional

from rich.console import Console

console = Console(stderr=True)


def discover_language_servers() -> list[dict]:
    """Discover all running language_server processes.

    Returns:
        [{"pid": int, "csrf": str, "cmd": str}, ...]
    """
    system = platform.system()
    if system == "Windows":
        return _discover_windows()
    elif system == "Darwin":
        return _discover_macos()
    else:
        console.print(f"[red]Unsupported platform: {system}[/red]")
        return []


def _hub_tokens() -> dict:
    """Read CSRF tokens and ports written by Antigravity's daemon.

    Since Antigravity 2.35 the language_server cmdline no longer carries
    --csrf_token (it is passed via stdin from the host bridge instead).
    The daemon writes one file per hub instance:
    ~/.gemini/antigravity/daemon/hub_<httpPort>.json with
    {pid, httpsPort, httpPort, lsVersion, csrfToken}.
    Since Antigravity 2.41.2/2.42+, httpsPort may be 0 with only httpPort
    listening.
    Returns {pid: {"csrf": str, "https_port": int | None, "http_port": int | None}};
    files are sorted oldest-to-newest by mtime so newer live instances win
    when Windows reuses a PID from a stale hub file.
    """
    tokens = {}
    pattern = os.path.join(
        os.path.expanduser("~/.gemini/antigravity/daemon"), "hub_*.json"
    )
    files = glob.glob(pattern)
    files.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0)
    for fname in files:
        try:
            with open(fname, encoding="utf-8") as f:
                data = json.load(f)
            pid = data.get("pid")
            csrf = data.get("csrfToken")
            if pid and csrf:
                tokens[int(pid)] = {
                    "csrf": csrf,
                    "https_port": data.get("httpsPort") or None,
                    "http_port": data.get("httpPort") or None,
                }
        except Exception:
            continue
    return tokens


def _discover_windows() -> list[dict]:
    """Windows: query language_server processes via WMI."""
    servers = []
    try:
        result = subprocess.run(
            ["powershell", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'language_server*' } | "
             "Select-Object ProcessId, CommandLine | ConvertTo-Json"],
            capture_output=True, text=True, errors="replace", timeout=15
        )
        if result.returncode != 0 or not result.stdout.strip():
            return servers

        data = json.loads(result.stdout)
        if isinstance(data, dict):
            data = [data]

        for proc in data:
            cmd = proc.get("CommandLine", "")
            pid = proc.get("ProcessId")
            if not cmd:
                continue
            csrf = ""
            if m := re.search(r'--csrf_token\s+(\S+)', cmd):
                csrf = m.group(1)
            servers.append({"pid": pid, "csrf": csrf, "cmd": cmd})
    except Exception as e:
        console.print(f"[yellow]WMI query failed: {e}[/yellow]")
    # 2.35+: cmdline has no --csrf_token; fill token and ports from daemon hub files.
    hub = _hub_tokens()
    for srv in servers:
        entry = hub.get(srv["pid"])
        if entry:
            if not srv.get("csrf"):
                srv["csrf"] = entry["csrf"]
            if entry.get("https_port"):
                srv["https_port"] = entry["https_port"]
            if entry.get("http_port"):
                srv["http_port"] = entry["http_port"]
    return servers


def _discover_macos() -> list[dict]:
    """macOS: query via pgrep + ps."""
    servers = []
    try:
        result = subprocess.run(
            ["pgrep", "-f", "language_server"],
            capture_output=True, text=True, timeout=5
        )
        for pid in result.stdout.strip().split('\n'):
            if not pid.strip():
                continue
            ps_result = subprocess.run(
                ["ps", "-p", pid, "-o", "args="],
                capture_output=True, text=True, timeout=5
            )
            cmd = ps_result.stdout.strip()
            if not cmd or "language_server" not in cmd:
                continue
            csrf = ""
            if m := re.search(r'--csrf_token\s+(\S+)', cmd):
                csrf = m.group(1)
            servers.append({"pid": int(pid), "csrf": csrf, "cmd": cmd})
    except subprocess.TimeoutExpired:
        console.print("[yellow]Process discovery timed out.[/yellow]")
    except Exception as e:
        console.print(f"[yellow]Process discovery failed: {e}[/yellow]")
    return servers


def find_ports(pid: int) -> list[int]:
    """Find ports the given process is listening on."""
    if platform.system() == "Windows":
        return _find_ports_windows(pid)
    else:
        return _find_ports_macos(pid)


def _find_ports_windows(pid: int) -> list[int]:
    """Windows: scan via netstat."""
    ports = []
    pid_str = str(pid)
    try:
        # netstat outputs localized OEM text (e.g. CP936 on zh-CN Windows),
        # which raises UnicodeDecodeError under Python UTF-8 mode if decoded strictly.
        result = subprocess.run(
            ["netstat", "-ano"], capture_output=True, timeout=10
        )
        stdout = result.stdout.decode("ascii", errors="ignore")
        for line in stdout.splitlines():
            parts = line.split()
            if len(parts) >= 5 and "LISTENING" in line and parts[-1] == pid_str:
                if m := re.search(r'127\.0\.0\.1:(\d+)', line):
                    ports.append(int(m.group(1)))
    except Exception:
        pass
    return ports


def _find_ports_macos(pid: int) -> list[int]:
    """macOS: scan TCP LISTEN ports via lsof.

    Note: On macOS, Electron-based apps (like Antigravity) typically bind
    Unix Domain Sockets rather than TCP ports. If no TCP ports are found,
    callers should fall back to _find_unix_sockets_macos().
    """
    ports = []
    try:
        result = subprocess.run(
            ["lsof", "-p", str(pid), "-i", "-P", "-n"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.split('\n'):
            if "LISTEN" in line:
                if m := re.search(r':(\d+)\s+\(LISTEN\)', line):
                    ports.append(int(m.group(1)))
    except subprocess.TimeoutExpired:
        console.print(f"[yellow]lsof timed out for pid {pid}[/yellow]")
    except Exception:
        pass
    return ports


def _find_unix_sockets_macos(pid: int) -> list[str]:
    """macOS: find Unix Domain Socket paths for a process via lsof -U.

    Returns socket paths that look like Antigravity IPC endpoints.
    These are not yet used for API calls (future Phase 2 work).
    """
    sockets = []
    try:
        result = subprocess.run(
            ["lsof", "-p", str(pid), "-U"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.split('\n'):
            parts = line.split()
            if len(parts) >= 9:
                path = parts[-1]
                # Filter to plausible Antigravity / Electron IPC sockets
                if any(kw in path for kw in ("antigravity", "Antigravity", "electron", "/tmp/")):
                    sockets.append(path)
    except subprocess.TimeoutExpired:
        pass
    except Exception:
        pass
    return sockets


def detect_port_scheme(port: int, csrf: str, timeout: int = 5) -> str:
    """Probe whether a LanguageServer port speaks HTTPS or HTTP."""
    from antigravity_history.api import call_api

    for scheme in ("https", "http"):
        if call_api(
            port, csrf, "GetAllCascadeTrajectories", timeout=timeout, scheme=scheme
        ) is not None:
            return scheme
    return "https"


def find_all_endpoints(
    servers: list[dict],
    manual_port: Optional[int] = None,
    manual_token: Optional[str] = None,
) -> list[dict]:
    """Discover all available (port, csrf, pid, scheme) endpoints.

    Returns:
        [{"port": int, "csrf": str, "pid": int, "scheme": "https"|"http"}, ...]
    """
    from antigravity_history.api import call_api

    if manual_port and manual_token:
        scheme = detect_port_scheme(manual_port, manual_token)
        return [{"port": manual_port, "csrf": manual_token, "pid": 0, "scheme": scheme}]

    endpoints = []
    seen_ports = set()

    for srv in servers:
        tried_pairs: set[tuple[int, str]] = set()

        def _try_candidates(pairs: list[tuple[Optional[int], str]]) -> bool:
            for port, scheme in pairs:
                if not port or port in seen_ports or (port, scheme) in tried_pairs:
                    continue
                tried_pairs.add((port, scheme))
                result = call_api(
                    port, srv["csrf"], "GetAllCascadeTrajectories",
                    timeout=5, scheme=scheme,
                )
                if result is not None:
                    endpoints.append({
                        "port": port,
                        "csrf": srv["csrf"],
                        "pid": srv["pid"],
                        "scheme": scheme,
                    })
                    seen_ports.add(port)
                    return True
            return False

        # Probe hub-declared ports first (avoiding netstat overhead in the common case).
        hub_pairs = [
            (srv.get("https_port"), "https"),
            (srv.get("http_port"), "http"),
        ]
        if not _try_candidates(hub_pairs):
            scanned_pairs = [
                (port, scheme)
                for port in find_ports(srv["pid"])
                for scheme in ("https", "http")
            ]
            _try_candidates(scanned_pairs)

    return endpoints


def find_working_endpoint(
    servers: list[dict],
    manual_port: Optional[int] = None,
    manual_token: Optional[str] = None,
) -> tuple[Optional[int], Optional[str], Optional[int]]:
    """Compatibility wrapper: return the first available endpoint."""
    endpoints = find_all_endpoints(servers, manual_port, manual_token)
    if endpoints:
        ep = endpoints[0]
        return ep["port"], ep["csrf"], ep["pid"]
    return None, None, None
