"""Just enough OSC 1.0 for INTERSECT's remote-control protocol: int32, float32, string
and blob arguments, plus bundles on the way in. Standard library only."""

import struct

Arg = int | float | str | bytes


def _pad(data: bytes) -> bytes:
    """Null-terminate and pad to a multiple of 4, as OSC strings are."""
    return data + b"\0" * (4 - len(data) % 4)


def encode(address: str, *args: Arg) -> bytes:
    tags, payload = ",", b""
    for arg in args:
        if isinstance(arg, bool | int):
            tags += "i"
            payload += struct.pack(">i", int(arg))
        elif isinstance(arg, float):
            tags += "f"
            payload += struct.pack(">f", arg)
        elif isinstance(arg, bytes | bytearray):
            tags += "b"
            blob = bytes(arg)
            payload += struct.pack(">i", len(blob)) + blob + b"\0" * (-len(blob) % 4)
        else:
            tags += "s"
            payload += _pad(str(arg).encode())
    return _pad(address.encode()) + _pad(tags.encode()) + payload


def _string(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(b"\0", pos)
    return data[pos:end].decode(errors="replace"), (end // 4 + 1) * 4


def decode(data: bytes) -> list[tuple[str, list[Arg]]]:
    """Every message in a packet (a bundle holds several). Malformed input raises
    ValueError or struct.error; callers drop such packets."""
    if data.startswith(b"#bundle\0"):
        messages, pos = [], 16
        while pos + 4 <= len(data):
            (size,) = struct.unpack_from(">i", data, pos)
            messages += decode(data[pos + 4 : pos + 4 + size])
            pos += 4 + size
        return messages
    address, pos = _string(data, 0)
    tags, pos = _string(data, pos)
    args: list[Arg] = []
    for tag in tags[1:]:
        if tag == "i":
            args.append(struct.unpack_from(">i", data, pos)[0])
            pos += 4
        elif tag == "f":
            args.append(struct.unpack_from(">f", data, pos)[0])
            pos += 4
        elif tag == "s":
            text, pos = _string(data, pos)
            args.append(text)
        elif tag == "b":
            (size,) = struct.unpack_from(">i", data, pos)
            args.append(data[pos + 4 : pos + 4 + size])
            pos += 4 + size + (-size % 4)
        else:
            raise ValueError(f"unsupported OSC type tag {tag!r}")
    return [(address, args)]
