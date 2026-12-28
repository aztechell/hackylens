import hackylens as hl


def sample(label):
    before = hl.ticks_us()
    millis = hl.ticks_ms()
    after = hl.ticks_us()
    print("Q03TIME", label, before, millis, after)


def reject(label, interval):
    try:
        hl.sleep_ms(interval)
    except ValueError:
        print("Q03TIME", label, "ValueError")
    else:
        print("Q03TIME", label, "accepted")


if LONG_WAIT:
    sample("enter")
    hl.sleep_ms(MAXIMUM_MS)
    print("Q03TIME unexpected-return")
else:
    sample("before")
    hl.sleep_ms(0)
    print("Q03TIME zero success")
    hl.sleep_ms(NORMAL_MS)
    sample("after")
    reject("negative", -1)
    reject("over-limit", MAXIMUM_MS + 1)
