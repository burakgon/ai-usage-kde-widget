"""Read-only access to the current user's own processes through /proc.

Used only to find a coding tool's loopback server. Other users' processes
are never inspected, and nothing read here is printed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class LocalProcess:
    pid: int
    executable_path: str

    @property
    def executable_name(self) -> str:
        return os.path.basename(self.executable_path)


@dataclass(frozen=True)
class ProcessCommandLine:
    arguments: tuple[str, ...]
    environment: tuple[str, ...] = ()

    def value(self, flag: str) -> Optional[str]:
        prefix = flag + "="
        for index, argument in enumerate(self.arguments):
            if argument == flag:
                following = index + 1
                return self.arguments[following] if following < len(self.arguments) else None
            if argument.startswith(prefix):
                return argument[len(prefix):]
        return None

    def environment_value(self, name: str) -> Optional[str]:
        prefix = name + "="
        for entry in self.environment:
            if entry.startswith(prefix):
                return entry[len(prefix):] or None
        return None


_LOOPBACK_V4 = {"0100007F", "00000000"}
_LOOPBACK_V6 = {
    "00000000000000000000000001000000",  # ::1
    "00000000000000000000000000000000",  # ::
    "0000000000000000FFFF00000100007F",  # ::ffff:127.0.0.1
}
_LISTEN = "0A"


class ProcInspector:
    def __init__(self, root: Path = Path("/proc"), uid: Optional[int] = None):
        self.root = root
        self.uid = os.getuid() if uid is None else uid

    def processes(self) -> list[LocalProcess]:
        result = []
        try:
            entries = list(os.scandir(self.root))
        except OSError:
            return []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid != self.uid:
                    continue
                path = os.readlink(os.path.join(entry.path, "exe"))
            except OSError:
                continue
            result.append(LocalProcess(int(entry.name), path.removesuffix(" (deleted)")))
        return result

    def command_line(self, pid: int) -> Optional[ProcessCommandLine]:
        base = self.root / str(pid)
        try:
            arguments = (base / "cmdline").read_bytes()
        except OSError:
            return None
        try:
            environment = (base / "environ").read_bytes()
        except OSError:
            environment = b""
        return ProcessCommandLine(_split(arguments), _split(environment))

    def children(self, pid: int) -> list[int]:
        found: list[int] = []
        task_root = self.root / str(pid) / "task"
        try:
            tasks = list(task_root.iterdir())
        except OSError:
            tasks = []
        for task in tasks:
            try:
                text = (task / "children").read_text()
            except OSError:
                continue
            found.extend(int(item) for item in text.split() if item.isdigit())
        if found:
            return list(dict.fromkeys(found))
        for process in self.processes():
            try:
                stat = (self.root / str(process.pid) / "stat").read_text()
            except OSError:
                continue
            fields = stat.rsplit(")", 1)[-1].split()
            if len(fields) > 1 and fields[1] == str(pid):
                found.append(process.pid)
        return found

    def listening_ports(self, pid: int) -> list[int]:
        """Loopback or wildcard TCP ports this process listens on."""
        inodes: set[str] = set()
        fd_root = self.root / str(pid) / "fd"
        try:
            descriptors = list(os.scandir(fd_root))
        except OSError:
            return []
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor.path)
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                inodes.add(target[8:-1])
        if not inodes:
            return []
        ports: list[int] = []
        for table, loopback in (("tcp", _LOOPBACK_V4), ("tcp6", _LOOPBACK_V6)):
            try:
                lines = (self.root / str(pid) / "net" / table).read_text().splitlines()[1:]
            except OSError:
                continue
            for port in parse_listening_ports(lines, inodes, loopback):
                if port not in ports:
                    ports.append(port)
        return ports


def parse_listening_ports(
    lines: list[str],
    inodes: set[str],
    loopback: set[str],
) -> list[int]:
    ports = []
    for line in lines:
        fields = line.split()
        if len(fields) < 10 or fields[3] != _LISTEN or fields[9] not in inodes:
            continue
        address, _, port_hex = fields[1].partition(":")
        if address.upper() not in loopback:
            continue
        try:
            port = int(port_hex, 16)
        except ValueError:
            continue
        if 0 < port < 65_536 and port not in ports:
            ports.append(port)
    return ports


def _split(data: bytes) -> tuple[str, ...]:
    return tuple(
        part.decode("utf-8", errors="replace")
        for part in data.split(b"\0")
        if part
    )
