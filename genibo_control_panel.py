#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Genibo Control Panel — English GUI
Requires:
    pip install pillow
    GeniboClient.py in the same folder

Controls all six TCP channels through the supplied GeniboClient:
- Connect + authenticate (CMD 0x71 on all six channels)
- ActionPlay on MOTION (0x33 / 0x34, 19-byte payload)
- Camera On / Off on VISION (0x04 / 0x05)
"""

from __future__ import annotations

import queue
import threading
import time
from io import BytesIO
import tkinter as tk
from tkinter import ttk, messagebox

from PIL import Image, ImageTk, UnidentifiedImageError
from GeniboClient import GeniboClient

DEFAULT_IP = "192.168.1.5"
DEFAULT_LOGIN = "genibo"
DEFAULT_PASSWORD = "1234"

CHANNEL_MOTION = 3
CHANNEL_VISION = 2
CMD_AUTH = 0x71
CMD_ACTION_MASTER = 0x33
CMD_ACTION_USER = 0x34
CMD_CAMERA_ON = 0x04
CMD_CAMERA_OFF = 0x05
CMD_VIDEO_FRAME_1 = 0x04
CMD_VIDEO_FRAME_2 = 0x06
CMD_STATUS = 0xF0
FILENAME_FIELD_SIZE = 16


def make_action_payload(filename: str, sound: bool = True,
                        emoticon: bool = True, speed: int = 100) -> bytes:
    """Build the 19-byte TCP ActionPlay payload used by the C# source."""
    name = filename.strip()
    if name.lower().endswith(".act"):
        name = name[:-4]
    if not name:
        raise ValueError("Please enter an action name, for example 7.")
    try:
        encoded = name.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("Action names must use ASCII characters.") from exc
    if len(encoded) > 15:
        raise ValueError("The action name must be 15 characters or fewer.")
    if not 0 <= speed <= 255:
        raise ValueError("Speed must be between 0 and 255.")
    data = bytearray(FILENAME_FIELD_SIZE + 3)
    data[:len(encoded)] = encoded
    data[16] = 1 if sound else 0
    data[17] = 1 if emoticon else 0
    data[18] = speed & 0xFF
    return bytes(data)


class QuietGeniboClient(GeniboClient):
    """Suppress routine packet dumps; preserve auth handling and callbacks."""

    def _handle_packet(self, channel, packet):
        if packet.command == CMD_AUTH and packet.payload:
            with self.auth_lock:
                self.auth_results[channel] = packet.payload[0] != 0
                self.auth_events[channel].set()
        if self.on_packet is not None:
            self.on_packet(channel, packet)


class GeniboControlPanel:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.client = None
        self.connected = False
        self.authenticated = False
        self.camera_on = False
        self.closing = False
        self.busy = False
        self.events = queue.Queue(maxsize=5)
        self.photo = None
        self.frame_count = 0
        self.job_lock = threading.Lock()

        root.title("Genibo Control Panel")
        root.geometry("1120x720")
        root.minsize(850, 560)

        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(40, self.process_events)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        header = ttk.Label(outer, text="GENIBO CONTROL PANEL",
                           font=("Segoe UI", 18, "bold"))
        header.pack(anchor="w", pady=(0, 10))

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)

        left = ttk.Frame(body, width=330)
        left.pack(side="left", fill="y", padx=(0, 12))
        left.pack_propagate(False)

        connection = ttk.LabelFrame(left, text="Connection", padding=10)
        connection.pack(fill="x", pady=(0, 10))

        self.ip_var = tk.StringVar(value=DEFAULT_IP)
        self.login_var = tk.StringVar(value=DEFAULT_LOGIN)
        self.password_var = tk.StringVar(value=DEFAULT_PASSWORD)

        self._field(connection, "Robot IP address", self.ip_var)
        self._field(connection, "Login", self.login_var)
        self._field(connection, "Password", self.password_var, show="•")

        self.auth_button = ttk.Button(
            connection, text="Connect & Authenticate",
            command=self.authenticate
        )
        self.auth_button.pack(fill="x", pady=(8, 2))

        action = ttk.LabelFrame(left, text="Play an action", padding=10)
        action.pack(fill="x", pady=(0, 10))

        self.action_var = tk.StringVar(value="7")
        ttk.Label(action, text="Action file name (without .act)").pack(anchor="w")
        self.action_entry = ttk.Entry(action, textvariable=self.action_var)
        self.action_entry.pack(fill="x", pady=(4, 8))
        self.sound_var = tk.BooleanVar(value=True)
        self.emoticon_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(action, text="Enable sound", variable=self.sound_var).pack(anchor="w")
        ttk.Checkbutton(action, text="Enable emoticons", variable=self.emoticon_var).pack(anchor="w")
        speed_row = ttk.Frame(action)
        speed_row.pack(fill="x", pady=(7, 0))
        ttk.Label(speed_row, text="Speed (%)").pack(side="left")
        self.speed_var = tk.StringVar(value="100")
        ttk.Entry(speed_row, textvariable=self.speed_var, width=7).pack(side="right")
        self.play_button = ttk.Button(
            action, text="OK — Send action to Genibo",
            command=self.play_action, state="disabled"
        )
        self.play_button.pack(fill="x", pady=(10, 0))

        camera_controls = ttk.LabelFrame(left, text="Camera", padding=10)
        camera_controls.pack(fill="x", pady=(0, 10))
        self.camera_on_button = ttk.Button(
            camera_controls, text="Turn camera ON",
            command=self.turn_camera_on, state="disabled"
        )
        self.camera_on_button.pack(fill="x", pady=(0, 6))
        self.camera_off_button = ttk.Button(
            camera_controls, text="Turn camera OFF",
            command=self.turn_camera_off, state="disabled"
        )
        self.camera_off_button.pack(fill="x")

        status_frame = ttk.LabelFrame(left, text="Status", padding=10)
        status_frame.pack(fill="both", expand=True)
        self.status_var = tk.StringVar(value="Not connected")
        ttk.Label(status_frame, textvariable=self.status_var,
                  wraplength=280, justify="left").pack(anchor="w", fill="x")
        self.detail_var = tk.StringVar(value="Enter the robot connection details.")
        ttk.Label(status_frame, textvariable=self.detail_var,
                  wraplength=280, justify="left").pack(anchor="w", fill="x", pady=(8, 0))

        right = ttk.LabelFrame(body, text="Live camera", padding=8)
        right.pack(side="left", fill="both", expand=True)
        self.image_label = ttk.Label(
            right, text="Camera is off\n\nConnect to Genibo, then turn the camera on.",
            anchor="center", justify="center"
        )
        self.image_label.pack(fill="both", expand=True)
        self.frame_var = tk.StringVar(value="No video frames received")
        ttk.Label(right, textvariable=self.frame_var).pack(anchor="w", pady=(6, 0))

        footer = ttk.Label(
            outer,
            text="TCP connection • Action playback • Live camera",
            foreground="#666666"
        )
        footer.pack(anchor="w", pady=(8, 0))

    @staticmethod
    def _field(parent, label, variable, show=None):
        ttk.Label(parent, text=label).pack(anchor="w")
        entry = ttk.Entry(parent, textvariable=variable, show=show)
        entry.pack(fill="x", pady=(3, 7))
        return entry

    def post(self, event):
        try:
            self.events.put_nowait(event)
        except queue.Full:
            # Keep the latest camera/status event rather than blocking a reader.
            try:
                self.events.get_nowait()
            except queue.Empty:
                pass
            try:
                self.events.put_nowait(event)
            except queue.Full:
                pass

    def run_job(self, function):
        if self.busy:
            self.post(("status", "Please wait for the current operation to finish."))
            return
        self.busy = True
        threading.Thread(target=self._job_wrapper, args=(function,), daemon=True).start()

    def _job_wrapper(self, function):
        try:
            function()
        except Exception as exc:
            self.post(("error", f"{type(exc).__name__}: {exc}"))
        finally:
            self.post(("busy", False))

    def authenticate(self):
        ip = self.ip_var.get().strip()
        login = self.login_var.get()
        password = self.password_var.get()
        if not ip or not login or not password:
            messagebox.showwarning("Missing details", "Please enter the IP address, login and password.")
            return

        self.run_job(lambda: self._authenticate_worker(ip, login, password))

    def _authenticate_worker(self, ip, login, password):
        self.post(("busy", True))
        self.post(("status", f"Connecting to {ip} on TCP ports 6100–6105…"))
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
        self.client = QuietGeniboClient(ip=ip, base_port=6100, on_packet=self.on_packet)
        self.connected = False
        self.authenticated = False

        if not self.client.connect():
            self.post(("auth_failed", "Could not connect to all six TCP channels."))
            return
        self.connected = True
        self.post(("status", "Connected. Authenticating…"))
        result = self.client.auth(login=login, password=password, wait_timeout=6.0)
        if all(result.get(ch) is True for ch in range(6)):
            self.authenticated = True
            self.post(("authenticated",))
            self.post(("status", "Authentication successful on all six channels."))
            self.post(("detail", "You can now send actions and use the camera."))
        else:
            self.authenticated = False
            summary = ", ".join(
                f"{name}: {'OK' if result.get(ch) is True else 'DENIED' if result.get(ch) is False else 'NO REPLY'}"
                for ch, name in enumerate(("ROBOT", "SOUND", "VISION", "MOTION", "SENSOR", "EMOTICON"))
            )
            self.post(("auth_failed", f"Authentication was not confirmed on every channel.\n{summary}"))

    def play_action(self):
        if not self.authenticated or self.client is None:
            messagebox.showwarning("Not authenticated", "Connect and authenticate first.")
            return
        filename = self.action_var.get().strip()
        try:
            speed = int(self.speed_var.get().strip())
            payload = make_action_payload(filename, self.sound_var.get(),
                                          self.emoticon_var.get(), speed)
        except ValueError as exc:
            messagebox.showerror("Invalid action", str(exc))
            return
        self.run_job(lambda: self._play_action_worker(filename, payload))

    def _play_action_worker(self, filename, payload):
        self.post(("status", f"Sending action “{filename}”…"))
        sent = self.client.send(CHANNEL_MOTION, CMD_ACTION_MASTER, payload)
        if sent:
            self.post(("status", f"Action command for “{filename}” was sent to the MOTION channel."))
            self.post(("detail", "Local TCP send completed. This does not by itself confirm that the robot has started the action."))
        else:
            self.post(("status", "Could not send the action command."))

    def turn_camera_on(self):
        if not self.authenticated or self.client is None:
            messagebox.showwarning("Not authenticated", "Connect and authenticate first.")
            return
        self.run_job(self._camera_on_worker)

    def _camera_on_worker(self):
        self.post(("status", "Sending Camera ON (VISION 0x04)…"))
        sent = self.client.send(CHANNEL_VISION, CMD_CAMERA_ON, b"")
        if sent:
            self.camera_on = True
            self.post(("camera_state", True))
            self.post(("status", "Camera ON command sent. Waiting for video frames…"))
        else:
            self.post(("status", "Could not send Camera ON command."))

    def turn_camera_off(self):
        if not self.authenticated or self.client is None:
            return
        self.run_job(self._camera_off_worker)

    def _camera_off_worker(self):
        self.post(("status", "Sending Camera OFF (VISION 0x05)…"))
        sent = self.client.send(CHANNEL_VISION, CMD_CAMERA_OFF, b"")
        if sent:
            self.camera_on = False
            self.post(("camera_state", False))
            self.post(("status", "Camera OFF command sent."))
        else:
            self.post(("status", "Could not send Camera OFF command."))

    def on_packet(self, channel, packet):
        if channel != CHANNEL_VISION:
            return
        if packet.command == CMD_STATUS:
            payload = bytes(packet.payload)
            if len(payload) >= 2:
                code = payload[1]
                meanings = {
                    0: "Receive OK",
                    1: "Process End",
                    2: "Process OK",
                    3: "Checksum Error",
                    4: "Timeout Error",
                }
                self.post(("detail", f"Camera response: {meanings.get(code, f'status {code}')}"))
            return
        if packet.command in (CMD_VIDEO_FRAME_1, CMD_VIDEO_FRAME_2):
            payload = bytes(packet.payload)
            try:
                with Image.open(BytesIO(payload)) as source:
                    source.load()
                    frame = source.copy()
                self.frame_count += 1
                self.post(("frame", frame, self.frame_count, len(payload)))
            except (UnidentifiedImageError, OSError, ValueError):
                self.post(("detail", f"Received {len(payload)} bytes, but this packet was not a decodable image."))

    def process_events(self):
        if self.closing:
            return
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "status":
                    self.status_var.set(event[1])
                elif kind == "detail":
                    self.detail_var.set(event[1])
                elif kind == "error":
                    self.status_var.set(event[1])
                    messagebox.showerror("Genibo Control Panel", event[1])
                elif kind == "authenticated":
                    self.play_button.configure(state="normal")
                    self.camera_on_button.configure(state="normal")
                    self.camera_off_button.configure(state="normal")
                    self.auth_button.configure(text="Reconnect / Re-authenticate")
                elif kind == "auth_failed":
                    self.play_button.configure(state="disabled")
                    self.camera_on_button.configure(state="disabled")
                    self.camera_off_button.configure(state="disabled")
                    self.status_var.set(event[1])
                elif kind == "camera_state":
                    if event[1]:
                        self.image_label.configure(text="Waiting for camera image…", image="")
                        self.photo = None
                    else:
                        self.image_label.configure(text="Camera is off", image="")
                        self.photo = None
                elif kind == "frame":
                    _, image, number, byte_count = event
                    self.show_frame(image)
                    self.frame_var.set(
                        f"Frame {number}  •  {image.width} × {image.height}  •  {byte_count:,} bytes"
                    )
                elif kind == "busy":
                    self.busy = event[1]
                    state = "disabled" if self.busy else "normal"
                    self.auth_button.configure(state=state)
                    self.play_button.configure(state="normal" if self.authenticated and not self.busy else "disabled")
                    self.camera_on_button.configure(state="normal" if self.authenticated and not self.busy else "disabled")
                    self.camera_off_button.configure(state="normal" if self.authenticated and not self.busy else "disabled")
        except queue.Empty:
            pass
        self.root.after(35, self.process_events)

    def show_frame(self, image):
        width = max(120, self.image_label.winfo_width() - 12)
        height = max(120, self.image_label.winfo_height() - 12)
        display = image.copy()
        display.thumbnail((width, height), Image.Resampling.LANCZOS)
        self.photo = ImageTk.PhotoImage(display)
        self.image_label.configure(image=self.photo, text="")

    def close(self):
        if self.closing:
            return
        self.closing = True
        try:
            if self.client is not None and self.camera_on:
                self.client.send(CHANNEL_VISION, CMD_CAMERA_OFF, b"")
        except Exception:
            pass
        try:
            if self.client is not None:
                self.client.disconnect()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    GeniboControlPanel(root)
    root.mainloop()


if __name__ == "__main__":
    main()
