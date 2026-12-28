import hackylens as hl


def outcome(name, function, *args):
    try:
        result = function(*args)
    except ValueError as error:
        print("Q03CAM", name, "ValueError", str(error))
    except RuntimeError as error:
        print("Q03CAM", name, "RuntimeError", str(error))
    except OSError as error:
        print("Q03CAM", name, "OSError", str(error))
    else:
        print("Q03CAM", name, "none" if result is None else "value")
        return result


pending = 0


def acquire(name):
    global pending
    for _ in range(160):
        frame = hl.camera_frame()
        if frame is not None:
            lease, width, height, sequence = frame
            print("Q03CAM", name, "value")
            print("Q03CAM FRAME", width, height, sequence, lease)
            return frame
        pending += 1
        hl.sleep_ms(5)
    raise RuntimeError("camera did not produce a frame")


def reopen_model():
    for _ in range(40):
        try:
            return hl.camera_model_open(hl.VISION_OBJECT_DETECT, "object20")
        except RuntimeError as error:
            if str(error) != "binding busy":
                raise
        hl.sleep_ms(100)
    raise RuntimeError("model did not reopen after reset")


def detect(name, marker, lease):
    snapshot = outcome(name, hl.camera_detect, lease)
    if snapshot is not None:
        print("Q03CAM", marker, snapshot["frame_id"], snapshot["source"],
              snapshot["width"], snapshot["height"], len(snapshot["items"]))


outcome("closed_before", hl.camera_frame)
outcome("open", hl.camera_open)
try:
    outcome("open_again", hl.camera_open)
    lease, width, height, sequence = acquire("acquire")
    outcome("held_acquire", hl.camera_frame)
    outcome("detector_unsupported", hl.camera_model_open, hl.VISION_QR)
    full = (0, 31, 0, 63, 0, 31)
    inverted = (31, 0, 0, 63, 0, 31)
    endpoint = (width - 1, height - 1, 1, 1)
    outside = (width, height - 1, 1, 1)
    blob = outcome("color_endpoint", hl.camera_find_color, lease, full, endpoint, 1)
    if blob is not None:
        print("Q03CAM BLOB", *blob)
    outcome("color_empty", hl.camera_find_color, lease, full, endpoint, 2)
    outcome("color_inverted", hl.camera_find_color, lease, inverted, endpoint, 1)
    outcome("color_zero_minimum", hl.camera_find_color, lease, full, endpoint, 0)
    outcome("color_outside", hl.camera_find_color, lease, full, outside, 1)
    outcome("present_outside", hl.camera_present, lease, outside, 0)
    outcome("present_endpoint", hl.camera_present, lease, endpoint, 65535)
    outcome("release", hl.camera_release, lease)
    outcome("release_stale", hl.camera_release, lease)
    outcome("present_stale", hl.camera_present, lease, endpoint, 65535)
    new_lease, _, _, _ = acquire("acquire_retry")
    outcome("release_stale_during_retry", hl.camera_release, lease)
    outcome("detect_unopened", hl.camera_detect, new_lease)
    outcome("model_invalid", hl.camera_model_open, hl.VISION_OBJECT_DETECT, "bad/name")
    outcome("model_missing", hl.camera_model_open, hl.VISION_OBJECT_DETECT, "q03-missing-camera")
    outcome("model_incompatible", hl.camera_model_open, hl.VISION_OBJECT_DETECT, "object20")
    outcome("model_open", hl.camera_model_open, hl.VISION_OBJECT_DETECT, "object20")
    outcome("model_duplicate_ready", hl.camera_model_open, hl.VISION_OBJECT_DETECT, "object20")
    outcome("detect_stale", hl.camera_detect, lease)
    detect("detect", "SNAPSHOT", new_lease)
    outcome("detect_timeout", hl.camera_detect, new_lease)
    outcome("model_reopen_busy", hl.camera_model_open, hl.VISION_OBJECT_DETECT, "object20")
    try:
        reopen_model()
    except OSError as error:
        print("Q03CAM model_reopen OSError", str(error))
        outcome("quarantine_camera", hl.camera_find_color, new_lease, full, (0, 0, 1, 1), 1)
    else:
        print("Q03CAM model_reopen none")
        detect("detect_retry", "SNAPSHOT_RETRY", new_lease)
        outcome("model_close", hl.camera_model_close)
        outcome("detect_closed", hl.camera_detect, new_lease)
    outcome("release_retry", hl.camera_release, new_lease)
finally:
    outcome("close", hl.camera_close)
outcome("closed_after", hl.camera_frame)
print("Q03CAM PENDING", pending)
