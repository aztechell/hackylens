import hackylens as hl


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


def record(x, y, width, height, color):
    packed = bytearray()
    for value in (x, y, width, height, color):
        packed.append(value & 255)
        packed.append(value >> 8)
    return bytes(packed)


width, height = hl.display_size()
print("Q03DSP size", width, height)
hl.display_clear(BACKGROUND)
batch = b""
for filled, x, y, w, h, color in SHAPES:
    if x < 0:
        x += width
    if y < 0:
        y += height
    if filled:
        hl.display_rects(record(x, y, w, h, color))
        batch += record(x, y, w, h, color)
    else:
        hl.display_rect(x, y, w, h, color)
        batch += (record(x, y, w, 1, color) + record(x, y + h - 1, w, 1, color)
                  + record(x, y + 1, 1, h - 2, color) + record(x + w - 1, y + 1, 1, h - 2, color))

bad_batch = record(1, 1, 2, 2, 0xFFE0) + record(3, 3, 0, 1, 0xFFE0)
reject("outside", hl.display_rect, width, 0, 1, 1, 0xFFE0, True)
reject("zero", hl.display_rect, 0, 0, 1, 0, 0xFFE0, True)
reject("batch", hl.display_rects, bad_batch)
stage("staged")
hl.display_present()
stage("presented")

hl.display_frame(BACKGROUND, batch)
stage("atomic")
reject("atomic-batch", hl.display_frame, 0, bad_batch)
stage("rejected")
hl.display_present()
stage("replayed")
raise RuntimeError("Q03 display probe terminal exception")
