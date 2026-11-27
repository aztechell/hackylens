"""Fill the Lights mailbox with one synchronous script request at a time."""

import hackylens as hl

started = hl.ticks_us()
for index in range(32):
    hl.led(10 if index & 1 == 0 else 0)
print("HKLP SCRIPT", 32, hl.ticks_us() - started)
