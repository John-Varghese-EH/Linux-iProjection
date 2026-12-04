# linux-iprojection - Built by John Varghese (J0X) | https://github.com/John-Varghese-EH
"""Unit tests for linux_iprojection.protocol (EscVpNetClient).

Uses the fake TCP server from conftest.py - no real projector needed.
"""

import asyncio

import pytest

from linux_iprojection.protocol import (
    EscVpNetClient,
    ProjectorAuthRequiredError,
    ProjectorError,
    ProjectorRejectedError,
    ProjectorUnreachableError,
    Source,
)


@pytest.fixture
async def handshake_connection(mocker, monkeypatch):
    reader = asyncio.StreamReader()
    writer = mocker.Mock(spec=asyncio.StreamWriter)
    writer.drain = mocker.AsyncMock()
    writer.wait_closed = mocker.AsyncMock()
    mocker.patch("asyncio.open_connection", return_value=(reader, writer))
    monkeypatch.setattr("linux_iprojection.protocol.MAX_RETRIES", 1)
    return reader, writer


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    b"ESC/VP.net\x10\x03\x00\x00\x20\x00",
    bytes.fromhex("45 53 43 2f 56 50 2e 6e 65 74 10 03 00 00 20 00"),
])
async def test_connect_success_then_hdmi1(handshake_connection, reply):
    reader, writer = handshake_connection
    reader.feed_data(reply)
    async with EscVpNetClient("127.0.0.1") as client:
        assert client.connected
        writer.write.assert_called_once_with(b"ESC/VP.net\x10\x03\x00\x00\x00\x00")
        reader.feed_data(b":")
        await client.set_source(Source.HDMI1)
        writer.write.assert_called_with(b"SOURCE 30\r")


@pytest.mark.asyncio
@pytest.mark.parametrize("split_at", [1, 10, 14, 15])
async def test_fragmented_connect_response(handshake_connection, split_at):
    reader, _ = handshake_connection
    reply = b"ESC/VP.net\x10\x03\x00\x00\x20\x00"
    reader.feed_data(reply[:split_at])
    client = EscVpNetClient("127.0.0.1")
    connecting = asyncio.create_task(client.connect())
    try:
        await asyncio.sleep(0.01)
        assert not connecting.done()
        assert not client.connected
        reader.feed_data(reply[split_at:])
        await connecting
        assert client.connected
    finally:
        connecting.cancel()
        await asyncio.gather(connecting, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("offset,value", [
    (0, 0), (10, 0x11), (11, 1), (12, 1), (13, 1), (15, 1),
    (14, 0), (14, 0xFF),
])
async def test_invalid_connect_response(handshake_connection, offset, value):
    reader, writer = handshake_connection
    reply = bytearray(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
    reply[offset] = value
    reader.feed_data(reply)
    client = EscVpNetClient("127.0.0.1")
    with pytest.raises(ProjectorError, match="Unexpected handshake"):
        await client.connect()
    assert not client.connected
    writer.close.assert_called_once()
    writer.write.assert_called_once_with(b"ESC/VP.net\x10\x03\x00\x00\x00\x00")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected_exc,expected_text", [
    (0x40, ProjectorRejectedError, "Bad Request"),
    (0x41, ProjectorAuthRequiredError, "Unauthorized"),
    (0x43, ProjectorAuthRequiredError, "Forbidden"),
    (0x45, ProjectorRejectedError, "Request not allowed"),
    (0x53, ProjectorRejectedError, "Service Unavailable"),
    (0x55, ProjectorRejectedError, "Protocol Version Not Supported"),
])
async def test_rejected_connect_response_preserves_reason(
    handshake_connection, monkeypatch, status, expected_exc, expected_text
):
    """Valid non-0x20 CONNECT statuses must preserve the rejection reason and not raise ProjectorUnreachableError."""
    monkeypatch.setattr("linux_iprojection.protocol.MAX_RETRIES", 2)
    reader, writer = handshake_connection
    reply = bytearray(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
    reply[14] = status
    reader.feed_data(reply)
    if status == 0x53:
        # 0x53 is retryable, so feed a second rejection for retry 2
        reader.feed_data(reply)
    client = EscVpNetClient("127.0.0.1")
    with pytest.raises(expected_exc, match=expected_text) as exc_info:
        await client.connect()
    assert not isinstance(exc_info.value, ProjectorUnreachableError)
    assert not client.connected
    assert writer.close.call_count == (2 if status == 0x53 else 1)


@pytest.mark.asyncio
async def test_handshake_oserror_retries_and_recovers(mocker, monkeypatch):
    """ConnectionResetError during handshake drain/read should close the failed writer and retry."""
    monkeypatch.setattr("linux_iprojection.protocol.MAX_RETRIES", 2)

    bad_reader = asyncio.StreamReader()
    bad_writer = mocker.Mock(spec=asyncio.StreamWriter)
    bad_writer.drain = mocker.AsyncMock(side_effect=ConnectionResetError("reset by peer"))
    bad_writer.wait_closed = mocker.AsyncMock()

    good_reader = asyncio.StreamReader()
    good_reader.feed_data(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
    good_writer = mocker.Mock(spec=asyncio.StreamWriter)
    good_writer.drain = mocker.AsyncMock()
    good_writer.wait_closed = mocker.AsyncMock()

    mocker.patch("asyncio.open_connection", side_effect=[(bad_reader, bad_writer), (good_reader, good_writer)])
    mocker.patch("asyncio.sleep", new=mocker.AsyncMock())

    client = EscVpNetClient("127.0.0.1")
    await client.connect()
    assert client.connected
    assert client._writer is good_writer
    bad_writer.close.assert_called_once()
    good_writer.close.assert_not_called()
    await client.close()


@pytest.mark.asyncio
async def test_concurrent_connects_preserve_active_socket(mocker, monkeypatch):
    """Concurrent connect() calls must not close or clear an active socket."""
    monkeypatch.setattr("linux_iprojection.protocol.MAX_RETRIES", 1)

    reader = asyncio.StreamReader()
    writer = mocker.Mock(spec=asyncio.StreamWriter)
    writer.drain = mocker.AsyncMock()
    writer.wait_closed = mocker.AsyncMock()

    async def slow_open(*_args, **_kwargs):
        await asyncio.sleep(0.02)
        reader.feed_data(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
        return reader, writer

    open_mock = mocker.patch("asyncio.open_connection", side_effect=slow_open)

    client = EscVpNetClient("127.0.0.1")
    await asyncio.gather(client.connect(), client.connect())

    assert client.connected
    assert client._writer is writer
    open_mock.assert_called_once()
    writer.close.assert_not_called()
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [0, 1, 10, 15])
async def test_truncated_connect_response(handshake_connection, length):
    reader, writer = handshake_connection
    reader.feed_data(b"ESC/VP.net\x10\x03\x00\x00\x20\x00"[:length])
    reader.feed_eof()
    client = EscVpNetClient("127.0.0.1")
    with pytest.raises(ProjectorError, match="Handshake .* failed"):
        await client.connect()
    assert not client.connected
    writer.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["connection", "handshake"])
async def test_connect_timeout(handshake_connection, monkeypatch, mocker, stage):
    _, writer = handshake_connection
    monkeypatch.setattr("linux_iprojection.protocol.CONNECT_TIMEOUT", 0.01)
    if stage == "connection":
        mocker.patch("asyncio.open_connection", side_effect=asyncio.TimeoutError)
    client = EscVpNetClient("127.0.0.1")
    with pytest.raises(ProjectorError, match="Could not reach|Handshake .* failed"):
        await client.connect()
    assert not client.connected
    if stage == "handshake":
        writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_handshake_success(fake_server):
    """A fresh connection should complete the handshake without error."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        reply = await client.send("PWR?")
        assert "PWR" in reply


@pytest.mark.asyncio
async def test_handshake_failure(bad_handshake_server):
    """A server returning wrong handshake bytes should raise ProjectorError."""
    with pytest.raises(ProjectorError, match="Unexpected handshake"):
        async with EscVpNetClient("127.0.0.1", bad_handshake_server.actual_port):
            pass


@pytest.mark.asyncio
async def test_connection_refused():
    """Connecting to a port with no server should raise after retries."""
    with pytest.raises((ProjectorError, ProjectorUnreachableError)):
        async with EscVpNetClient("127.0.0.1", 1):  # Port 1 - nothing there
            pass


@pytest.mark.asyncio
async def test_command_timeout(hanging_server):
    """A server that never responds to commands should cause a timeout."""
    with pytest.raises(ProjectorError, match="Timed out"):
        async with EscVpNetClient("127.0.0.1", hanging_server.actual_port) as client:
            await client.send("PWR?")


@pytest.mark.asyncio
async def test_err_response(fake_server):
    """Sending an unknown command should raise ProjectorError with ERR."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        with pytest.raises(ProjectorError, match="ERR"):
            await client.send("BADCMD")


@pytest.mark.asyncio
async def test_power_query(fake_server):
    """PWR? should return the power state value."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        result = await client.get_power()
        assert result == "01"


@pytest.mark.asyncio
async def test_power_on_off(fake_server):
    """Power on/off should work without errors."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.power_on()
        result = await client.get_power()
        assert result == "01"

        await client.power_off()
        result = await client.get_power()
        assert result == "00"


@pytest.mark.asyncio
async def test_lamp_hours_with_status(fake_server):
    """LAMP? parsing should handle 'LAMP=1234 01' format (hours + status)."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        hours = await client.get_lamp_hours()
        assert hours == 1234


@pytest.mark.asyncio
async def test_lamp_hours_zero(fake_server):
    """Lamp hours should handle 0."""
    fake_server.lamp_hours = 0
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        hours = await client.get_lamp_hours()
        assert hours == 0


@pytest.mark.asyncio
async def test_lamp_hours_large(fake_server):
    """Lamp hours should handle large values."""
    fake_server.lamp_hours = 99999
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        hours = await client.get_lamp_hours()
        assert hours == 99999


@pytest.mark.asyncio
async def test_source_set_and_query(fake_server):
    """Setting and querying input source should round-trip."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_source(Source.HDMI1)
        result = await client.get_source()
        assert result == "30"


@pytest.mark.asyncio
async def test_mute(fake_server):
    """Mute on/off should work."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_mute(True)
        await client.set_mute(False)


@pytest.mark.asyncio
async def test_serial_number(fake_server):
    """SNO? should return the serial number."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        serial = await client.get_serial()
        assert serial == "TEST123456"


@pytest.mark.asyncio
async def test_get_status(fake_server):
    """get_status() should return a complete ProjectorStatus."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        status = await client.get_status()
        assert status.power == "01"
        assert status.lamp_hours == 1234
        assert status.error is None  # no error querying status


@pytest.mark.asyncio
async def test_not_connected_raises():
    """Sending a command without connecting should raise."""
    client = EscVpNetClient("127.0.0.1", 3629)
    with pytest.raises(ProjectorError, match="Not connected"):
        await client.send("PWR?")


@pytest.mark.asyncio
async def test_enterprise_features(fake_server):
    """Test the newly added enterprise features."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        # Brightness
        await client.set_brightness(140)
        result = await client.get_brightness()
        assert result == 140
        
        # Contrast
        await client.set_contrast(150)
        result = await client.get_contrast()
        assert result == 150
        
        # Sharpness
        await client.set_sharpness(160)
        result = await client.get_sharpness()
        assert result == 160
        
        # Color Temp
        from linux_iprojection.protocol import ColorTemp, KeystoneAxis
        await client.set_color_temp(ColorTemp.HIGH)
        result = await client.get_color_temp()
        assert result == "00"
        
        # Keystone
        await client.set_keystone(KeystoneAxis.HORIZONTAL, 15)
        
        # Diagnostics
        filter_hours = await client.get_filter_hours()
        assert filter_hours == 500
        
        signal = await client.get_signal_status()
        assert signal is False


@pytest.mark.asyncio
async def test_connected_property(fake_server):
    """The connected property should track connection state."""
    client = EscVpNetClient("127.0.0.1", fake_server.actual_port)
    assert client.connected is False

    await client.connect()
    assert client.connected is True

    await client.close()
    assert client.connected is False


@pytest.mark.asyncio
async def test_connected_false_after_failed_connect():
    """connected should be False after a failed connection attempt."""
    client = EscVpNetClient("127.0.0.1", 1)
    assert client.connected is False
    try:
        await client.connect()
    except Exception:
        pass
    assert client.connected is False


@pytest.mark.asyncio
async def test_enterprise_moderator(fake_server):
    """MODERATOR ON/OFF should round-trip."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_moderator_mode(True)
        assert await client.get_moderator_mode() is True
        await client.set_moderator_mode(False)
        assert await client.get_moderator_mode() is False


@pytest.mark.asyncio
async def test_enterprise_whiteboard(fake_server):
    """WBSHARE ON/OFF should round-trip."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_whiteboard_sharing(True)
        assert await client.get_whiteboard_sharing() is True
        await client.set_whiteboard_sharing(False)
        assert await client.get_whiteboard_sharing() is False


@pytest.mark.asyncio
async def test_enterprise_fcn(fake_server):
    """FCN ON/OFF should round-trip."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_fcn(True)
        assert await client.get_fcn() is True
        await client.set_fcn(False)
        assert await client.get_fcn() is False


@pytest.mark.asyncio
async def test_enterprise_encryption(fake_server):
    """ENCRYPT command should accept all supported modes."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_encryption("AES")
        assert await client.get_encryption() == "AES"
        await client.set_encryption("AESEPCTR")
        assert await client.get_encryption() == "AESEPCTR"
        await client.set_encryption("OFF")
        assert await client.get_encryption() == "OFF"


@pytest.mark.asyncio
async def test_key_simulation(fake_server):
    """KEY command should send without error."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        from linux_iprojection.protocol import RemoteKey
        await client.send_key(RemoteKey.MENU)
        await client.send_key(RemoteKey.ENTER)
        await client.send_key(RemoteKey.ESCAPE)


@pytest.mark.asyncio
async def test_password_constructor():
    """EscVpNetClient should accept a password parameter."""
    client = EscVpNetClient("127.0.0.1", password="my_secret")
    assert client.password == "my_secret"


@pytest.mark.asyncio
async def test_volume_set_and_query(fake_server):
    """Volume set/query should round-trip."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_volume(75)
        result = await client.query_volume()
        assert result == 75


@pytest.mark.asyncio
async def test_freeze_set_and_query(fake_server):
    """Freeze set/query should work."""
    async with EscVpNetClient("127.0.0.1", fake_server.actual_port) as client:
        await client.set_freeze(True)
        await client.set_freeze(False)


@pytest.mark.asyncio
async def test_lazy_lock_initialization():
    """Lock property should create lock on first access in active loop."""
    client = EscVpNetClient("127.0.0.1")
    assert client._lock is None
    lock = client.lock
    assert lock is not None
    assert client.lock is lock


@pytest.mark.asyncio
async def test_escvp_buffer_non_challenge_bytes():
    """If server sends non-challenge bytes right after handshake, they must be buffered."""
    import asyncio

    async def handle_client(reader, writer):
        # Read handshake
        await reader.readexactly(16)
        # Send handshake reply + immediately a prompt ':'
        writer.write(b"ESC/VP.net\x10\x03\x00\x00\x20\x00:")
        await writer.drain()

        # Read command
        line = await reader.readuntil(b"\r")
        assert b"PWR?" in line
        writer.write(b"PWR=01\r\n:")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    try:
        async with EscVpNetClient("127.0.0.1", port=port) as client:
            resp = await client.send("PWR?")
            assert resp == "PWR=01"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_escvp_password_auth_flow():
    """Verify password auth challenge and response."""
    import asyncio
    import hashlib

    salt = b"1234567890123456"
    password = "secret_password"
    expected_digest = hashlib.md5(salt + password.encode("utf-8")).hexdigest().encode("ascii")

    async def handle_client(reader, writer):
        await reader.readexactly(16)
        # Send handshake + challenge
        writer.write(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
        writer.write(b"ESCA" + salt)
        await writer.drain()

        # Read MD5 response
        auth_resp = await reader.readexactly(len(expected_digest))
        assert auth_resp == expected_digest

        # Read subsequent command
        line = await reader.readuntil(b"\r")
        assert b"PWR?" in line
        writer.write(b"PWR=01\r\n:")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    try:
        async with EscVpNetClient("127.0.0.1", port=port, password=password) as client:
            resp = await client.send("PWR?")
            assert resp == "PWR=01"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_escvp_password_required_error():
    """Server challenges password but none provided should raise ProjectorError."""
    import asyncio

    salt = b"1234567890123456"

    async def handle_client(reader, writer):
        await reader.readexactly(16)
        writer.write(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
        writer.write(b"ESCA" + salt)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    try:
        with pytest.raises(ProjectorError, match="requires a password"):
            async with EscVpNetClient("127.0.0.1", port=port):
                pass
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_escvp_password_header_retry_on_unauthorized():
    """On 0x41 Unauthorized with a password set, client reconnects with the 18-byte Password header (section 5.6.3)."""
    password = "secret"
    expected_header = b"\x01\x01" + b"secret".ljust(16, b"\x00")
    attempts = 0

    async def handle_client(reader, writer):
        nonlocal attempts
        attempts += 1
        hdr = await reader.readexactly(16)
        num_headers = hdr[15]
        if num_headers == 0:
            writer.write(b"ESC/VP.net\x10\x03\x00\x00\x41\x00")
            await writer.drain()
            writer.close()
            await writer.wait_closed()
            return

        assert num_headers == 1
        pw_hdr = await reader.readexactly(18)
        assert pw_hdr == expected_header
        writer.write(b"ESC/VP.net\x10\x03\x00\x00\x20\x00")
        await writer.drain()

        line = await reader.readuntil(b"\r")
        assert b"PWR?" in line
        writer.write(b"PWR=01\r\n:")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    try:
        async with EscVpNetClient("127.0.0.1", port=port, password=password) as client:
            resp = await client.send("PWR?")
            assert resp == "PWR=01"
        assert attempts == 2
    finally:
        server.close()
        await server.wait_closed()

        
