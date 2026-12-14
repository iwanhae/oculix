"""Docker-backed xfce-novnc desktop controller using X11 capture and xdotool."""

from __future__ import annotations

import io
import shlex
import subprocess
import time
import zlib
from dataclasses import dataclass
from typing import Protocol

from PIL import Image, ImageDraw

from oculix.actions import Action

_X11_CAPTURE_SCRIPT = r"""
import ctypes, struct, sys, zlib

x11 = ctypes.CDLL("libX11.so.6")

class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("_pad", ctypes.c_byte * 256),
    ]

class XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.POINTER(ctypes.c_ubyte)),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]

x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
x11.XDefaultRootWindow.restype = ctypes.c_ulong
x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XWindowAttributes)]
x11.XGetWindowAttributes.restype = ctypes.c_int
x11.XGetImage.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong,
    ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
    ctypes.c_ulong, ctypes.c_int,
]
x11.XGetImage.restype = ctypes.POINTER(XImage)
x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
x11.XCloseDisplay.restype = ctypes.c_int

dpy = x11.XOpenDisplay(None)
if not dpy:
    sys.stderr.write("Failed to open X display\n")
    sys.exit(1)

try:
    root = x11.XDefaultRootWindow(dpy)
    attrs = XWindowAttributes()
    if not x11.XGetWindowAttributes(dpy, root, ctypes.byref(attrs)):
        sys.stderr.write("XGetWindowAttributes failed\n")
        sys.exit(1)
    w, h = attrs.width, attrs.height
    # AllPlanes = ~0, ZPixmap = 2
    img_ptr = x11.XGetImage(dpy, root, 0, 0, w, h, 0xFFFFFFFF, 2)
    if not img_ptr:
        sys.stderr.write("XGetImage failed\n")
        sys.exit(1)
    try:
        img = img_ptr.contents
        stride = img.bytes_per_line
        raw = ctypes.string_at(img.data, stride * h)
        if stride != w * 4:
            row_bytes = w * 4
            raw = b"".join(raw[i * stride : i * stride + row_bytes] for i in range(h))
        payload = zlib.compress(raw, level=3)
        sys.stdout.buffer.write(struct.pack(">II", w, h))
        sys.stdout.buffer.write(payload)
    finally:
        destroy = getattr(x11, "XDestroyImage", None)
        if destroy is not None:
            destroy.argtypes = [ctypes.POINTER(XImage)]
            destroy(img_ptr)
finally:
    x11.XCloseDisplay(dpy)
"""


@dataclass(frozen=True)
class CapturedFrame:
    """Screenshot captured from the remote desktop."""

    width: int
    height: int
    raw_png: bytes
    annotated_png: bytes


class DesktopController(Protocol):
    """Protocol implemented by DockerDesktop and test fakes."""

    @property
    def live_view_url(self) -> str: ...

    def ensure_running(self) -> None: ...

    def reset(self) -> None: ...

    def capture(self, last_click: tuple[int, int] | None = None) -> CapturedFrame: ...

    def execute(self, action: Action) -> None: ...


def _draw_click_marker(png_bytes: bytes, x: int, y: int) -> bytes:
    """Return a copy of png_bytes with a red target marker at (x, y)."""
    image = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    draw = ImageDraw.Draw(image)
    radius = 12
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=(255, 48, 48, 255), width=3)
    draw.line((x - radius - 4, y, x + radius + 4, y), fill=(255, 48, 48, 255), width=2)
    draw.line((x, y - radius - 4, x, y + radius + 4), fill=(255, 48, 48, 255), width=2)
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


class DockerDesktop:
    """Manages an xfce-novnc Docker container and drives it via X11 + xdotool."""

    def __init__(
        self,
        container_name: str = "oculix-desktop",
        image: str = "xfce-novnc:latest",
        novnc_port: int = 6080,
        resolution: str = "1280x800",
        display: str = ":1",
        desktop_user: str = "debian",
        vnc_password: str | None = None,
    ) -> None:
        self.container_name = container_name
        self.image = image
        self.novnc_port = novnc_port
        self.resolution = resolution
        self.display = display
        self.desktop_user = desktop_user
        self.vnc_password = vnc_password

    @property
    def live_view_url(self) -> str:
        return f"http://localhost:{self.novnc_port}/vnc.html?autoconnect=true&resize=scale"

    def is_running(self) -> bool:
        proc = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", self.container_name],
            capture_output=True,
            text=True,
        )
        return proc.returncode == 0 and proc.stdout.strip() == "true"

    def ensure_running(self, timeout_sec: float = 30.0) -> None:
        if not self.is_running():
            # Clean up any exited container with the same name if present.
            subprocess.run(
                ["docker", "rm", "-f", self.container_name],
                capture_output=True,
                text=True,
            )
            cmd = [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                self.container_name,
                "-p",
                f"{self.novnc_port}:6080",
                "--shm-size=1g",
                "-e",
                f"VNC_RESOLUTION={self.resolution}",
            ]
            if self.vnc_password:
                cmd.extend(["-e", f"VNC_PASSWORD={self.vnc_password}"])
            cmd.append(self.image)
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"Failed to start container {self.container_name}: {proc.stderr.strip()}")

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    "-u",
                    self.desktop_user,
                    "-e",
                    f"DISPLAY={self.display}",
                    self.container_name,
                    "xdpyinfo",
                    "-display",
                    self.display,
                ],
                capture_output=True,
                text=True,
            )
            if probe.returncode == 0:
                # Give xfce4-panel/plank a brief moment on cold boot.
                time.sleep(1.5)
                return
            time.sleep(0.5)
        raise TimeoutError(f"X display {self.display} inside {self.container_name} did not become ready within {timeout_sec}s")

    def stop(self) -> None:
        subprocess.run(["docker", "stop", self.container_name], capture_output=True, text=True)

    def reset(self) -> None:
        if not self.is_running():
            return
        script = (
            f"pkill -u {shlex.quote(self.desktop_user)} -f 'chromium|chrome|xfce4-terminal' || true; "
            f"rm -rf /home/{shlex.quote(self.desktop_user)}/.config/chromium "
            f"/home/{shlex.quote(self.desktop_user)}/.cache/chromium "
            f"/home/{shlex.quote(self.desktop_user)}/.config/google-chrome"
        )
        subprocess.run(
            ["docker", "exec", self.container_name, "bash", "-lc", script],
            capture_output=True,
            text=True,
            check=False,
        )
        time.sleep(0.5)

    def _exec(self, *args: str, user: str | None = None) -> subprocess.CompletedProcess[bytes]:
        cmd = ["docker", "exec"]
        if user:
            cmd.extend(["-u", user])
        cmd.extend(["-e", f"DISPLAY={self.display}", self.container_name, *args])
        return subprocess.run(cmd, capture_output=True)

    def capture(self, last_click: tuple[int, int] | None = None) -> CapturedFrame:
        self.ensure_running()
        proc = self._exec("python3", "-c", _X11_CAPTURE_SCRIPT, user=self.desktop_user)
        if proc.returncode != 0 or len(proc.stdout) < 8:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"X11 capture failed: {err}")

        width = int.from_bytes(proc.stdout[:4], "big")
        height = int.from_bytes(proc.stdout[4:8], "big")
        raw = zlib.decompress(proc.stdout[8:])

        image = Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        raw_png = buf.getvalue()

        annotated_png = _draw_click_marker(raw_png, *last_click) if last_click else raw_png
        return CapturedFrame(width=width, height=height, raw_png=raw_png, annotated_png=annotated_png)

    def _xdotool(self, *args: str) -> None:
        proc = self._exec("xdotool", *args, user=self.desktop_user)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"xdotool {' '.join(args)} failed: {err}")

    def execute(self, action: Action) -> None:
        self.ensure_running()
        if action.type == "click":
            self._xdotool("mousemove", "--sync", str(action.x), str(action.y), "click", "1")
        elif action.type == "double_click":
            self._xdotool("mousemove", "--sync", str(action.x), str(action.y), "click", "--repeat", "2", "--delay", "80", "1")
        elif action.type == "right_click":
            self._xdotool("mousemove", "--sync", str(action.x), str(action.y), "click", "3")
        elif action.type == "move":
            self._xdotool("mousemove", "--sync", str(action.x), str(action.y))
        elif action.type == "drag":
            self._xdotool(
                "mousemove", "--sync", str(action.x), str(action.y),
                "mousedown", "1",
                "mousemove", "--sync", str(action.end_x), str(action.end_y),
                "mouseup", "1",
            )
        elif action.type == "scroll":
            button = "4" if action.direction == "up" else "5"
            self._xdotool(
                "mousemove", "--sync", str(action.x), str(action.y),
                "click", "--repeat", str(action.clicks), "--delay", "40", button,
            )
        elif action.type == "type":
            assert action.text is not None
            self._xdotool("type", "--delay", "12", "--clearmodifiers", "--", action.text)
        elif action.type == "key":
            assert action.combo is not None
            self._xdotool("key", "--clearmodifiers", action.combo)
        elif action.type == "open_url":
            assert action.url is not None
            launch_cmd = (
                f"nohup /usr/local/bin/google-chrome-stable {shlex.quote(action.url)} "
                f">/tmp/oculix-browser.log 2>&1 </dev/null &"
            )
            proc = self._exec("bash", "-lc", launch_cmd, user=self.desktop_user)
            if proc.returncode != 0:
                err = proc.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Failed to launch URL {action.url}: {err}")
            time.sleep(2.0)
            return
        elif action.type == "wait":
            time.sleep(action.ms / 1000.0)
            return
        elif action.type == "finish":
            return

        time.sleep(0.4)
