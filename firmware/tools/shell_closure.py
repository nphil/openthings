#!/usr/bin/env python3
"""Offline closure of the stock WSM02 v6201 UART shell (read-only analysis).

Finds every function that is reachable only from the UART console commands, i.e. code
that cannot run on a mat without a console cable. Method (all offline, on the stock image):

1. References: every Thumb `bl`/`b.w` target, every aligned 32-bit word that points into
   code, and every `movw`+`movt` pair that builds a code address.
2. Function starts are the referenced code addresses; a function runs to the next one.
3. Seeds: the 55 command handlers (table below), the shell start `0x26170` and its stack
   allocator `0x26114`. Sources that belong to the shell: the command table and the single
   gated call `0x77C8`.
4. Reachable set = everything referenced from the extents of reachable functions. Then drop,
   until nothing changes, every function that has a reference from outside the set.

Usage: shell_closure.py [--image PATH] [--json] [--check START:END ...]
  --check reports, for each region, every reference that enters it from outside the region
  (a clean region has only the command table entries listed).
"""

import argparse
import json
import os
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs

APP_FILE, APP_VA, APP_SIZE = 0x84, 0x4000, 0x79A54
CODE_END = 0x5DB00
TABLE = (0x41E0, 0x43A0)
GATE_SITE = 0x77C8
SHELL_START, SHELL_ALLOC = 0x26170, 0x26114


class Closure:
    def __init__(self, data):
        self.data = data
        self.refs = []  # (source_va, target_va)
        self._collect()
        self.starts = sorted({t for _, t in self.refs})
        self.handlers = [
            struct.unpack_from("<I", self.data, self.off(TABLE[0] + 8 * i + 4))[0] & ~1
            for i in range((TABLE[1] - TABLE[0]) // 8)
        ]

    def off(self, va):
        return va - APP_VA + APP_FILE

    def _code(self, va):
        return APP_VA <= va < CODE_END

    def _collect(self):
        d = self.data
        base, size = APP_FILE, APP_SIZE
        # bl / b.w
        for o in range(base, base + size - 4, 2):
            h1, h2 = struct.unpack_from("<HH", d, o)
            if (h1 & 0xF800) != 0xF000 or (h2 & 0xD000) not in (0xD000, 0x9000):
                continue
            s, j1, j2 = (h1 >> 10) & 1, (h2 >> 13) & 1, (h2 >> 11) & 1
            imm = (s << 24) | ((1 - (j1 ^ s)) << 23) | ((1 - (j2 ^ s)) << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
            if s:
                imm -= 1 << 25
            src = o - APP_FILE + APP_VA
            tgt = (src + 4 + imm) & ~1
            if self._code(tgt):
                self.refs.append((src, tgt))
        # 32-bit words that point into code
        for o in range(base, base + size - 3, 4):
            v = struct.unpack_from("<I", d, o)[0]
            if self._code(v & ~1) and v & 1:
                self.refs.append((o - APP_FILE + APP_VA, v & ~1))
        # movw/movt pairs
        for o in range(base, base + size - 8, 2):
            h1, h2, h3, h4 = struct.unpack_from("<HHHH", d, o)
            if (h1 & 0xFBF0) == 0xF240 and (h3 & 0xFBF0) == 0xF2C0 and (h2 >> 8) & 0xF == (h4 >> 8) & 0xF:
                lo = ((h1 & 0xF) << 12) | ((h1 >> 10 & 1) << 11) | ((h2 >> 12 & 7) << 8) | (h2 & 0xFF)
                hi = ((h3 & 0xF) << 12) | ((h3 >> 10 & 1) << 11) | ((h4 >> 12 & 7) << 8) | (h4 & 0xFF)
                v = (hi << 16) | lo
                if self._code(v & ~1):
                    self.refs.append((o - APP_FILE + APP_VA, v & ~1))

    def func_of(self, va):
        lo, hi = 0, len(self.starts)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.starts[mid] <= va:
                lo = mid + 1
            else:
                hi = mid
        return self.starts[lo - 1] if lo else None

    def extent(self, start):
        i = self.starts.index(start)
        end = self.starts[i + 1] if i + 1 < len(self.starts) else CODE_END
        return start, end

    def owned_source(self, src):
        return TABLE[0] <= src < TABLE[1] or GATE_SITE <= src < GATE_SITE + 4

    def compute(self):
        by_func = {}
        into = {}
        for src, tgt in self.refs:
            into.setdefault(tgt, []).append(src)
            if not self.owned_source(src):
                f = self.func_of(src)
                if f is not None:
                    by_func.setdefault(f, set()).add(tgt)
        seeds = set(self.handlers) | {SHELL_START, SHELL_ALLOC}
        seeds &= set(self.starts)
        reach, todo = set(seeds), list(seeds)
        while todo:
            f = todo.pop()
            for t in by_func.get(f, ()):
                if t not in reach:
                    reach.add(t)
                    todo.append(t)
        # a reference from the middle of a function counts as a reference to its start
        changed = True
        while changed:
            changed = False
            for f in sorted(reach):
                for src in into.get(f, ()):
                    if self.owned_source(src):
                        continue
                    owner = self.func_of(src)
                    if owner not in reach:
                        reach.discard(f)
                        changed = True
                        break
        return sorted(reach)

    def regions(self, funcs):
        out, cur = [], None
        for f in funcs:
            s, e = self.extent(f)
            if cur and cur[1] == s:
                cur[1] = e
                cur[2] += 1
            else:
                if cur:
                    out.append(tuple(cur))
                cur = [s, e, 1]
        if cur:
            out.append(tuple(cur))
        return out

    def entering(self, start, end):
        """References into [start, end) from outside it."""
        return sorted(
            (src, tgt)
            for src, tgt in self.refs
            if start <= tgt < end and not start <= src < end
        )


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default=os.environ.get("WSM02_STOCK_PATH"))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", nargs="*", default=[])
    args = ap.parse_args()
    if not args.image:
        sys.exit("pass --image or set WSM02_STOCK_PATH")
    c = Closure(Path(args.image).read_bytes())
    funcs = c.compute()
    regions = c.regions(funcs)
    total = sum(c.extent(f)[1] - c.extent(f)[0] for f in funcs)
    if args.json:
        print(json.dumps({"functions": len(funcs), "bytes": total, "regions": [[hex(s), hex(e), n] for s, e, n in regions]}))
    else:
        print(f"{len(funcs)} exclusive functions, {total} bytes (extent upper bound)")
        for s, e, n in sorted(regions, key=lambda r: r[0] - r[1])[:12]:
            print(f"  {s:#07x}..{e:#07x} {e - s:5d} B {n} functions")
    for spec in args.check:
        s, e = (int(x, 16) for x in spec.split(":"))
        print(f"into {s:#x}:{e:#x} from outside:")
        for src, tgt in c.entering(s, e):
            print(f"  {src:#x} -> {tgt:#x}")


if __name__ == "__main__":
    main()
