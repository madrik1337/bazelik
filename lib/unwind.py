#!/usr/bin/env python3
"""Repairs compact unwind entries that ld64.lld shadows (llvm-project issues 216154 and 224949).

An object file whose __text is empty leaves an entry with a zero encoding at the address where the next function
starts. The unwinder takes the last entry of equal addresses, so when the zero one comes second, that function has no
unwind information and an exception passing through it ends the process. This copies the real encoding over the zero.

    unwind.py [--check] <Mach-O>...
"""

import struct
import sys

REGULAR, COMPRESSED = 2, 3


def unwind_section(data):
    """(offset, size) of __TEXT,__unwind_info in a thin 64-bit Mach-O, or None."""
    if data[:4] != b"\xcf\xfa\xed\xfe":
        return None
    count, = struct.unpack_from("<I", data, 16)
    position = 32
    for _ in range(count):
        command, size = struct.unpack_from("<II", data, position)
        if command == 0x19:  # LC_SEGMENT_64
            sections, = struct.unpack_from("<I", data, position + 64)
            for i in range(sections):
                section = position + 72 + i * 80
                if data[section:section + 16].rstrip(b"\0") == b"__unwind_info":
                    length, offset = struct.unpack_from("<QI", data, section + 40)
                    return offset, length
        position += size
    return None


def entries(data, base):
    """Yields (function, encoding, repair) in table order; repair(encoding) rewrites the entry, or returns False."""
    _, common, common_count, _, _, index, index_count = struct.unpack_from("<7I", data, base)
    commons = [struct.unpack_from("<I", data, base + common + 4 * i)[0] for i in range(common_count)]
    for i in range(index_count):
        start, page, _ = struct.unpack_from("<3I", data, base + index + 12 * i)
        if page == 0:
            continue
        page += base
        kind, first, count = struct.unpack_from("<IHH", data, page)
        if kind == REGULAR:
            for j in range(count):
                at = page + first + 8 * j
                function, encoding = struct.unpack_from("<II", data, at)

                def repair(value, at=at):
                    struct.pack_into("<I", data, at + 4, value)
                    return True
                yield function, encoding, repair
        elif kind == COMPRESSED:
            local, local_count = struct.unpack_from("<HH", data, page + 8)
            table = commons + [struct.unpack_from("<I", data, page + local + 4 * j)[0] for j in range(local_count)]
            for j in range(count):
                at = page + first + 4 * j
                word, = struct.unpack_from("<I", data, at)

                def repair(value, at=at, word=word, table=table):
                    if value not in table:
                        return False
                    struct.pack_into("<I", data, at, (word & 0xFFFFFF) | table.index(value) << 24)
                    return True
                yield start + (word & 0xFFFFFF), table[word >> 24], repair
        else:
            raise ValueError("unknown unwind page kind {}".format(kind))


def repair(data):
    """Repairs a bytearray in place: (functions repaired, functions left shadowed)."""
    section = unwind_section(data)
    if section is None:
        return 0, 0
    repaired = left = 0
    previous = (None, 0)
    for function, encoding, rewrite in entries(data, section[0]):
        if function == previous[0] and encoding == 0 and previous[1] != 0:
            if rewrite(previous[1]):
                repaired += 1
                encoding = previous[1]
            else:
                left += 1
        previous = (function, encoding)
    return repaired, left


def repair_file(path):
    """Repairs a file in place if it is a Mach-O that needs it: (functions repaired, functions left shadowed)."""
    with open(path, "rb") as f:
        if f.read(4) != b"\xcf\xfa\xed\xfe":
            return 0, 0
        f.seek(0)
        data = bytearray(f.read())
    repaired, left = repair(data)
    if repaired:
        with open(path, "r+b") as f:
            f.write(data)
    return repaired, left


def main():
    arguments = sys.argv[1:]
    check = arguments[:1] == ["--check"]
    failed = False
    for path in arguments[check:]:
        if check:
            with open(path, "rb") as f:
                repaired, left = repair(bytearray(f.read()))
        else:
            repaired, left = repair_file(path)
        failed |= bool(left or (check and repaired))
        print("{}: {} {}, {} left".format(path, repaired, "shadowed" if check else "repaired", left))
    sys.exit(failed)


if __name__ == "__main__":
    main()
