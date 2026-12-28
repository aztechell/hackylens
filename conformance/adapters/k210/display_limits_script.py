import hackylens as hl


def record(rect):
    packed = bytearray()
    for value in rect:
        packed.append(value & 255)
        packed.append(value >> 8)
    return bytes(packed)


def reject(name, operation, *args):
    try:
        operation(*args)
    except ValueError:
        print("Q03DSP", name, "ValueError")
    else:
        print("Q03DSP", name, "accepted")


def stage(name):
    print("Q03DSP", name)
    hl.sleep_ms(HOLD_MS)


first = record(FIRST_RECT)
last = record(LAST_RECT)
forbidden = record(FORBIDDEN_RECTS[0]) + record(FORBIDDEN_RECTS[1])

hl.display_clear(BACKGROUND)
hl.display_rects(first * (COMMANDS - 2))
stage("commands-ready")
reject("batch-overflow", hl.display_rects, forbidden)
stage("commands-rejected")
hl.display_rects(last)
reject("single-overflow", hl.display_rects, forbidden[:10])
stage("commands-full")
hl.display_present()
stage("commands-presented")

hl.display_clear(TEXT_BACKGROUND)
for _ in range(TEXT_BYTES // TEXT_CHUNK):
    hl.display_text(0, 0, " " * TEXT_CHUNK, TEXT_BACKGROUND, TEXT_BACKGROUND)
stage("text-ready")
x, y, _, _, color = FORBIDDEN_RECTS[0]
reject("text-overflow", hl.display_text, x, y, "X", 65535, color)
stage("text-rejected")
hl.display_rects(last)
hl.display_present()
stage("text-presented")
