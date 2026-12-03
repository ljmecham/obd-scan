"""Find an ELM327-style adapter among the serial ports Windows lists."""

from __future__ import annotations

AUTO_PORT = "Auto"

# ATI / ATZ replies from ELM327 clones and OBDLink (STN) adapters.
_IDENTITY = ("ELM", "STN", "OBDLINK", "OBDII", "OBD-II")


def identity_from_text(text: str) -> str:
    """Return the adapter identity line, or '' when the text is not an ELM reply."""
    for raw in text.replace("\r", "\n").split("\n"):
        line = raw.replace(">", " ").strip()
        if not line:
            continue
        upper = line.upper()
        if any(flag in upper for flag in _IDENTITY):
            return line
    return ""


def list_serial_ports() -> list[tuple[str, str]]:
    """(device, label) for every serial port the OS currently exposes."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    found = []
    for port in list_ports.comports():
        label = port.device if not port.description or port.description == port.device else f"{port.device}  {port.description}"
        found.append((port.device, label))
    return found


def probe_port(device: str, bauds: tuple[int, ...] = (115200, 38400, 9600)) -> str:
    """Open ``device``, send ATI, and return the identity line when it looks like an ELM."""
    import serial

    for baud in bauds:
        ser = None
        try:
            ser = serial.Serial(device, baud, timeout=0.15, write_timeout=1)
            ser.reset_input_buffer()
            ser.write(b"ATI\r")
            buffer = bytearray()
            import time
            deadline = time.time() + 1.2
            while time.time() < deadline:
                chunk = ser.read(ser.in_waiting or 1)
                if chunk:
                    buffer += chunk
                    if b">" in buffer:
                        break
                else:
                    time.sleep(0.02)
            ident = identity_from_text(buffer.decode("ascii", "replace"))
            if ident:
                return ident
        except (serial.SerialException, OSError, ValueError):
            continue
        finally:
            if ser is not None:
                try:
                    ser.close()
                except (serial.SerialException, OSError):
                    pass
    return ""


def scan_adapters(ports: list[tuple[str, str]], probe=probe_port) -> list[dict]:
    """Probe each port. Only ports whose ATI reply looks like an ELM are returned."""
    found = []
    for device, label in ports:
        try:
            ident = probe(device)
        except Exception:
            ident = ""
        if ident:
            found.append({"device": device, "label": label, "identity": ident})
    return found
