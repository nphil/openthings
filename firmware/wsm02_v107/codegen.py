"""ARM Cortex-M4 Thumb compilation and linking helpers for WSM02 v104."""

import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from elftools.elf.elffile import ELFFile

_DEFAULT_ZIG = Path.home() / ".local" / "bin" / "zig"
ZIG_BIN = (
    os.environ.get("ZIG_BIN")
    or shutil.which("zig")
    or (str(_DEFAULT_ZIG) if _DEFAULT_ZIG.is_file() else "zig")
)
TARGET = [
    ZIG_BIN,
    "cc",
    "-target",
    "thumb-freestanding-none",
    "-mcpu=cortex_m4",
    "-mthumb",
]

CFLAGS = [
    "-mfloat-abi=soft",
    "-Oz",
    "-ffreestanding",
    "-fno-builtin",
    "-fno-unwind-tables",
    "-fno-stack-protector",
    "-fno-pic",
    "-fno-jump-tables",
    "-Wall",
    "-Wextra",
    "-Werror",
]


def extract(path, section):
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        sec = elf.get_section_by_name(section)
        if sec is None:
            raise ValueError(f"missing {section}")
        index = next(i for i, s in enumerate(elf.iter_sections()) if s.name == section)
        for name in (".rel" + section, ".rela" + section):
            if elf.get_section_by_name(name) is not None:
                raise ValueError(f"unresolved relocation in {name}")
        symbols = {
            s.name: int(s["st_value"]) & ~1
            for s in elf.get_section_by_name(".symtab").iter_symbols()
            if s["st_shndx"] == index and s.name
        }
        return sec.data(), symbols


def compile_c(path, section):
    with tempfile.TemporaryDirectory(prefix="wsm02-c-") as directory:
        obj = Path(directory) / "code.o"
        subprocess.run(
            TARGET + CFLAGS + ["-c", str(path), "-o", str(obj)],
            check=True,
            capture_output=True,
        )
        return extract(obj, section)


def compile_and_link(path, section, base_va, entry_symbol="yow_presence_hook", defsyms=(), cflags=()):
    """Compile C and link at exact Flash VA so Thumb callback pointers and .rodata resolve cleanly."""
    with tempfile.TemporaryDirectory(prefix="wsm02-link-") as directory:
        d = Path(directory)
        obj = d / "code.o"
        ld = d / "link.ld"
        elf_path = d / "linked.elf"
        ld.write_text(
            f"SECTIONS {{\n"
            f"  . = {base_va:#x};\n"
            f"  {section} : {{ KEEP(*({section}*)) KEEP(*(.text*)) KEEP(*(.rodata*)) }}\n"
            f"  /DISCARD/ : {{ *(.ARM.*) *(.comment) }}\n"
            f"}}\n"
        )
        subprocess.run(
            TARGET + CFLAGS + [*cflags, "-c", str(path), "-o", str(obj)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [ZIG_BIN, "ld.lld", "-T", str(ld), "-e", entry_symbol, str(obj), "-o", str(elf_path)]
            + [f"--defsym={name}={value:#x}" for name, value in defsyms],
            check=True,
            capture_output=True,
        )
        with elf_path.open("rb") as stream:
            elf = ELFFile(stream)
            for s in elf.iter_sections():
                if s.name in (".data", ".bss", ".sbss") and s["sh_size"] > 0:
                    raise ValueError(f"non-empty RAM section {s.name} in freestanding blob")
            sec = elf.get_section_by_name(section)
            if sec is None:
                raise ValueError(f"missing {section}")
            index = next(i for i, s in enumerate(elf.iter_sections()) if s.name == section)
            symbols = {
                s.name: (int(s["st_value"]) & ~1) - base_va
                for s in elf.get_section_by_name(".symtab").iter_symbols()
                if s["st_shndx"] == index and s.name
            }
            return sec.data(), symbols


def assemble(source):
    with tempfile.TemporaryDirectory(prefix="wsm02-asm-") as directory:
        asm, obj = Path(directory) / "code.S", Path(directory) / "code.o"
        asm.write_text(
            '.syntax unified\n.thumb\n.section .text.patch,"ax",%progbits\n' + source
        )
        subprocess.run(
            TARGET + ["-c", str(asm), "-o", str(obj)], check=True, capture_output=True
        )
        return extract(obj, ".text.patch")[0]


def thumb_bl(source, target):
    displacement = target - (source + 4)
    if displacement & 1 or not -(1 << 24) <= displacement < (1 << 24):
        raise ValueError("Thumb BL target out of range/alignment")
    enc = displacement & ((1 << 25) - 1)
    s, i1, i2 = (enc >> 24) & 1, (enc >> 23) & 1, (enc >> 22) & 1
    j1, j2 = 1 ^ i1 ^ s, 1 ^ i2 ^ s
    return struct.pack(
        "<HH",
        0xF000 | s << 10 | ((enc >> 12) & 0x3FF),
        0xD000 | j1 << 13 | j2 << 11 | ((enc >> 1) & 0x7FF),
    )


TRAP_HALFWORD = b"\xff\xde"  # udf #0xff: permanent fault if ever executed


def pack_sections(items, holes):
    """First-fit-decreasing placement of (name, size, align) items into [(start, end)] holes.

    Returns {name: address}; raises if something does not fit. Deterministic.
    """
    cursor = [start for start, _ in holes]
    placed = {}
    for name, size, align in sorted(items, key=lambda i: (-i[1], i[0])):
        for index, (start, end) in enumerate(holes):
            at = (cursor[index] + align - 1) & -align
            if at + size <= end:
                placed[name] = at
                cursor[index] = at + size
                break
        else:
            raise ValueError(f"no hole fits {name} ({size} bytes)")
    return placed, cursor


def link_into_holes(path, holes, defsyms=(), cflags=(), entry_symbol="yow_clip_feed"):
    """Compile C with one section per function/object and link every section at a hole address.

    holes: [(start, end)] flash ranges. defsyms: (name, address) pairs resolved by the linker
    (Thumb functions need the low bit set). Returns (blobs, symbols, used) where blobs maps
    address to bytes, symbols maps name to address and used lists the bytes used per hole.
    """
    with tempfile.TemporaryDirectory(prefix="wsm02-holes-") as directory:
        d = Path(directory)
        obj, ld, elf_path = d / "code.o", d / "link.ld", d / "linked.elf"
        subprocess.run(
            TARGET + CFLAGS + ["-ffunction-sections", "-fdata-sections", *cflags, "-c", str(path), "-o", str(obj)],
            check=True,
            capture_output=True,
        )
        items = []
        with obj.open("rb") as stream:
            elf = ELFFile(stream)
            for s in elf.iter_sections():
                if not s["sh_flags"] & 2:  # SHF_ALLOC
                    continue
                if s.name.startswith(".ARM."):
                    continue
                if s["sh_size"] == 0:
                    continue
                if s.name in (".data", ".bss") or s.name.startswith((".data.", ".bss.")):
                    raise ValueError(f"RAM section {s.name} in hole code")
                items.append((s.name, int(s["sh_size"]), max(int(s["sh_addralign"]), 1)))
        placed, cursor = pack_sections(items, holes)
        lines = ["SECTIONS {"]
        # Address order keeps the ELF load segments monotonic when functions span multiple holes.
        for index, (name, _size, _align) in enumerate(sorted(items, key=lambda item: placed[item[0]])):
            lines.append(f"  .h{index} {placed[name]:#x} : {{ KEEP(*({name})) }}")
        lines += ["  /DISCARD/ : { *(.ARM.*) *(.comment) }", "}"]
        ld.write_text("\n".join(lines) + "\n")
        args = [ZIG_BIN, "ld.lld", "-T", str(ld), "-e", entry_symbol, str(obj), "-o", str(elf_path)]
        args += [f"--defsym={name}={value:#x}" for name, value in defsyms]
        subprocess.run(args, check=True, capture_output=True)
        blobs, symbols = {}, {}
        with elf_path.open("rb") as stream:
            elf = ELFFile(stream)
            names = {}
            for index, s in enumerate(elf.iter_sections()):
                if s.name.startswith(".h") and s.name[2:].isdigit():
                    blobs[int(s["sh_addr"])] = bytes(s.data())
                    names[index] = s
            for sym in elf.get_section_by_name(".symtab").iter_symbols():
                if sym["st_shndx"] in names and sym.name:
                    symbols[sym.name] = int(sym["st_value"]) & ~1
        used = [cursor[i] - holes[i][0] for i in range(len(holes))]
        return blobs, symbols, used
