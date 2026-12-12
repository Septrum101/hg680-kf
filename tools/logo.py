#!/usr/bin/env python3
"""The boot logo of the stock U-Boot (the `logo` partition, mmcblk0p11, 10 MiB): look into such
an image, build a new one, and check one the way U-Boot will read it.

    logo.py info IMAGE...                 # what the image holds (backups, flash-package files)
    logo.py unpack IMAGE OUT.jpg          # write the logo JPEG out
    logo.py make --image PIC | --jpeg FILE [--out FILE] [--width W --height H]
                                          # [--fit cover|contain|stretch] [--background "#rrggbb"]
                                          # [--quality 92] [--sampling 420] [--partition 10M]
    logo.py check IMAGE [--partition 10M] # what U-Boot checks; exit 1 on a problem

What U-Boot 2022.07 of this box does with the partition (read from p_fastboot.bin, linked at
0xC00000 — pdm_read_logo_param / pdm_read_logo_data / logo_main / ShowGraphicFirstFrameLogo):

  * the first 8 KiB are a parameter DB: "###\\0", u32 length (must be <= 0x2000), then items of
    name[32] + u32 size + data; it needs the table LOGO_TABLE { LOGO_KEY_FLAG = 1 (else no logo),
    LOGO_KEY_LEN = L } (an invalid header makes it try the `logobak` partition instead);
  * LOGO_KEY_LEN + 0x2000 bytes are read from offset 0 and the JPEG is taken at offset 0x2000,
    L bytes long (L must be > 0x14);
  * the JPEG is decoded by the hardware (jpgd; the serial log then prints
    "hard in <w> <h> out <w> <h>") and shown on the HDMI layer (1920x1080): a 1280x720
    picture is scaled x1.5, which is the one size known to come out right — 1920x1080 is
    decoded but drawn wrong, bigger ones do not fit the decode block (`check` says so);
  * the U-Boot variable `logo=0` switches the logo off.

`make` reproduces the stock layout: the same 128-byte header (only LOGO_KEY_LEN differs), the
JPEG at 0x2000, zeros up to the partition size.  Pillow is needed for `make --image` only:
`uv run --with pillow python tools/logo.py make --image ...`.
"""
import argparse
import struct
import sys

HDR_REGION = 0x2000                 # the header is read as the first 8 KiB, the JPEG starts here
STOCK_JPEG_END = 0x2211F            # the stock partition keeps old logo bytes up to here
PARTITION = 10 * 1024 * 1024
MAGIC = b"###\0"
# The decoded picture does not come from the malloc heap (that is only 6 MiB + 64 KiB and holds the
# partition data): it goes into a block of the display driver's reserve pool that is taken at init
# and never resized — 0x2fa000 = 3,121,152 bytes (the pool's list at the prompt, 2026-12-06, with
# the decoded 1920x1080 test picture at its base).  Layout: luma with its stride aligned to 64,
# 1 KiB, then chroma at half the luma size (YUV 4:2:0, 1.5 bytes per pixel).  The stock 1280x720
# takes 1.35 MiB of it and 1920x1080 2.97 MiB (9 KiB spare); 1920x1088 or 3840x2160 would run past
# the block, i.e. the decoder would write off its end.
DECODE_BLOCK = 0x2FA000
# the decoder's input check (JpegCheckResolutionSupport): 32 .. 8192 per side
MIN_SIDE, MAX_SIDE = 32, 8192


def decode_need(w, h, length):
    """bytes of the decode block the picture needs (length is only for the signature's sake)"""
    stride = (w + 63) & ~63
    return 0x400 + stride * h * 3 // 2


def items(buf, start, end):
    """items of name[32] + u32 size + data, as DB_GetTableByName walks them (while offset < end)"""
    out = []
    off = start
    while off < end:
        if off + 36 > len(buf):
            raise ValueError("item header at %#x runs past the buffer" % off)
        name = buf[off:off + 32].split(b"\0")[0]
        (size,) = struct.unpack_from("<I", buf, off + 32)
        out.append((off, name.decode("latin1"), size, off + 36))
        off += 36 + size
    return out


def parse_header(d):
    """mirror of db_get_db_from_mem + DB_GetTableByName + db_get_key_by_name; returns a dict or
    raises ValueError with what U-Boot would reject"""
    if len(d) < 8 or d[:3] != b"###":
        raise ValueError("no '###' magic (U-Boot: ERR: DB_GetDBFromMem, falls back to logobak)")
    (dblen,) = struct.unpack_from("<I", d, 4)
    if dblen > HDR_REGION:
        raise ValueError("DB length %d > %#x" % (dblen, HDR_REGION))
    tables = items(d, 8, dblen)
    table = [it for it in tables if it[1] == "LOGO_TABLE"]
    if not table:
        raise ValueError("no LOGO_TABLE (ERR: DB_GetTableByName!)")
    toff, _, tsize, tdata = table[0]
    keys = {}
    for off, name, size, data in items(d, tdata, tdata + tsize):
        keys[name] = d[data:data + size]
    if "LOGO_KEY_FLAG" not in keys or "LOGO_KEY_LEN" not in keys:
        raise ValueError("LOGO_TABLE without LOGO_KEY_FLAG/LOGO_KEY_LEN")
    flag = struct.unpack("<I", keys["LOGO_KEY_FLAG"][:4])[0]
    length = struct.unpack("<I", keys["LOGO_KEY_LEN"][:4])[0]
    return {"dlen": dblen, "tables": tables, "keys": keys, "flag": flag, "length": length}


def jpeg_info(j):
    """the little a decoder driver insists on: SOF type, size, sampling, restart interval, tables"""
    info = {"sof": None, "w": None, "h": None, "sampling": None, "dri": 0, "eoi": None,
            "markers": [], "precision": None, "components": None}
    if len(j) < 4 or j[:2] != b"\xff\xd8":
        info["error"] = "no SOI"
        return info
    i = 2
    while i + 2 <= len(j):
        if j[i] != 0xFF:
            info["error"] = "marker expected at %#x" % i
            break
        m = j[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m == 0xD9:
            info["eoi"] = i + 2
            break
        if m == 0x00 or m == 0x01 or m == 0xD8 or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        if i + 4 > len(j):
            info["error"] = "marker %02X cut off at %#x" % (m, i)
            break
        (ln,) = struct.unpack_from(">H", j, i + 2)
        seg = j[i + 4:i + 2 + ln]
        info["markers"].append("%02X" % m)
        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            prec, h, w, nc = struct.unpack_from(">BHHB", seg, 0)
            info.update(sof=m, precision=prec, w=w, h=h, components=nc,
                        sampling=[(seg[7 + 3 * k] >> 4, seg[7 + 3 * k] & 15) for k in range(nc)])
        elif m == 0xDD:
            info["dri"] = struct.unpack(">H", seg[:2])[0]
        if m == 0xDA:
            # entropy-coded data: FF only as FF 00, restart markers, or the next marker
            k = i + 2 + ln
            while k + 1 < len(j):
                if j[k] == 0xFF and j[k + 1] != 0x00 and not 0xD0 <= j[k + 1] <= 0xD7:
                    break
                k += 2 if j[k] == 0xFF else 1
            i = k
            continue
        i += 2 + ln
    s = info["sampling"]
    if s and len(s) == 3:
        if s[1] == (1, 1) and s[2] == (1, 1):
            info["subsampling"] = {(2, 2): "4:2:0", (2, 1): "4:2:2", (1, 2): "4:4:0", (1, 1): "4:4:4",
                                   (4, 1): "4:1:1", (1, 4): "4:1:4"}.get((s[0][0], s[0][1]), "?")
        else:
            info["subsampling"] = "irregular %s" % (s,)
    return info


def describe(path):
    d = open(path, "rb").read()
    print("%s: %d bytes" % (path, len(d)))
    try:
        h = parse_header(d)
    except ValueError as e:
        print("  header: REJECTED by U-Boot's parser — %s" % e)
        return
    for off, name, size, data in h["tables"]:
        print("  table @%#x %-12s size %#x" % (off, name, size))
        if name == "LOGO_TABLE":
            for koff, kname, ksize, kdata in items(d, data, data + size):
                val = struct.unpack("<I", d[kdata:kdata + min(ksize, 4)])[0] if ksize == 4 else None
                print("      key @%#x %-14s size %#x = %s" % (koff, kname, ksize, hex(val) if val is not None else "..."))
    print("  LOGO_KEY_FLAG = %d, LOGO_KEY_LEN = %d (%#x)" % (h["flag"], h["length"], h["length"]))
    end = HDR_REGION + h["length"]
    j = d[HDR_REGION:end]
    ji = jpeg_info(j)
    if ji.get("error"):
        print("  data at %#x: not a JPEG (%s)" % (HDR_REGION, ji["error"]))
    else:
        print("  JPEG at %#x: SOF%d %dx%d precision %d, %d components, %s, restart interval %d, EOI at %#x%s"
              % (HDR_REGION, ji["sof"] - 0xC0, ji["w"], ji["h"], ji["precision"], ji["components"],
                 ji.get("subsampling"), ji["dri"], ji["eoi"], " (== LOGO_KEY_LEN)" if ji["eoi"] == h["length"] else ""))
    nz = [i for i in range(end, len(d)) if d[i]]
    if nz:
        print("  %d non-zero bytes after the logo data (%#x..%#x): not read by U-Boot" % (len(nz), nz[0], nz[-1]))


def unpack(path, out):
    d = open(path, "rb").read()
    h = parse_header(d)
    open(out, "wb").write(d[HDR_REGION:HDR_REGION + h["length"]])
    print("wrote %s (%d bytes)" % (out, h["length"]))


def build_header(length):
    """the stock 128-byte header with LOGO_KEY_LEN = length"""
    flag = struct.pack("<I", 1)
    length = struct.pack("<I", length)
    table = b"LOGO_KEY_FLAG".ljust(32, b"\0") + struct.pack("<I", 4) + flag + \
        b"LOGO_KEY_LEN".ljust(32, b"\0") + struct.pack("<I", 4) + length
    header = b"LOGO_TABLE".ljust(32, b"\0") + struct.pack("<I", len(table)) + table
    return MAGIC + struct.pack("<I", 8 + len(header)) + header


def make(args):
    if args.jpeg:
        jpeg = open(args.jpeg, "rb").read()
        if (args.width, args.height, args.fit, args.background) != (1280, 720, "cover", "#000000"):
            sys.exit("--width/--height/--fit/--background go with --image (a --jpeg is taken as it is)")
    else:
        try:
            from PIL import Image
        except ImportError:
            sys.exit("Pillow is missing: uv run --with pillow python tools/logo.py make --image ...")
        img = Image.open(args.image)
        w, h = args.width, args.height
        if args.fit != "stretch":
            scale = max(w / img.width, h / img.height) if args.fit == "cover" else min(w / img.width, h / img.height)
            size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
            if size != img.size:
                img = img.resize(size, Image.LANCZOS)
        if args.fit == "cover":
            left, top = (img.width - w) // 2, (img.height - h) // 2
            img = img.crop((left, top, left + w, top + h))
        elif args.fit == "contain":
            bg = Image.new("RGB", (w, h), tuple(int(args.background[i:i + 2], 16) for i in (1, 3, 5)))
            bg.paste(img.convert("RGB"), ((w - img.width) // 2, (h - img.height) // 2))
            img = bg
        img = img.convert("RGB")
        import io
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=args.quality, subsampling={420: 2, 422: 1, 444: 0}[args.sampling],
                 progressive=False, optimize=False, restart_markers=False)
        jpeg = buf.getvalue()
    out = args.out or "logo.img"
    part = args.partition
    total = HDR_REGION + len(jpeg)
    if total > part:
        sys.exit("JPEG (%d bytes) + %#x does not fit the partition (%d bytes)" % (len(jpeg), HDR_REGION, part))
    if len(jpeg) <= 0x14:
        sys.exit("JPEG too short")
    image = bytearray(part)
    image[:len(build_header(len(jpeg)))] = build_header(len(jpeg))
    image[HDR_REGION:total] = jpeg
    open(out, "wb").write(image)
    ji = jpeg_info(jpeg)
    print("wrote %s: %d bytes, JPEG %dx%d %s SOF%d, LOGO_KEY_LEN = %d" %
          (out, len(image), ji["w"], ji["h"], ji.get("subsampling"), ji["sof"] - 0xC0, len(jpeg)))


def check(path, part):
    d = open(path, "rb").read()
    problems, notes = [], []
    if len(d) > part:
        problems.append("image is %d bytes, the partition is %d" % (len(d), part))
    try:
        h = parse_header(d)
    except ValueError as e:
        print("REJECTED: %s" % e)
        return 1
    if h["flag"] != 1:
        problems.append("LOGO_KEY_FLAG = %d, U-Boot shows no logo unless it is 1" % h["flag"])
    length = h["length"]
    end = HDR_REGION + length
    if end > len(d):
        notes.append("logo data runs %#x bytes past the end of the image (zeros there once written)" % (end - len(d)))
    if end > part:
        problems.append("LOGO_KEY_LEN %d + %#x exceeds the partition" % (length, HDR_REGION))
    if length <= 0x14:
        problems.append("LOGO_KEY_LEN %d <= 0x14: ShowGraphicFirstFrameLogo takes it as no logo" % length)
    j = d[HDR_REGION:min(end, len(d))]
    ji = jpeg_info(j)
    if ji.get("error"):
        problems.append("data at %#x is not a JPEG: %s" % (HDR_REGION, ji["error"]))
    else:
        if ji["sof"] != 0xC0:
            problems.append("SOF%d: not a baseline JPEG (stock is SOF0); the hardware decoder is only known to take baseline"
                            % (ji["sof"] - 0xC0))
        if ji["precision"] != 8:
            problems.append("precision %d, not 8" % ji["precision"])
        if ji["components"] != 3:
            problems.append("%d components, not 3 (YCbCr)" % ji["components"])
        if ji.get("subsampling") not in ("4:2:0", "4:2:2", "4:4:4"):
            problems.append("chroma sampling %s (stock is 4:2:0)" % ji.get("subsampling"))
        if ji["eoi"] != length:
            problems.append("JPEG ends at %s but LOGO_KEY_LEN = %d (they must match)" % (ji["eoi"], length))
        if ji["w"] is None:
            problems.append("no SOF")
        else:
            jw, jh = ji["w"], ji["h"]
            need = decode_need(jw, jh, length)
            if jw < MIN_SIDE or jh < MIN_SIDE or jw > MAX_SIDE or jh > MAX_SIDE:
                problems.append("%dx%d: the decoder's input check wants %d..%d per side" % (jw, jh, MIN_SIDE, MAX_SIDE))
            elif need > DECODE_BLOCK:
                problems.append("%dx%d needs %.0f KiB in the decode block, which is %d bytes: the decoder would "
                                "write past its end (never put such a picture on the box)" %
                                (jw, jh, need / 1024.0, DECODE_BLOCK))
            elif (jw, jh) == (1920, 1080):
                problems.append("1920x1080 decodes all right but is NOT shown right by this U-Boot (2026-12-06: "
                                "drawn 256 px left and 226 px up, the rest of the screen never drawn) — use "
                                "1280x720, which it scales x1.5")
            elif need > DECODE_BLOCK - 0x4000:
                notes.append("%dx%d needs %.0f KiB of the %d-byte decode block: fits with %d bytes to spare" %
                             (jw, jh, need / 1024.0, DECODE_BLOCK, DECODE_BLOCK - need))
            elif (jw, jh) != (1280, 720):
                notes.append("%dx%d: neither the stock 1280x720 nor 1920x1080 — shown through the 2D engine's "
                             "scaler, untested" % (jw, jh))
        if ji["dri"]:
            notes.append("restart interval %d (stock has none)" % ji["dri"])
        if length > 2 * 1024 * 1024:
            notes.append("logo is %.1f MiB; U-Boot mallocs LOGO_KEY_LEN + 8 KiB" % (length / 1048576))
    header = build_header(length)
    if d[:len(header)] != header:
        notes.append("header differs from the stock layout (same keys, so U-Boot reads it)")
    trailing = [i for i in range(min(end, len(d)), len(d)) if d[i]]
    if trailing and len(d) >= STOCK_JPEG_END:
        notes.append("%d non-zero bytes after the logo data up to %#x (U-Boot does not read them)" % (len(trailing), trailing[-1]))
    print("%s: LOGO_KEY_FLAG = %d, LOGO_KEY_LEN = %d, %s %dx%d %s — %s" %
          (path, h["flag"], length, "SOF%d" % (ji["sof"] - 0xC0) if ji["sof"] else "?", ji["w"] or 0, ji["h"] or 0,
           ji.get("subsampling"), "OK" if not problems else "PROBLEMS"))
    for n in notes:
        print("  note: " + n)
    for p in problems:
        print("  PROBLEM: " + p)
    return 1 if problems else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info"); p.add_argument("images", nargs="+")
    p = sub.add_parser("unpack"); p.add_argument("image"); p.add_argument("out")
    p = sub.add_parser("make")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--image"); src.add_argument("--jpeg")
    p.add_argument("--out")
    p.add_argument("--width", type=int, default=1280); p.add_argument("--height", type=int, default=720)
    p.add_argument("--fit", choices=("cover", "contain", "stretch"), default="cover")
    p.add_argument("--background", default="#000000")
    p.add_argument("--quality", type=int, default=92)
    p.add_argument("--sampling", type=int, choices=(420, 422, 444), default=420)
    p.add_argument("--partition", type=lambda s: int(s[:-1]) * {"M": 1048576, "K": 1024}[s[-1]] if s[-1] in "MK" else int(s),
                   default=PARTITION)
    p = sub.add_parser("check"); p.add_argument("image")
    p.add_argument("--partition", type=lambda s: int(s[:-1]) * {"M": 1048576, "K": 1024}[s[-1]] if s[-1] in "MK" else int(s),
                   default=PARTITION)
    args = ap.parse_args()
    if args.cmd == "info":
        for path in args.images:
            describe(path)
    elif args.cmd == "unpack":
        unpack(args.image, args.out)
    elif args.cmd == "make":
        make(args)
    elif args.cmd == "check":
        sys.exit(check(args.image, args.partition))


if __name__ == "__main__":
    main()
