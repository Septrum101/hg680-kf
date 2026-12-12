#!/usr/bin/env python3
"""Pack the HG680-KF rescue kernel as the stock U-Boot boots it from the recovery partition.

How the partition is read (2026-12-07, the disassembly of work/emmc-backup/p_fastboot.bin,
`work/logo/uboot-asm-c50000-c72000.txt`): when the board key (GPIO5_2) is held at power-on or
the bootloader message in misc says boot-recovery, U-Boot loads the ATF from the `atf`
partition to 0x8020000, reads the whole `recovery` partition to 0x02000000 and runs
`bootm 0x2004000`: the legacy uImage header sits 16 KiB (one Android page) into the
partition, and bootm copies the payload to the load address the header names when it is not
there already.  That copy is what the stock image does too (its header says 0x02000000) and
what this one asks for as well -- with 0x01FE0000, so that the payload comes to lie exactly
as in a normal boot of the kfboot partition (the layout KD verified, tools/mainline/pack_arm64
of work/mainline/repo): the payload is the KD uImage body, and after the copy

    0x01FDFFC0  (the 64 bytes the copy skips: nothing is put here)
    0x01FE0000  entry shim (AArch64), byte for byte the one of a normal boot (KD's): x0 = DTB
                address, x1..x3 = 0, x4 = Image address, br x4 -- nothing else
    0x01FE1000  the DTB
    0x02000000  the kernel Image (2 MiB aligned, as arm64 needs)

In the partition (0x02000000) that is:

    0x02000000  one page (16 KiB): an Android boot image header (v0) that describes what
                follows -- kernel = the uImage, at 0x02004000 -- so that a reader of that
                header too finds a consistent picture; at +0x800 a text that says what this is
    0x02004000  legacy uImage header (64 bytes): load = entry = 0x01FE0000
    0x02004040  the payload = what is copied: shim, the DTB at +0x1000, the Image at +0x20000

Why not run it where it lies (load = entry = 0x02004040, no copy)?  Tried first, on
2026-12-07, with a shim that also wrote the five FEPHY registers: dead after BL31's two lines,
cause not isolated (those writes most likely wrote the values that were there already -- U-Boot's
own network commands set the registers --, and that first Image was never started any other way).
What is measured is this: a write that changes one of the registers while the Ethernet MAC has
been used stops a CPU for good (the same evening, `devmem 0xf8a223bc w 0x11` on a working eth0:
RCU stalls, only a power cycle helps) -- so they have no business in a shim that runs right
after a TFTP.  Two more attempts that evening, with probe shims, died without a character, the
second of them already with this copy; they are explained since 2026-12-08: both began with a
hand-typed `msr vbar_el1` whose encoding was unallocated (op0 = 2) -- an undefined instruction
at EL2, where BL31 enters the shim, with no vector table to catch it.  With KD's shim and
nothing else changed: the kernel starts 0.3 s after the hand-off.  The stock bootcmd gets away
with the registers because it writes them at power-on, before anything else; the rescue system
does the same from its init, before eth0 is ever opened (tools/mainline/kf-rescue:
fephy_wake) -- and then has the kernel's GMAC driver probed again (fephy_reprobe), because
that driver looks for the PHY once, at boot, when the PHY is still in reset.  So the shim here
has nothing in it that KD's does not have, and the copy is the
road the stock firmware takes on every boot -- and took on this box (the stock kernel after
"Loading Kernel Image" in work/uart/vendorboot-04.log .. -07.log; the memmove it goes through
copies forward when the load address is below the payload, as here).

The partition is 38,912 sectors (19 MiB); the Image may be 19,775,424 bytes at most.

    python3 kf_pack_recovery.py --image Image --dtb BOARD.dtb --out DIR --version TEXT
                                                                 [--kind release|plain|trace|guard]

The other kinds are probes (kf_rescue.py test --boot KIND), and they say on the console what
they do: '0' as their first instruction after the branch (silence after BL31 then means that
the shim does not run at all), then before and after each of the writes, then K before the
Image.  plain has no writes: is it the writes?  trace has them.  guard has them too and first
installs a small exception table ('V' once it is there), so that a write that faults at EL2
prints X and is skipped instead of hanging the box.  The hand-off puts the shim at EL2
(spsr 0x3C5): the table's register is VBAR_EL2, the handlers use ELR_EL2, and an SError taken
at the current EL with its own stack goes to +0x380 of the table.

Writes DIR/recovery.img (padded to 512 bytes), DIR/shim.dis (the shim disassembled, by
objdump when there is one) and DIR/recovery.json (addresses, sizes, hashes).  The kernel's
command line is not packed here: it is built into the Image (CONFIG_CMDLINE_FORCE).
"""

import argparse
import hashlib
import json
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

PAGE = 0x4000
PART_ADDR = 0x02000000                        # where U-Boot reads the recovery partition
HEADER_ADDR = PART_ADDR + PAGE                # 0x02004000: the legacy uImage header (bootm 0x2004000)
PAYLOAD_ADDR = HEADER_ADDR + 0x40             # 0x02004040: the payload until bootm copies it
LOAD_ADDR = 0x01FE0000                        # load = entry in the header: where bootm copies it
SHIM_ADDR = LOAD_ADDR                         # 0x01FE0000: what BL31 enters
DTB_ADDR = 0x01FE1000                         # the payload's +0x1000 after the copy
IMAGE_ADDR = 0x02000000                       # 2 MiB aligned: the payload's +0x20000 after the copy
PART_SECTORS = 38912
SECTOR = 512
MAX_IMAGE = PART_SECTORS * SECTOR - (PAYLOAD_ADDR + (IMAGE_ADDR - SHIM_ADDR) - PART_ADDR)
# CRG 0xF8A22000 + 0xCC / 0xD0 / 0x388 / 0x3BC and GMAC 0xF9840000 + 0x300C: the FEPHY_INIT of
# tools/mainline/ramboot.py, the first five commands of the bootcmd on the box.
FEPHY = ((0xF8A220CC, 0x00000000), (0xF8A220D0, 0x00100010), (0xF8A22388, 0x00000001),
         (0xF8A223BC, 0x00000010), (0xF984300C, 0x0000001F))


def movz(rd, value, shift):
    """movz xD, #imm16, lsl #shift from a 32-bit value: the half that belongs to the shift."""
    return (0xD2800000 if shift == 0 else 0xF2A00000 if shift == 16 else 0xF2C00000) \
        | (((value >> shift) & 0xFFFF) << 5) | rd


UART = 0xF8B00000                         # the console's PL011: DR at +0, FR at +0x18 (bit 5 = TX FIFO full)
VBAR = 0x01FE0800                         # the exception table of kind guard: 2 KiB aligned, as VBAR_EL2 needs
KINDS = ("release", "plain", "trace", "guard")
# what the probes print (tools/mainline/kf_rescue.py reads it back off the console)
TRACE = {"0": "the shim is running: its first instruction after the branch",
         "V": "msr vbar_el2 done: the exception table is in place (kind guard only)",
         "1": "about to write the 1st register", "A": "the 1st write is done",
         "2": "about to write the 2nd register", "B": "the 2nd write is done",
         "3": "about to write the 3rd register", "C": "the 3rd write is done",
         "4": "about to write the 4th register", "D": "the 4th write is done",
         "5": "about to write the 5th register", "E": "the 5th write is done",
         "K": "all writes done: off to the Image",
         "X": "a synchronous exception at EL2 (skipped: the instruction is not retried)",
         "S": "an SError at EL2"}


def _mov_w6(char):
    return 0x52800000 | (ord(char) << 5) | 6


def _uart_base():
    return [movz(5, UART, 0), movz(5, UART, 16)]


def _putc():
    """w6's low byte to the console; x5 = the UART.  With the transmitter's own flag, so that it
    works after U-Boot (no FIFO) and after BL31 alike."""
    return [0xB94018A7,                   # ldr w7, [x5, #0x18]       FR
            0x36280000 | (2 << 5) | 7,    # tbz w7, #5, +2            TXFF clear: on to the store
            0x14000000 | ((-2) & 0x3FFFFFF),   # b the load
            0xB90000A6]                   # str w6, [x5]              DR


def _mark(char):
    """The instructions that print one character."""
    return [_mov_w6(char)] + _uart_base() + _putc()


def _sysreg(op0, op1, crn, crm, op2, rt, read=False):
    """MSR (or MRS with read) of an AArch64 system register.  Computed, never typed: the
    `msr vbar_el1, x5 = 0xD510C005` typed on 2026-12-07 was unallocated (op0 = 2, not 3), and
    at the EL the shim runs at (EL2) the register to write is VBAR_EL2 anyway."""
    return (0xD5300000 if read else 0xD5100000) | ((op0 - 2) << 19) | (op1 << 16) | (crn << 12) \
        | (crm << 8) | (op2 << 5) | rt


KD_SHIM = (0x580000C0, 0xAA1F03E1, 0xAA1F03E2, 0xAA1F03E3, 0x58000084, 0xD61F0080)
# ^ ldr x0, =DTB; mov x1..x3, xzr; ldr x4, =Image; br x4 -- work/mainline/repo/scripts/pack_arm64.py


def build_shim(dtb_addr, image_addr, kind="release"):
    """kind release: KD's entry shim, byte for byte (x0 = DTB address, x1..x3 = 0, x4 = Image
    address, br x4) -- the one of every normal boot.  It does not wake the FEPHY: the init of the
    rescue system does, before eth0 is opened, and probes the GMAC driver again afterwards
    (see the module docstring).

    The probes (kf_rescue.py test --boot KIND) print on the console what they do, each character
    as soon as it is true: '0' first of all (so that silence means the shim does not run, and
    not a write that failed), then around every write and before the branch.  plain has no
    write.  guard also installs a small exception table before anything else ('V' once it is in
    place), so that a write that faults at EL2 shows as X instead of hanging the box (nothing
    else could report it: the kernel has no vectors of its own yet, and the one BL31 leaves
    points at nothing).  The shim runs at EL2 (the hand-off's spsr is 0x3C5), so the table goes
    into VBAR_EL2 and the handlers keep ELR_EL2."""
    if kind == "release":
        return struct.pack("<6I2Q", *KD_SHIM, dtb_addr, image_addr)
    trace = kind != "release"
    guard = kind == "guard"
    head = [0x580000C0,              # ldr x0, =dtb_addr
            0xAA1F03E1,              # mov x1, xzr
            0xAA1F03E2,              # mov x2, xzr
            0xAA1F03E3,              # mov x3, xzr
            0x58000084,              # ldr x4, =image_addr
            0x1400000B]              # b the rest: PC-relative to the instruction itself (AArch64): 0x14 + 11 * 4 = 0x40
    body = []
    if trace:
        body += _mark("0")
    if guard:
        body += [movz(5, VBAR, 0), movz(5, VBAR, 16), _sysreg(3, 4, 12, 0, 0, 5)] + _mark("V")   # msr vbar_el2, x5
    for i, (address, value) in enumerate(FEPHY if kind != "plain" else ()):
        if trace:
            body += _mark("12345"[i])
        body += [movz(5, address, 0), movz(5, address, 16),
                 movz(6, value, 0), movz(6, value, 16),
                 0xB90000A6]        # str w6, [x5]
        if trace:
            body += _mark("ABCDE"[i])
    if trace:
        body += _mark("K")
    # ldr x4, =image_addr again (the writes took the register? no: they use x5 and x6; this is
    # the same load as in head, so that the code reads the same either way) and br x4
    tail = [0x58000044, 0xD61F0080]  # ldr x4, =+8 ; br x4
    code = struct.pack("<6I", *head) + struct.pack("<2Q", dtb_addr, image_addr)
    assert len(code) == 0x28
    code = code.ljust(0x40, b"\0") + struct.pack("<%dI" % len(body + tail), *(body + tail)) \
        + struct.pack("<Q", image_addr)
    if guard:
        # 16 vectors of 0x80 bytes up to the DTB.  Only two can be taken here: a synchronous
        # exception and an SError, both from this EL while it uses its own stack pointer (the
        # hand-off enters at EL2h with 0x3C5: DAIF is masked, an SError is not masked by it).
        # The handlers use no stack; the synchronous one steps over the instruction that took
        # the exception.
        vectors = [0] * 512
        sync = _mark("X") + [
            _sysreg(3, 4, 4, 0, 1, 7, read=True),   # mrs x7, elr_el2
            0x910010E7,                            # add x7, x7, #4
            _sysreg(3, 4, 4, 0, 1, 7),             # msr elr_el2, x7
            0xD69F03E0]                            # eret
        serror = _mark("S") + [0xD69F03E0]
        vectors[0x200 // 4:0x200 // 4 + len(sync)] = sync         # synchronous, current EL with SP_ELx
        vectors[0x380 // 4:0x380 // 4 + len(serror)] = serror     # SError, current EL with SP_ELx
        if len(code) > VBAR - SHIM_ADDR:
            raise SystemExit("the guard shim is %d bytes: more than the %d before its exception table"
                             % (len(code), VBAR - SHIM_ADDR))
        code = code.ljust(VBAR - SHIM_ADDR, b"\0") + struct.pack("<512I", *vectors)
    return code


def pack(image, dtb, version, cmdline, name, kind="release"):
    """The whole partition image.  kind: release (KD's shim, no writes: the init of the rescue
    system wakes the FEPHY), plain (writes' absence with console markers: is it the writes?),
    trace (the writes, with markers), guard (markers and an exception table) -- see build_shim."""
    shim = build_shim(DTB_ADDR, IMAGE_ADDR, kind)
    if len(shim) > DTB_ADDR - SHIM_ADDR:
        raise SystemExit("the shim does not fit before the DTB")
    payload = shim.ljust(DTB_ADDR - SHIM_ADDR, b"\0") + dtb.ljust(IMAGE_ADDR - DTB_ADDR, b"\0") + image
    header = bytearray(struct.pack(">7I4B32s", 0x27051956, 0, 1764547200, len(payload), SHIM_ADDR, SHIM_ADDR,
                                   zlib.crc32(payload) & 0xFFFFFFFF, 5, 22, 2, 0,
                                   name.encode("ascii")[:32].ljust(32, b"\0")))
    struct.pack_into(">I", header, 4, zlib.crc32(bytes(header)) & 0xFFFFFFFF)
    uimage = bytes(header) + payload
    part = android_page(uimage, version, cmdline) + uimage
    if len(part) > PART_SECTORS * SECTOR:
        raise SystemExit("the image is %d bytes, the partition is %d" % (len(part), PART_SECTORS * SECTOR))
    return part.ljust((len(part) + SECTOR - 1) // SECTOR * SECTOR, b"\0")


def android_page(uimage: bytes, version: str, cmdline: str) -> bytes:
    """Android boot image header v0 (one 16 KiB page) that says: kernel = uimage at 0x02004000."""
    head = bytearray(PAGE)
    # magic, kernel size/address, ramdisk size/address, second size/address, tags address,
    # page size, header version, os version (boot_img_hdr_v0 of system/core/mkbootimg/bootimg.h)
    struct.pack_into("<8s12I", head, 0, b"ANDROID!", len(uimage), HEADER_ADDR, 0, 0, 0, 0,
                     DTB_ADDR, PAGE, 0, 0, 0, 0)
    head[48:64] = b"kf-rescue".ljust(16, b"\0")
    head[64:64 + 512] = cmdline.encode("ascii")[:511].ljust(512, b"\0")
    sha = hashlib.sha1()
    sha.update(uimage)
    sha.update(struct.pack("<I", len(uimage)))
    # id[8]: the SHA-1 (20 bytes) with zeros up to the field's 32.  (2026-12-07: the bare digest
    # was assigned into the 32-byte field, which made the bytearray -- the page -- 12 bytes
    # shorter and everything after it land 11 bytes low; kf_rescue.py check caught it.)
    head[576:608] = sha.digest().ljust(32, b"\0")
    mark = version.encode("ascii")
    if len(mark) > 400:
        raise SystemExit("--version is longer than 400 bytes")
    head[0x800:0x800 + len(mark) + 1] = mark + b"\0"               # what cgi-bin/status shows
    if len(head) != PAGE:
        raise SystemExit("the header page came out %d bytes, not %d" % (len(head), PAGE))
    return bytes(head)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", required=True, type=Path)
    ap.add_argument("--dtb", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--version", required=True, help="a line of text at +0x800 of the image")
    ap.add_argument("--cmdline", default="", help="goes into the Android header's cmdline field (information only)")
    ap.add_argument("--name", default="KF rescue", help="the uImage's name (32 bytes)")
    ap.add_argument("--kind", default="release", choices=KINDS,
                    help="release: KD's shim, no writes (default); plain, trace and guard: "
                         "probes for kf_rescue.py test --boot")
    ap.add_argument("--objdump", default=shutil.which("objdump"))
    args = ap.parse_args()

    image = args.image.read_bytes()
    dtb = args.dtb.read_bytes()
    check_inputs(image, dtb, args.image, args.dtb)
    part = pack(image, dtb, args.version, args.cmdline, args.name, args.kind)
    shim = build_shim(DTB_ADDR, IMAGE_ADDR, args.kind)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "recovery.img").write_bytes(part)
    dis = "objdump not found: the shim was not disassembled\n"
    if args.objdump:
        with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as fp:
            fp.write(shim)
        try:
            r = subprocess.run([args.objdump, "-D", "-b", "binary", "-m", "aarch64",
                                "--adjust-vma=%#x" % SHIM_ADDR, fp.name],
                               capture_output=True, text=True, check=True)
            dis = "\n".join(line for line in r.stdout.splitlines() if line.strip()) + "\n"
        finally:
            Path(fp.name).unlink()
    (args.out / "shim.dis").write_text(dis, encoding="ascii")
    found = verify(part)                                   # what kf_rescue.py will ask of the file
    uimage = part[PAGE:PAGE + struct.unpack_from("<I", part, 8)[0]]
    info = {
        "version": args.version,
        "file": "recovery.img", "bytes": len(part), "sectors": len(part) // SECTOR,
        "partition_sectors": PART_SECTORS,
        "sha256": found["sha256"],
        "uimage": {"bytes": len(uimage), "in_partition": "%#010x" % HEADER_ADDR,
                   "load": "%#010x" % SHIM_ADDR, "entry": "%#010x" % SHIM_ADDR,
                   "crc32": "%08x" % (zlib.crc32(uimage) & 0xFFFFFFFF)},
        "image": {"bytes": len(image), "sha256": hashlib.sha256(image).hexdigest()},
        "dtb": {"bytes": len(dtb), "sha256": hashlib.sha256(dtb).hexdigest()},
        "addresses": {"partition": "%#010x" % PART_ADDR, "header": "%#010x" % HEADER_ADDR,
                      "payload_until_bootm_copies_it": "%#010x" % PAYLOAD_ADDR,
                      "shim": "%#010x" % SHIM_ADDR, "dtb": "%#010x" % DTB_ADDR,
                      "image": "%#010x" % IMAGE_ADDR},
        "fephy": ["%#x <- %#x" % (a, v) for a, v in FEPHY],
        "fephy_wakeup": "init of the rescue system (fephy_wake), before eth0 is opened; then the GMAC "
                        "driver is probed again (fephy_reprobe)" if args.kind == "release"
                        else "the shim (a probe)",
        "shim": args.kind,
    }
    (args.out / "recovery.json").write_text(json.dumps(info, indent=2) + "\n", encoding="ascii")
    print("recovery.img: %d bytes (%d sectors of the partition's %d), sha256 %s" % (
        len(part), len(part) // SECTOR, PART_SECTORS, found["sha256"]))
    print("uImage %d bytes (header at %#x, copied to %#x by bootm), Image %d bytes at %#x, DTB %d bytes at %#x"
          % (len(uimage), HEADER_ADDR, SHIM_ADDR, len(image), IMAGE_ADDR, len(dtb), DTB_ADDR))



def check_inputs(image, dtb, image_name, dtb_name):
    if len(image) < 64 or image[0x38:0x3C] != b"ARM\x64":
        raise SystemExit("%s has no ARM64 Image magic ('ARM\\x64' at 0x38)" % image_name)
    if len(dtb) < 40 or struct.unpack_from(">II", dtb) != (0xD00DFEED, len(dtb)):
        raise SystemExit("%s is not a DTB" % dtb_name)
    if len(dtb) > IMAGE_ADDR - DTB_ADDR:
        raise SystemExit("the DTB is %d bytes, more than the %d between the DTB and the Image" % (
            len(dtb), IMAGE_ADDR - DTB_ADDR))
    if len(image) > MAX_IMAGE:
        raise SystemExit("the Image is %d bytes, more than the %d that fit the 19 MiB partition in this "
                         "layout (0x%x of each payload lie before the Image)" % (
                             len(image), MAX_IMAGE, IMAGE_ADDR - SHIM_ADDR))


def verify(part: bytes):
    """What a recovery image of this packer has to look like (what tools/mainline/kf_rescue.py
    checks before it goes near the box).  Returns what it found, among it the kind of shim
    (release, plain, trace or guard); raises ValueError otherwise."""
    def bad(text):
        raise ValueError(text)

    if len(part) % SECTOR:
        bad("the image is %d bytes, not a multiple of 512" % len(part))
    before = PAGE + 64 + (IMAGE_ADDR - SHIM_ADDR)      # the bytes of the file before the Image
    if not before + 64 < len(part) <= PART_SECTORS * SECTOR:
        bad("the image is %d bytes: not between %d and the partition's %d" % (
            len(part), before + 64, PART_SECTORS * SECTOR))
    if part[:8] != b"ANDROID!":
        bad("no Android boot image magic at the start")
    kernel_size, kernel_addr, page_size = struct.unpack_from("<II", part, 8) + struct.unpack_from("<I", part, 36)
    if kernel_addr != HEADER_ADDR or page_size != PAGE or kernel_size > len(part) - PAGE:
        bad("the Android header does not describe a uImage at %#x with %d byte pages" % (HEADER_ADDR, PAGE))
    sha = hashlib.sha1()
    sha.update(part[PAGE:PAGE + kernel_size])
    sha.update(struct.pack("<I", kernel_size))
    if part[576:608] != sha.digest().ljust(32, b"\0"):
        bad("the Android header's id is not the one mkbootimg would compute")
    version = part[0x800:0x800 + 400].split(b"\0")[0].decode("ascii", "replace")
    if not version.startswith("KF-RESCUE"):
        bad("no KF-RESCUE line at +0x800 (found %r)" % version[:60])
    magic, hcrc, _, size, load, ep, dcrc = struct.unpack_from(">7I", part, PAGE)
    os_, arch, typ, comp = part[PAGE + 28:PAGE + 32]
    if magic != 0x27051956:
        bad("no legacy uImage magic at +0x4000")
    head = bytearray(part[PAGE:PAGE + 64])
    struct.pack_into(">I", head, 4, 0)
    if zlib.crc32(bytes(head)) & 0xFFFFFFFF != hcrc:
        bad("the uImage header's CRC is wrong")
    if size > len(part) - PAGE - 64:
        bad("the uImage header's size does not describe the file")
    if (load, ep) != (SHIM_ADDR, SHIM_ADDR):
        bad("the uImage is not load = entry = %#x" % SHIM_ADDR)
    if (os_, arch, typ, comp) != (5, 22, 2, 0):
        bad("the uImage is not an uncompressed ARM64 Linux kernel image")
    if zlib.crc32(part[PAGE + 64:PAGE + 64 + size]) & 0xFFFFFFFF != dcrc:
        bad("the uImage payload's CRC is wrong")
    # the shim byte for byte as this packer writes it, of one of its kinds
    room = DTB_ADDR - SHIM_ADDR
    area = part[PAGE + 64:PAGE + 64 + room]
    kinds = [kind for kind in KINDS if build_shim(DTB_ADDR, IMAGE_ADDR, kind).ljust(room, b"\0") == area]
    if not kinds:
        bad("the entry shim is not one this packer writes (%s)" % ", ".join(KINDS))
    if part[before + 0x38:before + 0x3C] != b"ARM\x64":
        bad("no ARM64 Image magic at +%#x" % (before + 0x38))
    if struct.unpack_from(">II", part, PAGE + 64 + room)[:1] != (0xD00DFEED,):
        bad("no DTB at the payload's +%#x" % room)
    return {"bytes": len(part), "sectors": len(part) // SECTOR, "version": version, "shim": kinds[0],
            "uimage_bytes": size + 64, "image_bytes": len(part) - before,
            "sha256": hashlib.sha256(part).hexdigest()}


if __name__ == "__main__":
    main()
