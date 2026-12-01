#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Genibo TCP client, closely matching the supplied COjw_25_Genibo.cs.

Known channels: 6100..6105. Outgoing frames always include the XOR checksum.
Incoming framing mirrors the C# Receive_* methods: ROBOT (channel 0) reads
header+payload but does not consume a checksum byte; channels 1..5 consume one.
The C# code consumes that byte but does not validate it, so validation is not
performed here either. This is source-code compatibility, not a claim that the
robot's firmware protocol has been independently captured on the wire.
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

BASE_PORT = 6100
CHANNELS = {
    0: "ROBOT",
    1: "SOUND",
    2: "VISION",
    3: "MOTION",
    4: "SENSOR",
    5: "EMOTICON",
}
CMD_AUTH = 0x71
HEADER_BYTE = 0xFF
MAX_PACKET_SIZE = 8 * 1024 * 1024


@dataclass(frozen=True)
class GeniboPacket:
    channel: int
    channel_id: int
    command: int
    payload: bytes
    checksum: Optional[int]


class GeniboClient:
    def __init__(
        self,
        ip: str,
        base_port: int = BASE_PORT,
        timeout: float = 5.0,
        max_packet_size: int = MAX_PACKET_SIZE,
        auth_encoding: str = "ascii",
        on_packet: Optional[Callable[[int, GeniboPacket], None]] = None,
    ) -> None:
        self.ip = ip
        self.base_port = base_port
        self.timeout = timeout             # connect timeout only
        self.max_packet_size = max_packet_size
        self.auth_encoding = auth_encoding
        self.on_packet = on_packet

        self.sockets: dict[int, socket.socket] = {}
        self.reader_threads: dict[int, threading.Thread] = {}
        self.send_locks = {ch: threading.Lock() for ch in CHANNELS}
        self.stop_event = threading.Event()
        self.connected = False
        self._state_lock = threading.RLock()

        self.auth_events = {ch: threading.Event() for ch in CHANNELS}
        self.auth_results: dict[int, Optional[bool]] = {
            ch: None for ch in CHANNELS
        }
        self.auth_lock = threading.Lock()

    # -------------------------- packet construction -----------------------
    @staticmethod
    def build_packet(channel: int, command: int, data: bytes = b"") -> bytes:
        """Exact outgoing layout used by C# SendData()."""
        if channel not in CHANNELS:
            raise ValueError(f"Unknown channel: {channel}")
        if not 0 <= command <= 0xFF:
            raise ValueError("command must be 0..255")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("data must be bytes-like")
        data = bytes(data)
        channel_id = (0x90 + channel) & 0xFF
        body = bytes((channel_id, command)) + struct.pack(">I", len(data)) + data
        checksum = 0
        for value in body:
            checksum ^= value
        return bytes((HEADER_BYTE,)) + body + bytes((checksum & 0x7F,))

    # ------------------------------ TCP read ------------------------------
    @staticmethod
    def recv_exact(sock: socket.socket, size: int) -> bytes:
        """Read exactly size bytes; blocking sockets avoid timeout data loss."""
        if size < 0:
            raise ValueError("negative read size")
        chunks = bytearray()
        while len(chunks) < size:
            part = sock.recv(size - len(chunks))
            if not part:
                raise ConnectionError("peer closed the TCP connection")
            chunks.extend(part)
        return bytes(chunks)

    def read_packet(self, sock: socket.socket, channel: int) -> GeniboPacket:
        """Read one packet using the framing behavior of that C# channel."""
        # C# loops until it sees 0xFF; discard bytes before the next header.
        while True:
            first = self.recv_exact(sock, 1)[0]
            if first == HEADER_BYTE:
                break

        header = self.recv_exact(sock, 6)  # ID, CMD, 4-byte length
        channel_id, command = header[0], header[1]
        payload_length = struct.unpack(">I", header[2:6])[0]
        if payload_length > self.max_packet_size:
            raise ValueError(
                f"{CHANNELS[channel]} packet length {payload_length} exceeds "
                f"limit {self.max_packet_size}; stream closed for safety"
            )

        payload = self.recv_exact(sock, payload_length)

        # Important C# distinction: Receive_Robot() does not GetByte() for
        # checksum. Receive_Sound/Vision/Motion/Sensor/Emoticon do.
        checksum: Optional[int] = None
        if channel != 0:
            checksum = self.recv_exact(sock, 1)[0]

        return GeniboPacket(channel, channel_id, command, payload, checksum)

    # ------------------------------ connect -------------------------------
    def connect(self) -> bool:
        with self._state_lock:
            if self.connected:
                return True
            self.stop_event.clear()

        try:
            # Open all six sockets first, as the C# client does.
            for channel, name in CHANNELS.items():
                port = self.base_port + channel
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(self.timeout)
                print(f"[CONNECT] {name}: {self.ip}:{port}")
                try:
                    sock.connect((self.ip, port))
                    sock.settimeout(None)  # reader can finish partial packets
                except Exception:
                    sock.close()
                    raise
                with self._state_lock:
                    self.sockets[channel] = sock

            with self._state_lock:
                self.connected = True

            for channel in CHANNELS:
                thread = threading.Thread(
                    target=self._reader_loop,
                    args=(channel,),
                    name=f"GeniboReader-{CHANNELS[channel]}",
                    daemon=True,
                )
                self.reader_threads[channel] = thread
                thread.start()

            print("[CONNECT] All six channels connected")
            return True
        except (OSError, ConnectionError, ValueError) as exc:
            print(f"[CONNECT ERROR] {exc}")
            self.disconnect()
            return False

    # -------------------------------- send ---------------------------------
    def send(self, channel: int, command: int, data: bytes = b"") -> bool:
        if channel not in CHANNELS:
            raise ValueError(f"Unknown channel: {channel}")
        with self._state_lock:
            sock = self.sockets.get(channel)
        if sock is None:
            print(f"[SEND ERROR] {CHANNELS[channel]} is not connected")
            return False

        packet = self.build_packet(channel, command, data)
        try:
            with self.send_locks[channel]:
                sock.sendall(packet)
            print(
                f"[SEND] {CHANNELS[channel]} CMD=0x{command:02X}, "
                f"DATA={len(data)} bytes"
            )
            return True
        except OSError as exc:
            print(f"[SEND ERROR] {CHANNELS[channel]}: {exc}")
            return False

    # ---------------------------- authorization ---------------------------
    def _encode_auth_field(self, value: str) -> bytes:
        # C# allocates 21 zero bytes and copies at most 21 encoded bytes.
        raw = value.encode(self.auth_encoding)
        return raw[:21].ljust(21, b"\x00")

    def auth(
        self,
        login: str = "genibo",
        password: str = "1234",
        wait_timeout: float = 5.0,
    ) -> dict[int, Optional[bool]]:
        if not self.connected:
            print("[AUTH] Connect first")
            return self.auth_results.copy()
        if wait_timeout < 0:
            raise ValueError("wait_timeout cannot be negative")

        payload = self._encode_auth_field(login) + self._encode_auth_field(password)
        with self.auth_lock:
            for channel in CHANNELS:
                self.auth_results[channel] = None
                self.auth_events[channel].clear()

        print("[AUTH] Sending CMD 0x71 on all six channels")
        for channel in CHANNELS:
            if not self.send(channel, CMD_AUTH, payload):
                print(f"[AUTH] Send failed on {CHANNELS[channel]}")

        # Same shared deadline behavior as H.txt, avoiding six full waits.
        deadline = time.monotonic() + wait_timeout
        for channel in CHANNELS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.auth_events[channel].wait(remaining)

        with self.auth_lock:
            results = self.auth_results.copy()
        print("[AUTH] Results:")
        for channel, name in CHANNELS.items():
            value = results[channel]
            label = "OK" if value is True else "DENIED" if value is False else "NO RESPONSE"
            print(f"  {name}: {label}")
        return results

    # ----------------------------- dispatch -------------------------------
    def _reader_loop(self, channel: int) -> None:
        name = CHANNELS[channel]
        sock = self.sockets[channel]
        print(f"[READER] {name} started")
        while not self.stop_event.is_set():
            try:
                packet = self.read_packet(sock, channel)
                expected_id = (0x90 + channel) & 0xFF
                if packet.channel_id != expected_id:
                    # Log but don't discard: C# handlers do not reject IDs.
                    print(
                        f"[{name}] ID 0x{packet.channel_id:02X}; "
                        f"expected 0x{expected_id:02X}"
                    )
                self._handle_packet(channel, packet)
            except (OSError, ConnectionError) as exc:
                if not self.stop_event.is_set():
                    print(f"[READER ERROR] {name}: {exc}")
                break
            except (ValueError, struct.error) as exc:
                print(f"[PACKET ERROR] {name}: {exc}; stopping this reader")
                break
            except Exception as exc:
                print(f"[HANDLER ERROR] {name}: {exc}")
        print(f"[READER] {name} stopped")

    def _handle_packet(self, channel: int, packet: GeniboPacket) -> None:
        name = CHANNELS[channel]
        checksum_text = (
            f", RX_CHECKSUM=0x{packet.checksum:02X}"
            if packet.checksum is not None else ", RX_CHECKSUM=not-read-by-C#"
        )
        print(
            f"[RECV] {name} CMD=0x{packet.command:02X}, "
            f"DATA={len(packet.payload)} bytes{checksum_text}"
        )

        if packet.command == CMD_AUTH:
            if not packet.payload:
                print(f"[AUTH] Empty response from {name}")
                return
            # Matches C# case 0x71: first payload byte 0 => false, nonzero => OK.
            result = packet.payload[0] != 0
            with self.auth_lock:
                self.auth_results[channel] = result
                self.auth_events[channel].set()
            print(f"[AUTH] {name}: {'OK' if result else 'DENIED'}")

        if self.on_packet is not None:
            self.on_packet(channel, packet)

    # ----------------------------- disconnect -----------------------------
    def disconnect(self) -> None:
        print("[DISCONNECT] Closing sockets")
        self.stop_event.set()
        with self._state_lock:
            sockets = list(self.sockets.items())
            self.sockets.clear()
            self.connected = False

        # shutdown() wakes threads blocked in recv().
        for _channel, sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        current = threading.current_thread()
        for thread in list(self.reader_threads.values()):
            if thread is not current and thread.is_alive():
                thread.join(timeout=2.0)
        self.reader_threads.clear()
        print("[DISCONNECT] Done")

    def __enter__(self) -> "GeniboClient":
        if not self.connect():
            raise ConnectionError("Could not connect to all Genibo channels")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.disconnect()


if __name__ == "__main__":
    ROBOT_IP = "192.168.1.100"  # Replace with the robot's actual IP.

    robot = GeniboClient(ip=ROBOT_IP, base_port=6100)
    try:
        if robot.connect():
            robot.auth(login="genibo", password="1234", wait_timeout=5.0)
            print("Client is running. Press Ctrl+C to disconnect.")
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        robot.disconnect()
