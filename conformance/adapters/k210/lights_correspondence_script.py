import hackylens as hl


def attempt(phase, channel, operation, args):
    try:
        operation(*args)
    except ValueError:
        result = "invalid"
    except RuntimeError as error:
        result = str(error)
    else:
        result = "success"
    print("Q03LIGHT", phase, channel, result)


for phase, illumination, rgb in LEVELS:
    attempt(phase, "illumination", hl.led, (illumination,))
    attempt(phase, "rgb", hl.rgb, rgb)
    print("Q03LIGHT stage", phase)
    hl.sleep_ms(HOLD_MS)
