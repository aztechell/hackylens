import gc


PHASE = "@PHASE@"
BLOCK_BYTES = int("@BLOCK_BYTES@")
COUNT_LIMIT = int("@BLOCK_COUNT_LIMIT@")


def fill():
    blocks = [None] * COUNT_LIMIT
    count = 0
    try:
        while count < COUNT_LIMIT:
            block = bytearray(BLOCK_BYTES)
            block[0] = count + 1
            block[-1] = 255 - count
            blocks[count] = block
            count += 1
    except MemoryError:
        used = gc.mem_alloc()
        free = gc.mem_free()
        edge_sum = 0
        for index in range(count):
            edge_sum += blocks[index][0] + blocks[index][-1]
        print("PPA HEAP full", count, used, free, edge_sum)
        if PHASE == "exception":
            raise
        return blocks
    print("PPA HEAP overflow")
    return blocks


gc.collect()
print("PPA HEAP before", gc.mem_alloc(), gc.mem_free())
retained = fill()
if PHASE in ("stop", "deadline"):
    print("PPA HEAP holding")
    while True:
        pass
retained = None
gc.collect()
print("PPA HEAP released", gc.mem_alloc(), gc.mem_free())
