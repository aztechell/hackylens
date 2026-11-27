"""MicroPython half of the K210 Lights experiment."""

import gc

import hackylens as hl


def batch(count):
    for index in range(count):
        hl.led(10 if index & 1 == 0 else 0)


batch(32)
gc.collect()
before = gc.mem_alloc()
started = hl.ticks_us()
batch(128)
elapsed = hl.ticks_us() - started
after = gc.mem_alloc()
gc.collect()
retained = gc.mem_alloc()
print("HKLB P", 128, elapsed, before, after, retained)
