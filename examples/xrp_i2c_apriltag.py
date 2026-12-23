"""Read HackyLens AprilTag corners from Qwiic 0 on the RP2350 XRP."""

import struct
import time

from machine import I2C, Pin, SoftI2C


ADDRESS = 0x32


def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
    return crc


def read_tag_corners(bus, sequence):
    body = struct.pack("<BBHH", 1, 0x04, sequence, 0)
    bus.writeto(ADDRESS, b"HK" + body + struct.pack("<H", crc16(body)))

    for _ in range(12):
        time.sleep_ms(20)
        header = bus.readfrom(ADDRESS, 8)
        if header != bytes(8):
            break
    else:
        raise OSError("HackyLens response timed out")

    magic, version, command, reply_sequence, length = struct.unpack("<2sBBHH", header)
    if (magic, version, command, reply_sequence) != (b"HK", 1, 0x84, sequence):
        raise ValueError("Unexpected HackyLens response", header)
    if not 10 <= length <= 154:
        raise ValueError("Unexpected payload length", length)

    received = bytearray()
    while len(received) < length + 2:
        received.extend(bus.readfrom(ADDRESS, min(32, length + 2 - len(received))))
    payload = bytes(received[:-2])
    if crc16(header[2:] + payload) != struct.unpack("<H", received[-2:])[0]:
        raise ValueError("HackyLens response CRC mismatch")

    frame, source, count, width, height = struct.unpack_from("<IBBHH", payload)
    if source not in (0, 3) or len(payload) != 10 + 18 * count:
        raise ValueError("Unexpected corner payload", payload)

    tags = []
    for index in range(count):
        tag_id, *coords = struct.unpack_from("<H8h", payload, 10 + 18 * index)
        corners = tuple((coords[i] / 16, coords[i + 1] / 16) for i in range(0, 8, 2))
        tags.append((tag_id, corners))
    return frame, (width, height), tags


def main():
    bus = I2C(0, sda=Pin(4), scl=Pin(5), freq=100_000)
    if ADDRESS not in bus.scan():
        # Check for crossed signal wires without writing to the XRP filesystem.
        bus = SoftI2C(sda=Pin(5), scl=Pin(4), freq=50_000, timeout=20_000)
        if ADDRESS not in bus.scan():
            raise OSError("HackyLens address 0x32 did not respond on Qwiic 0")
        print("SDA and SCL are crossed. Testing with software I2C.")

    previous_frame = None
    detected_frames = 0
    for sequence in range(1, 151):
        frame, size, tags = read_tag_corners(bus, sequence)
        if frame != previous_frame:
            if previous_frame is None or tags:
                print("FRAME", frame, "SIZE", size, "TAGS", tags)
            previous_frame = frame
            if tags:
                detected_frames += 1
                if detected_frames == 8:
                    break
        time.sleep_ms(50)
    print("Frames with detected tag corners:", detected_frames)


if __name__ == "__main__":
    main()
