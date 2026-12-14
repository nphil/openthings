#!/usr/bin/env python3
"""Read-only analysis helpers for a WSM02 v6201-based image (stock or YOW build).

Usage (needs capstone; image path from --image or $WSM02_STOCK_PATH):
  fwdis.py dis  0x307CC 0x278      annotated Thumb disassembly (literal pools resolved to strings)
  fwdis.py xref 0x318D8            BL / B.W callers and literal-pool pointers to an address
  fwdis.py str  'LIVE|vasistas'    printable strings matching a regex, with their VAs and pool refs
"""

import argparse
import os
import re
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs

APP_FILE, APP_VA, APP_SIZE = 0x84, 0x4000, 0x79A54


class Image:
    def __init__(self, path):
        self.data = Path(path).read_bytes()
        self.md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        self.md.skipdata = True

    def off(self, va):
        return va - APP_VA + APP_FILE

    def va(self, off):
        return off - APP_FILE + APP_VA

    def string_at(self, va):
        if not APP_VA <= va < APP_VA + APP_SIZE:
            return None
        start = self.off(va)
        end = self.data.find(b"\0", start)
        if end == -1 or not 3 <= end - start <= 160:
            return None
        raw = self.data[start:end]
        if not all(32 <= b < 127 or b in (9, 10, 13) for b in raw):
            return None
        return raw.decode("ascii").strip()

    def dis(self, va, length):
        for ins in self.md.disasm(self.data[self.off(va) : self.off(va) + length], va):
            note = ""
            m = re.match(r"ldr(?:\.w)? \w+, \[pc, #(0x[0-9a-f]+|\d+)\]", f"{ins.mnemonic} {ins.op_str}")
            if m:
                lit = ((ins.address + 4) & ~3) + int(m.group(1), 0)
                val = struct.unpack_from("<I", self.data, self.off(lit))[0]
                text = self.string_at(val)
                note = f"   ; ={val:#x}" + (f' "{text}"' if text else "")
            print(f"{ins.address:#08x}: {ins.mnemonic} {ins.op_str}{note}")

    def pointer_refs(self, va):
        out = []
        for value in (va | 1, va & ~1):
            needle = struct.pack("<I", value)
            idx = self.data.find(needle, APP_FILE)
            while idx != -1 and idx < APP_FILE + APP_SIZE:
                if idx % 2 == 0:
                    out.append(self.va(idx))
                idx = self.data.find(needle, idx + 1)
        return sorted(set(out))

    def call_refs(self, target):
        target &= ~1
        out = []
        for o in range(APP_FILE, APP_FILE + APP_SIZE - 4, 2):
            h1, h2 = struct.unpack_from("<HH", self.data, o)
            if (h1 & 0xF800) != 0xF000 or (h2 & 0xD000) not in (0xD000, 0x9000):
                continue
            s, j1, j2 = (h1 >> 10) & 1, (h2 >> 13) & 1, (h2 >> 11) & 1
            imm = (s << 24) | ((1 - (j1 ^ s)) << 23) | ((1 - (j2 ^ s)) << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
            if s:
                imm -= 1 << 25
            if ((self.va(o) + 4 + imm) & ~1) == target:
                out.append((self.va(o), "bl" if (h2 & 0xD000) == 0xD000 else "b.w"))
        return out

    def strings(self, pattern):
        rx = re.compile(pattern)
        for m in re.finditer(rb"[\x20-\x7e]{4,}", self.data):
            text = m.group().decode()
            if rx.search(text):
                va = self.va(m.start())
                print(f"{va:#x} {text[:140]!r} refs={[hex(r) for r in self.pointer_refs(va)[:4]]}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default=os.environ.get("WSM02_STOCK_PATH"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dis"); d.add_argument("va"); d.add_argument("length", nargs="?", default="0x80")
    x = sub.add_parser("xref"); x.add_argument("va")
    s = sub.add_parser("str"); s.add_argument("pattern")
    args = ap.parse_args()
    if not args.image:
        sys.exit("pass --image or set WSM02_STOCK_PATH")
    img = Image(args.image)
    if args.cmd == "dis":
        img.dis(int(args.va, 16), int(args.length, 0))
    elif args.cmd == "xref":
        va = int(args.va, 16)
        print("calls:", [(hex(a), k) for a, k in img.call_refs(va)])
        print("pointers:", [hex(a) for a in img.pointer_refs(va)])
    else:
        img.strings(args.pattern)


if __name__ == "__main__":
    main()
