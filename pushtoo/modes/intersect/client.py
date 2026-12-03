"""Finds a running INTERSECT and keeps a Session mirror of it in sync over OSC
(INTERSECT docs/remote-control-protocol.md).

One background thread owns the socket: it reads replies, says hello and pings, and
looks for instances again when the plugin goes away. The mode reads the session under
`lock` and is told what changed through `on_change`, from that thread.
"""

import json
import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pushtoo.modes.intersect import osc
from pushtoo.modes.intersect.session import FileEntry, Listing, Session

PREFIX = "/intersect/"
FIXED_PORTS = tuple(range(9871, 9879))  # where servers try first; for sandboxed hosts
PING_SECONDS = 1.5
TIMEOUT_SECONDS = 5.0  # no reply for this long: the instance is gone
DISCOVER_SECONDS = 2.0
CLIENT_NAME = "Pushtoo"
PROTOCOL_VERSION = 1

log = logging.getLogger(__name__)


def default_instances_dir() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "intersect" / "instances"


@dataclass(frozen=True)
class Instance:
    port: int
    instance_id: str = ""
    track: str = ""

    @property
    def label(self) -> str:
        return self.track or f"Port {self.port}"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def discover(directory: Path) -> list[Instance]:
    """Running instances from their discovery files, oldest port first."""
    found = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            info = json.loads(path.read_text())
            if int(info.get("protocolVersion", 0)) != PROTOCOL_VERSION:
                continue
            if not _alive(int(info["pid"])):
                continue
            found.append(
                Instance(int(info["port"]), str(info["instanceId"]), info.get("trackName", ""))
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(found, key=lambda i: i.port)


class IntersectClient:
    def __init__(
        self,
        on_change: Callable[[str], None],
        instances_dir: Path | None = None,
        fixed_ports: tuple[int, ...] = FIXED_PORTS,
        prefer_track: str = "",
    ) -> None:
        self.on_change = on_change
        self.instances_dir = instances_dir or default_instances_dir()
        self.fixed_ports = fixed_ports
        self.prefer_track = prefer_track
        self.lock = threading.RLock()
        self.session = Session()
        self.instances: list[Instance] = []
        self.server: Instance | None = None
        self.plugin_version = ""
        self._wanted_port: int | None = None
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_heard = 0.0
        self._last_ping = 0.0
        self._last_discover = -DISCOVER_SECONDS
        self._peaks_id = 0
        self._files_id = 0
        self._files_requests: dict[int, str] = {}  # request id -> the folder asked for
        self._files_pending: dict[int, list[FileEntry]] = {}

    # Lifecycle

    def start(self) -> None:
        if self._thread is not None:
            return
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.1)
        self._thread = threading.Thread(target=self._run, name="pushtoo-intersect", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2)
        if self.server is not None:
            self.send("bye", self.reply_port)
        if self._sock is not None:
            self._sock.close()
        self._thread = self._sock = None

    @property
    def reply_port(self) -> int:
        return self._sock.getsockname()[1] if self._sock is not None else 0

    @property
    def connected(self) -> bool:
        return self.server is not None

    def choose(self, port: int) -> None:
        """Switch to the instance on this port (from the instance picker)."""
        with self.lock:
            self._wanted_port = port
            if self.server is not None and self.server.port != port:
                self.send("bye", self.reply_port)
                self._disconnect()
            self._last_discover = -DISCOVER_SECONDS

    # Sending

    def send(self, address: str, *args) -> None:
        server, sock = self.server, self._sock
        if server is None or sock is None:
            return
        self._send_to(server.port, address, *args)

    def _send_to(self, port: int, address: str, *args) -> None:
        if self._sock is None:
            return
        try:
            self._sock.sendto(osc.encode(PREFIX + address, *args), ("127.0.0.1", port))
        except OSError as error:
            log.debug("INTERSECT send failed: %s", error)

    def request_peaks(self, start: int, end: int, width: int) -> None:
        self._peaks_id += 1
        self.send("view/peaks", self.reply_port, self._peaks_id, start, end, width)

    def request_files(self, directory: str) -> None:
        """List a folder ("" = places); the listing lands in session.listings[directory]."""
        if directory in self._files_requests.values():
            return  # already on its way
        self._files_id += 1
        self._files_requests[self._files_id] = directory
        self.send("files/list", self.reply_port, self._files_id, directory)

    # The thread

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._step()
            except Exception:  # a bug in one message must not end the connection
                log.exception("INTERSECT client error")
                time.sleep(0.1)

    def _step(self) -> None:
        self._tick(time.monotonic())
        try:
            data, (_, port) = self._sock.recvfrom(65536)
        except TimeoutError:
            return
        except OSError:
            if not self._stop.is_set():
                time.sleep(0.1)
            return
        try:
            messages = osc.decode(data)
        except Exception:  # noqa: BLE001 - a malformed packet is dropped, never fatal
            return
        for address, args in messages:
            if address.startswith(PREFIX):
                self._handle(port, address[len(PREFIX) :], args)

    def _tick(self, now: float) -> None:
        if self.server is None:
            if now - self._last_discover >= DISCOVER_SECONDS:
                self._last_discover = now
                self._say_hello()
            return
        if now - self._last_heard > TIMEOUT_SECONDS:
            log.info("INTERSECT on port %d stopped answering", self.server.port)
            with self.lock:
                self._disconnect()
            self.on_change("connection")
            return
        if now - self._last_ping >= PING_SECONDS:
            self._last_ping = now
            self.send("ping", self.reply_port)

    def _say_hello(self) -> None:
        instances = discover(self.instances_dir)
        with self.lock:
            changed = instances != self.instances
            self.instances = instances
        if changed:
            self.on_change("connection")
        if self._wanted_port is not None:
            ports = [self._wanted_port]
        elif instances:
            preferred = [i for i in instances if self.prefer_track and i.track == self.prefer_track]
            ports = [(preferred or instances)[0].port]
        else:
            ports = list(self.fixed_ports)  # nothing discovered: maybe a sandboxed host
        for port in ports:
            self._send_to(port, "hello", CLIENT_NAME, self.reply_port)

    def _disconnect(self) -> None:
        self.server = None
        self.session = Session()
        self._files_requests.clear()
        self._files_pending.clear()

    def _handle(self, port: int, address: str, args: list) -> None:
        self._last_heard = time.monotonic()
        if address == "hello/ack":
            with self.lock:
                if self.server is not None and self.server.port != port:
                    return  # a slower instance answered the fixed-port probe too
                if self._wanted_port is not None and port != self._wanted_port:
                    return
                version = args[0] if args else 0
                if version != PROTOCOL_VERSION:
                    log.warning("INTERSECT on port %d speaks protocol %s", port, version)
                    return
                first = self.server is None
                self.server = Instance(
                    port, args[1] if len(args) > 1 else "", args[3] if len(args) > 3 else ""
                )
                self.plugin_version = args[2] if len(args) > 2 else ""
            if first:
                log.info("Connected to INTERSECT %s on port %d", self.plugin_version, port)
                self.send("params/describe", self.reply_port)
            self.on_change("connection")
            return
        if self.server is None or port != self.server.port:
            return
        if address == "bye":
            with self.lock:
                self._disconnect()
            self._last_discover = -DISCOVER_SECONDS
            self.on_change("connection")
            return
        if address == "peaks" and args and args[0] != self._peaks_id:
            return  # an answer to a view we've already left
        if address in ("files/entry", "files/end"):
            self._handle_files(address, args)
            return
        with self.lock:
            changed = self.session.apply(address, args)
        if changed:
            self.on_change(changed)

    def _handle_files(self, address: str, args: list) -> None:
        if not args or args[0] not in self._files_requests:
            return
        request = args[0]
        if address == "files/entry" and len(args) >= 5:
            self._files_pending.setdefault(request, []).append(FileEntry(args[2], args[3], args[4]))
            return
        if address == "files/end" and len(args) >= 4:
            key = self._files_requests.pop(request)
            entries = tuple(self._files_pending.pop(request, []))
            with self.lock:
                self.session.listings[key] = Listing(entries, args[2], args[3])
            self.on_change("files")
