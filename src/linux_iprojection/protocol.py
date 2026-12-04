"""
linux-iprojection: ESC/VP.net client.
Part of the iProjection (Unofficial) project by John Varghese (J0X)
https://github.com/John-Varghese-EH

Epson business/education projectors expose a TCP control service on port
3629 ("ESC/VP.net"). Before any command can be sent, the client must
complete a fixed 16-byte handshake; after that, ESC/VP21 text commands are
sent terminated by CR, and the projector replies terminated by CR + a ':'
prompt character.

Reference: Epson "ESC/VP.net Software Development Manual" section 5.4.1,
and the public ESC/VP21 command guides (PWR, SOURCE, MUTE, LAMP, etc).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from enum import Enum

log = logging.getLogger(__name__)

ESCVP_PORT = 3629
HANDSHAKE = b"ESC/VP.net\x10\x03\x00\x00\x00\x00"
HANDSHAKE_REPLY = b"ESC/VP.net\x10\x03\x00\x00\x20\x00"
CONNECT_STATUS_OK = 0x20
CONNECT_REJECTION_REASONS: dict[int, str] = {
    0x40: "Bad Request",
    0x41: "Unauthorized (password required)",
    0x43: "Forbidden (invalid password)",
    0x45: "Request not allowed",
    0x53: "Service Unavailable (projector busy)",
    0x55: "Protocol Version Not Supported",
}
CMD_TERMINATOR = b"\r"
PROMPT = b":"
CONNECT_TIMEOUT = 5.0
COMMAND_TIMEOUT = 5.0
MAX_RETRIES = 3


class ProjectorError(Exception):
    """Raised for handshake failures, timeouts, or ERR responses."""


class ProjectorAuthRequiredError(ProjectorError):
    """Raised when projector requires a password or 4-digit connection keyword."""

    def __init__(self, message: str, host: str = ""):
        super().__init__(message)
        self.host = host


class ProjectorRejectedError(ProjectorError):
    """Raised when a reachable projector explicitly rejects the CONNECT request."""

    def __init__(self, message: str, status_code: int, reason: str = "", retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason
        self.retryable = retryable


class ProjectorUnreachableError(ProjectorError):
    """Raised when connection retries are exhausted."""


class Power(str, Enum):
    ON = "01"
    OFF = "00"
    WARMUP = "02"
    COOLDOWN = "03"
    STANDBY = "04"
    ABNORMAL_STANDBY = "05"


# Common input source codes. Not every projector model supports every
# source - query `SOURCE?` / consult the model's ESC/VP21 guide to confirm.
class Source(str, Enum):
    VGA1 = "10"  # Computer 1/VGA (Analog)
    COMPUTER1 = "11"  # Computer 1 (Digital/RGB)
    VGA2 = "20"  # Computer 2/VGA (Analog)
    COMPUTER2 = "21"  # Computer 2 (Digital/RGB)
    HDMI1 = "30"  # HDMI 1
    VIDEO = "41"  # Video/Composite
    S_VIDEO = "42"  # S-Video
    USB = "52"  # USB Display
    LAN = "53"  # LAN/Network
    WIRELESS_HDMI = "56"  # Wireless HDMI (e.g. EB-1430Wi)
    HDMI2 = "A0"  # HDMI 2
    HDBASET = "80"  # HDBaseT (commercial models)
    IPROJECTION_1 = "F1"  # iProjection virtual source 1
    IPROJECTION_2 = "F2"  # iProjection virtual source 2


class ColorMode(str, Enum):
    SRGB = "01"
    PRESENTATION = "04"
    THEATRE = "05"
    DYNAMIC = "06"
    BLACKBOARD = "0B"
    WHITEBOARD = "0C"


class AspectRatio(str, Enum):
    AUTO = "00"
    NORMAL = "20"
    WIDE = "30"
    FULL = "40"
    ZOOM = "50"


class LuminanceMode(str, Enum):
    NORMAL = "00"
    ECO = "01"


class ColorTemp(str, Enum):
    HIGH = "00"
    MEDIUM = "01"
    LOW = "02"


class KeystoneAxis(str, Enum):
    HORIZONTAL = "H"
    VERTICAL = "V"


class ErrorCategory(str, Enum):
    FAN = "fan"
    LAMP = "lamp"
    TEMP = "temp"
    FILTER = "filter"
    COVER = "cover"
    OTHER = "other"


class RemoteKey(str, Enum):
    """Remote control key simulation codes for the KEY command.
    
    Discovered from Epson ESC/VP21 remote control protocol.
    Usage: client.send_key(RemoteKey.MENU)
    """
    POWER = "01"
    MENU = "35"
    ENTER = "36"
    ESCAPE = "37"
    UP = "58"
    DOWN = "59"
    LEFT = "5A"
    RIGHT = "5B"
    PAGE_UP = "45"
    PAGE_DOWN = "46"
    A_V_MUTE = "47"
    FREEZE = "44"
    VOLUME_UP = "56"
    VOLUME_DOWN = "57"
    HOME = "48"
    SOURCE_SEARCH = "49"
    AUTO = "4A"
    ASPECT = "4B"
    COLOR_MODE = "4C"
    HELP = "50"
    SPLIT = "4F"
    USER1 = "52"
    USER2 = "53"
    NUM_0 = "60"
    NUM_1 = "61"
    NUM_2 = "62"
    NUM_3 = "63"
    NUM_4 = "64"
    NUM_5 = "65"
    NUM_6 = "66"
    NUM_7 = "67"
    NUM_8 = "68"
    NUM_9 = "69"


@dataclass
class ProjectorStatus:
    power: str | None = None
    source: str | None = None
    muted: bool | None = None
    lamp_hours: int | None = None
    error: str | None = None
    brightness: int | None = None
    contrast: int | None = None
    sharpness: int | None = None
    color_temp: str | None = None
    filter_hours: int | None = None
    projector_name: str | None = None
    signal_present: bool | None = None
    freeze: bool | None = None
    tint: int | None = None
    hreverse: bool | None = None
    vreverse: bool | None = None
    errors_decoded: dict | None = None
    color_mode: str | None = None
    aspect: str | None = None
    luminance: str | None = None
    volume: int | None = None

    @property
    def errors(self) -> str | None:
        return self.error

    @errors.setter
    def errors(self, val: str | None) -> None:
        self.error = val


class EscVpNetClient:
    """One connection per session. ESC/VP.net does not stay usefully
    open across long idle periods on all firmwares, so callers typically
    open, run one or a few commands, and close - see `run_command` for a
    convenience one-shot helper.
    """

    def __init__(self, host: str, port: int = ESCVP_PORT, password: str = ""):
        self.host = host
        self.port = port
        self.password = password
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._keepalive_task: asyncio.Task | None = None
        self._lock: asyncio.Lock | None = None
        self._connect_lock: asyncio.Lock | None = None
        self._unread_buffer: bytearray = bytearray()
        self._connected = False

    @property
    def lock(self) -> asyncio.Lock:
        """Lazily initialize asyncio.Lock to avoid event-loop binding issues."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    @property
    def _conn_lock(self) -> asyncio.Lock:
        """Lazily initialize connection serialization lock."""
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        return self._connect_lock

    @property
    def connected(self) -> bool:
        """True if the client has an active connection to the projector."""
        return self._connected and self._writer is not None

    async def _close_writer(self, writer: asyncio.StreamWriter) -> None:
        """Close a specific attempt's StreamWriter without touching shared state."""
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    @staticmethod
    def _build_connect_packet(password: str = "") -> bytes:
        """Build a 16-byte CONNECT request, or 34-byte request with Password header (section 5.6.3)."""
        if not password:
            return HANDSHAKE
        pwd_bytes = password.encode("ascii", errors="ignore")[:16].ljust(16, b"\x00")
        return HANDSHAKE[:-1] + b"\x01\x01\x01" + pwd_bytes

    def _validate_connect_reply(self, reply: bytes) -> None:
        """Validate the 16-byte CONNECT response, distinguishing rejections from malformed data."""
        # CONNECT replies use status 0x20 (OK), not the request's 0x00 (section 5.6.3).
        if reply == HANDSHAKE_REPLY:
            return

        # Structurally valid CONNECT header (protocol v1.0, type 0x03, seq 0x0000, headers 0x00)
        if len(reply) == len(HANDSHAKE) and reply[:14] == HANDSHAKE[:14] and reply[15] == 0x00:
            status = reply[14]
            reason = CONNECT_REJECTION_REASONS.get(status)
            if status in (0x41, 0x43):
                err = ProjectorAuthRequiredError(
                    f"Projector at {self.host} rejected CONNECT (0x{status:02x}: {reason})",
                    host=self.host,
                )
                err.status_code = status  # type: ignore[attr-defined]
                raise err
            if reason is not None:
                raise ProjectorRejectedError(
                    f"Projector at {self.host} rejected CONNECT (0x{status:02x}: {reason})",
                    status_code=status,
                    reason=reason,
                    retryable=(status == 0x53),
                )

        raise ProjectorError(f"Unexpected handshake reply from {self.host}: {reply!r}")

    async def _attempt_connect(self, use_password_header: bool = False) -> None:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=CONNECT_TIMEOUT,
            )
        except (OSError, asyncio.TimeoutError) as e:
            raise ProjectorError(f"Could not reach {self.host}:{self.port}: {e}") from e

        unread = bytearray()
        retry_with_password = False
        try:
            packet = self._build_connect_packet(self.password if use_password_header else "")
            try:
                writer.write(packet)
                await writer.drain()
                reply = await asyncio.wait_for(
                    reader.readexactly(len(HANDSHAKE)), timeout=CONNECT_TIMEOUT
                )
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError) as e:
                raise ProjectorError(f"Handshake with {self.host} failed: {e}") from e

            try:
                self._validate_connect_reply(reply)
            except ProjectorAuthRequiredError as auth_err:
                if (
                    not use_password_header
                    and self.password
                    and getattr(auth_err, "status_code", None) == 0x41
                ):
                    retry_with_password = True
                else:
                    raise

            if not retry_with_password:
                log.debug("Connected and handshook with %s:%s", self.host, self.port)

                # Handle password authentication if the projector uses ESCA salt challenge.
                # Some projectors send "ESCA" + 16-byte random salt after 0x20 OK;
                # we respond with MD5(salt + password).
                try:
                    challenge = await asyncio.wait_for(reader.read(20), timeout=0.8)
                    if challenge and len(challenge) >= 20 and challenge[:4] == b"ESCA":
                        if not self.password:
                            raise ProjectorAuthRequiredError(
                                f"Projector at {self.host} requires a password or connection keyword.",
                                host=self.host,
                            )
                        salt = challenge[4:20]
                        digest = hashlib.md5(salt + self.password.encode("utf-8")).hexdigest()
                        writer.write(digest.encode("ascii"))
                        await writer.drain()
                        log.debug("ESC/VP.net password authentication sent to %s", self.host)
                    elif challenge:
                        # Not a password challenge - buffer the bytes (e.g. prompt b":") for the first command
                        unread.extend(challenge)
                        log.debug("Buffered non-challenge bytes after handshake from %s: %r", self.host, challenge)
                except asyncio.TimeoutError:
                    log.debug("No password challenge from %s (auth not required)", self.host)
                except (OSError, asyncio.IncompleteReadError) as e:
                    raise ProjectorError(f"Authentication handshake with {self.host} failed: {e}") from e
        except BaseException:
            await self._close_writer(writer)
            raise

        if retry_with_password:
            await self._close_writer(writer)
            await self._attempt_connect(use_password_header=True)
            return

        self._reader = reader
        self._writer = writer
        self._unread_buffer = unread
        self._connected = True

    async def connect(self) -> None:
        async with self._conn_lock:
            if self.connected:
                return
            retries = 0
            delay = 0.5
            while retries < MAX_RETRIES:
                try:
                    await self._attempt_connect()
                    return
                except ProjectorAuthRequiredError:
                    raise
                except ProjectorRejectedError as e:
                    if not e.retryable:
                        raise
                    retries += 1
                    if retries == MAX_RETRIES:
                        raise
                    log.warning(f"Connection attempt {retries} rejected: {e}. Retrying in {delay}s...")
                    await asyncio.sleep(delay)
                    delay *= 3.0  # 0.5, 1.5, 4.5
                except ProjectorError as e:
                    retries += 1
                    if retries == MAX_RETRIES:
                        self._connected = False
                        raise ProjectorUnreachableError(
                            f"Failed to connect after {MAX_RETRIES} attempts: {e}"
                        ) from e
                    log.warning(f"Connection attempt {retries} failed: {e}. Retrying in {delay}s...")
                    await asyncio.sleep(delay)
                    delay *= 3.0  # 0.5, 1.5, 4.5

    async def _keepalive_loop(self):
        try:
            while True:
                await asyncio.sleep(10)
                if self._writer is not None:
                    # Send PWR? to keep the connection alive (per protocol notes)
                    async with self.lock:
                        self._writer.write(b"PWR?" + CMD_TERMINATOR)
                        await self._writer.drain()
                        await self._read_until_prompt()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.debug(f"Keepalive failed: {e}")
            self._connected = False
            writer = self._writer
            self._writer = None
            self._reader = None
            if writer is not None:
                await self._close_writer(writer)

    def start_keepalive(self):
        if self._keepalive_task is None:
            self._keepalive_task = asyncio.create_task(self._keepalive_loop())

    def stop_keepalive(self):
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            self._keepalive_task = None

    async def close(self) -> None:
        self.stop_keepalive()
        self._connected = False
        self._unread_buffer.clear()
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except OSError:
                pass
        self._reader = self._writer = None

    async def disconnect(self) -> None:
        """Alias for close() to provide consistent API across clients."""
        await self.close()

    async def __aenter__(self) -> "EscVpNetClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def _read_until_prompt(self) -> bytes:
        """Read projector response until the ':' prompt character.

        Handles firmware quirks where some models send ``\\r:`` instead of
        ``\\r\\n:`` after the response payload, and checks the unread buffer first.
        """
        assert self._reader is not None
        while PROMPT not in self._unread_buffer:
            try:
                chunk = await asyncio.wait_for(self._reader.read(1024), timeout=COMMAND_TIMEOUT)
            except asyncio.TimeoutError as e:
                self._connected = False
                raise ProjectorError(f"Timed out waiting for reply from {self.host}") from e
            except (OSError, asyncio.IncompleteReadError) as e:
                self._connected = False
                raise ProjectorError(f"Connection closed by {self.host}: {e}") from e

            if not chunk:
                self._connected = False
                raise ProjectorError(f"Connection closed by {self.host}")

            self._unread_buffer.extend(chunk)

        idx = self._unread_buffer.index(PROMPT)
        data = bytes(self._unread_buffer[:idx])
        del self._unread_buffer[: idx + len(PROMPT)]

        if log.isEnabledFor(logging.DEBUG):
            hex_str = " ".join(f"{b:02x}" for b in data)
            log.debug("RX Hex [%s:%d]: %s", self.host, self.port, hex_str)
        return data.strip(b"\r\n")

    async def send(self, command: str) -> str:
        """Send a raw ESC/VP21 command (without the trailing CR) and
        return the projector's decoded text reply, e.g. send("PWR?") -> "PWR=01".
        """
        if self._writer is None:
            raise ProjectorError("Not connected - use `async with EscVpNetClient(...)`")
        async with self.lock:
            # Clear any leftover prompt/bytes from greeting or previous commands
            self._unread_buffer.clear()
            payload = command.encode("ascii") + CMD_TERMINATOR
            if log.isEnabledFor(logging.DEBUG):
                hex_str = " ".join(f"{b:02x}" for b in payload)
                log.debug("TX Hex [%s:%d]: %s ('%s')", self.host, self.port, hex_str, command)
            try:
                self._writer.write(payload)
                await self._writer.drain()
                reply = await self._read_until_prompt()
            except (OSError, asyncio.IncompleteReadError) as e:
                self._connected = False
                raise ProjectorError(f"Connection error while sending '{command}': {e}") from e

        text = reply.decode("ascii", errors="replace").strip()
        if text.startswith("ERR"):
            raise ProjectorError(f"Projector rejected '{command}': {text}")
        return text

    # Convenience wrappers

    async def power_on(self) -> None:
        await self.send("PWR ON")

    async def power_off(self) -> None:
        await self.send("PWR OFF")

    async def get_power(self) -> str:
        reply = await self.send("PWR?")
        if reply.startswith("PWR="):
            return reply.split("=", 1)[1]
        return reply

    async def set_source(self, source: Source | str) -> None:
        val = getattr(source, "value", str(source))
        await self.send(f"SOURCE {val}")

    async def get_source(self) -> str:
        reply = await self.send("SOURCE?")
        if reply.startswith("SOURCE="):
            return reply.split("=", 1)[1]
        return reply

    async def set_mute(self, on: bool) -> None:
        await self.send(f"MUTE {'ON' if on else 'OFF'}")

    async def query_lamp_hours(self) -> int:
        resp = await self.send("LAMP?")
        try:
            return int(resp.split("=", 1)[1].split()[0])
        except (IndexError, ValueError):
            return 0

    async def set_volume(self, level: int) -> None:
        """Set volume level (0-255)."""
        await self.send(f"VOL {level}")

    async def query_volume(self) -> int:
        """Query current volume."""
        resp = await self.send("VOL?")
        if "=" in resp:
            try:
                return int(resp.split("=", 1)[1].strip())
            except ValueError:
                pass
        return 0

    async def get_volume(self) -> int:
        """Alias for query_volume."""
        return await self.query_volume()

    async def set_freeze(self, enable: bool) -> None:
        """Enable or disable image freeze."""
        cmd = "FREEZE ON" if enable else "FREEZE OFF"
        await self.send(cmd)

    async def get_freeze(self) -> bool:
        """Query if image is frozen."""
        reply = await self.send("FREEZE?")
        if reply.startswith("FREEZE="):
            val = reply.split("=", 1)[1]
            return val == "ON"
        return False

    async def send_key(self, hex_code: str) -> None:
        """
        Send a remote control key simulation command.
        Example hex_codes: '35' (Menu), '36' (Enter), '58' (Up), '59' (Down).
        """
        await self.send(f"KEY {hex_code}")

    async def set_color_mode(self, mode: ColorMode | str) -> None:
        val = getattr(mode, "value", str(mode))
        await self.send(f"CMODE {val}")

    async def get_color_mode(self) -> str:
        reply = await self.send("CMODE?")
        if reply.startswith("CMODE="):
            return reply.split("=", 1)[1]
        return reply

    async def set_aspect_ratio(self, aspect: AspectRatio | str) -> None:
        val = getattr(aspect, "value", str(aspect))
        await self.send(f"ASPECT {val}")

    async def get_aspect_ratio(self) -> str:
        reply = await self.send("ASPECT?")
        if reply.startswith("ASPECT="):
            return reply.split("=", 1)[1]
        return reply

    async def set_luminance(self, mode: LuminanceMode | str) -> None:
        val = getattr(mode, "value", str(mode))
        await self.send(f"LUMINANCE {val}")

    async def get_luminance(self) -> str:
        reply = await self.send("LUMINANCE?")
        if reply.startswith("LUMINANCE="):
            return reply.split("=", 1)[1]
        return reply

    async def get_mute(self) -> bool:
        reply = await self.send("MUTE?")
        if reply.startswith("MUTE="):
            val = reply.split("=", 1)[1]
            return val == "ON"
        return False

    async def get_serial(self) -> str:
        reply = await self.send("SNO?")
        if reply.startswith("SNO="):
            return reply.split("=", 1)[1]
        return reply

    async def get_error(self) -> str:
        reply = await self.send("ERR?")
        if reply.startswith("ERR="):
            return reply.split("=", 1)[1]
        return reply

    async def get_lamp_hours(self) -> int | None:
        reply = await self.send("LAMP?")
        # Typical reply form: "LAMP=1234" or "LAMP=1234 01" (hours + status)
        if "=" in reply:
            val = reply.split("=", 1)[1]
            # split by space to handle "1234 01" format
            hours = val.split(" ")[0]
            try:
                return int(hours)
            except ValueError:
                return None
        return None

    async def get_status(self) -> ProjectorStatus:
        status = ProjectorStatus()
        try:
            status.power = await self.get_power()
        except ProjectorError as e:
            status.error = str(e)
        try:
            status.source = await self.get_source()
        except ProjectorError:
            pass
        try:
            status.muted = await self.get_mute()
        except ProjectorError:
            pass
        try:
            status.lamp_hours = await self.get_lamp_hours()
        except ProjectorError:
            pass
        try:
            status.brightness = await self.get_brightness()
        except ProjectorError:
            pass
        try:
            status.contrast = await self.get_contrast()
        except ProjectorError:
            pass
        try:
            status.sharpness = await self.get_sharpness()
        except ProjectorError:
            pass
        try:
            status.filter_hours = await self.get_filter_hours()
        except ProjectorError:
            pass
        try:
            status.signal_present = await self.get_signal_status()
        except ProjectorError:
            pass
        try:
            status.errors_decoded = await self.get_detailed_errors()
        except ProjectorError:
            pass
        try:
            status.projector_name = await self.get_projector_name()
        except ProjectorError:
            pass
        try:
            status.color_temp = await self.get_color_temp()
        except ProjectorError:
            pass
        try:
            status.freeze = await self.get_freeze()
        except ProjectorError:
            pass
        try:
            status.tint = await self.get_tint()
        except ProjectorError:
            pass
        try:
            status.hreverse = await self.get_hreverse()
        except ProjectorError:
            pass
        try:
            status.vreverse = await self.get_vreverse()
        except ProjectorError:
            pass
        try:
            status.color_mode = await self.get_color_mode()
        except ProjectorError:
            pass
        try:
            status.aspect = await self.get_aspect_ratio()
        except ProjectorError:
            pass
        try:
            status.luminance = await self.get_luminance()
        except ProjectorError:
            pass
        try:
            status.volume = await self.query_volume()
        except ProjectorError:
            pass
        return status

    async def set_brightness(self, level: int) -> None:
        """Set brightness (1-255)."""
        await self.send(f"BRIGHT {level}")

    async def set_moderator_mode(self, enable: bool) -> None:
        """Enable Multi-PC Moderator mode (Enterprise feature)."""
        cmd = "MODERATOR ON" if enable else "MODERATOR OFF"
        await self.send(cmd)

    async def get_moderator_mode(self) -> bool:
        """Query Multi-PC Moderator mode."""
        reply = await self.send("MODERATOR?")
        if reply.startswith("MODERATOR="):
            return reply.split("=", 1)[1] == "ON"
        return False

    async def set_whiteboard_sharing(self, enable: bool) -> None:
        """Enable Whiteboard sharing (isSupportWhitebordSharing)."""
        cmd = "WBSHARE ON" if enable else "WBSHARE OFF"
        await self.send(cmd)

    async def get_whiteboard_sharing(self) -> bool:
        """Query Whiteboard sharing."""
        reply = await self.send("WBSHARE?")
        if reply.startswith("WBSHARE="):
            return reply.split("=", 1)[1] == "ON"
        return False

    async def set_fcn(self, enable: bool) -> None:
        """Enable FCN (Forward Coordinates via Network) for Interactive Pen/Touch."""
        cmd = "FCN ON" if enable else "FCN OFF"
        await self.send(cmd)

    async def get_fcn(self) -> bool:
        """Query FCN (Forward Coordinates via Network) status."""
        reply = await self.send("FCN?")
        if reply.startswith("FCN="):
            return reply.split("=", 1)[1] == "ON"
        return False

    async def set_encryption(self, mode: str) -> None:
        """Enable Stream Encryption.
        Supported modes: OFF, AES, DES, AESEPCTR.
        """
        await self.send(f"ENCRYPT {mode.upper()}")

    async def get_encryption(self) -> str:
        """Query Stream Encryption mode."""
        reply = await self.send("ENCRYPT?")
        if reply.startswith("ENCRYPT="):
            return reply.split("=", 1)[1]
        return reply

    async def get_brightness(self) -> int:
        reply = await self.send("BRIGHT?")
        if "=" in reply:
            try:
                return int(reply.split("=", 1)[1].strip())
            except ValueError:
                pass
        return 0

    async def set_contrast(self, level: int) -> None:
        """Set contrast (0-255)."""
        await self.send(f"CONTRAST {level}")

    async def get_contrast(self) -> int:
        reply = await self.send("CONTRAST?")
        if "=" in reply:
            try:
                return int(reply.split("=", 1)[1].strip())
            except ValueError:
                pass
        return 0

    async def set_sharpness(self, level: int) -> None:
        """Set sharpness (0-5)."""
        await self.send(f"SHARPNESS {level}")

    async def get_sharpness(self) -> int:
        reply = await self.send("SHARPNESS?")
        if "=" in reply:
            try:
                return int(reply.split("=", 1)[1].strip())
            except ValueError:
                pass
        return 0

    async def set_tint(self, level: int) -> None:
        """Set tint (0-255)."""
        await self.send(f"TINT {level}")

    async def get_tint(self) -> int:
        reply = await self.send("TINT?")
        if "=" in reply:
            try:
                return int(reply.split("=", 1)[1].strip())
            except ValueError:
                pass
        return 0

    async def set_hreverse(self, enable: bool) -> None:
        """Enable or disable horizontal reverse (rear projection)."""
        cmd = "HREVERSE ON" if enable else "HREVERSE OFF"
        await self.send(cmd)

    async def get_hreverse(self) -> bool:
        reply = await self.send("HREVERSE?")
        if reply.startswith("HREVERSE="):
            return reply.split("=", 1)[1] == "ON"
        return False

    async def set_vreverse(self, enable: bool) -> None:
        """Enable or disable vertical reverse (ceiling projection)."""
        cmd = "VREVERSE ON" if enable else "VREVERSE OFF"
        await self.send(cmd)

    async def get_vreverse(self) -> bool:
        reply = await self.send("VREVERSE?")
        if reply.startswith("VREVERSE="):
            return reply.split("=", 1)[1] == "ON"
        return False

    async def set_color_temp(self, temp: ColorTemp) -> None:
        await self.send(f"CTEMP {temp.value}")

    async def get_color_temp(self) -> str:
        reply = await self.send("CTEMP?")
        if reply.startswith("CTEMP="):
            return reply.split("=", 1)[1]
        return reply

    async def set_keystone(self, axis: KeystoneAxis, value: int) -> None:
        """Set keystone correction (-60 to +60)."""
        cmd = f"{axis.value}KEYSTONE {value}"
        await self.send(cmd)

    async def get_keystone(self, axis: KeystoneAxis) -> int:
        reply = await self.send(f"{axis.value}KEYSTONE?")
        if "=" in reply:
            try:
                return int(reply.split("=", 1)[1].strip())
            except ValueError:
                pass
        return 0

    async def set_autosource(self, on: bool) -> None:
        await self.send(f"AUTOSOURCE {'ON' if on else 'OFF'}")

    async def get_filter_hours(self) -> int:
        reply = await self.send("FILTER?")
        if "=" in reply:
            try:
                return int(reply.split("=", 1)[1].split()[0])
            except (ValueError, IndexError):
                pass
        return 0

    async def get_projector_name(self) -> str:
        try:
            reply = await self.send("PNAME?")
            if reply.startswith("PNAME="):
                return reply.split("=", 1)[1]
            return reply if reply and not reply.startswith("ERR") else ""
        except ProjectorError:
            return ""

    async def get_signal_status(self) -> bool:
        """Check if the current input source has an active signal."""
        reply = await self.send("SIGNAL?")
        if "=" in reply:
            val = reply.split("=", 1)[1].strip()
            return val == "01"
        return False

    async def get_detailed_errors(self) -> dict:
        """Decode ERR? response into per-category status dict.
        
        ERR? returns a multi-digit code where each position corresponds
        to a subsystem: Fan, Lamp, Temperature, Cover, Filter, Other.
        0 = OK, 1 = Warning, 2 = Error.
        """
        reply = await self.send("ERR?")
        result = {}
        if "=" in reply:
            code = reply.split("=", 1)[1].strip()
            categories = [
                ErrorCategory.FAN,
                ErrorCategory.LAMP,
                ErrorCategory.TEMP,
                ErrorCategory.COVER,
                ErrorCategory.FILTER,
                ErrorCategory.OTHER,
            ]
            status_map = {"0": "ok", "1": "warning", "2": "error"}
            for i, cat in enumerate(categories):
                if i < len(code):
                    result[cat.value] = status_map.get(code[i], "unknown")
                else:
                    result[cat.value] = "unknown"
        return result


async def run_command(host: str, command: str) -> str:
    """One-shot helper: open, run one command, close."""
    async with EscVpNetClient(host) as client:
        return await client.send(command)


def decode_power_state(code: str) -> str:
    mapping = {
        "00": "Off",
        "01": "On",
        "02": "Warming Up",
        "03": "Cooling Down",
        "04": "Standby (Network)",
        "05": "Abnormal Standby",
    }
    return mapping.get(code, "Unknown")
