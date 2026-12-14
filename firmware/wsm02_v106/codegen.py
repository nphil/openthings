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


def compile_and_link(path, section, base_va, entry_symbol="yow_presence_hook"):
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
            TARGET + CFLAGS + ["-c", str(path), "-o", str(obj)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [ZIG_BIN, "ld.lld", "-T", str(ld), "-e", entry_symbol, str(obj), "-o", str(elf_path)],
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
