#!/usr/bin/env python3
"""The stock firmware's /etc/key.xml as rc keymaps for the mainline kernel's rc0.

The Android build of this box loads every remote model FiberHome knows at once
(the vendor partition's /etc/key.xml -- the unpacked copy this script reads by default was under work/
fhupgrade-recovery/ until 2026-12-10, when it was moved out of the workspace: unpack p_vendor.bin
again with extract_ext4.py of the research folder, or pass --xml); the mainline IR driver carries only one of them,
`rc-fiberhome-hg680kd` (section fiberhome-key).  A key's value is the NEC frame as four bytes
least significant first: address, inverted address, command, inverted command.  Linux names a
frame by what its first two bytes look like: plain NEC when they are inverses (16-bit scancode
= address << 8 | command, the numbers KD's driver uses), NEC-X otherwise (24-bit scancode =
the first three bytes).  The Sichuan remote (sccmcc-key) sends 20 14 ...: NEC-X.

One toml file per model and one with all of them (the first model in ORDER wins where two
models give one scancode two names), for the box:

    ir-keytable -c -w FILE                 runtime only: gone at the next boot
    ir-keytable -c -p all -t               prints what any key press decodes to
    ir-keytable -c -w rc-kf-fiberhome-key.toml                  the driver's map back (this box has no
                                                                 /sys/class/rc/rc0/keymap_name)

    python3 tools/mainline/kf-irkeymap.py [--xml PATH] [--out DIR] [--list]
"""

import argparse
import collections
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Not in the workspace since 2026-12-10 (moved out at the user's wish): unpack p_vendor.bin again, or pass --xml.
DEFAULT_XML = ROOT / "work/fhupgrade-recovery/vendor/etc/key.xml"
DEFAULT_OUT = ROOT / "work/mainline/evidence/ir"
ORDER = ["sccmcc-key", "fiberhome-key", "cmcc-key", "ctc-key", "ctcblack-key", "goke-key"]
KEY = re.compile(r'<key value="(0x[0-9a-fA-F]+)"\s+name="([A-Za-z0-9_]+)"')
PROTOCOLS = ["nec", "nec-x", "nec32"]
VARIANT = ["nec", "necx", "nec32"]
# Names of the Android build that Linux does not have, and what they mean.
ALIAS = {"KEY_STAR": "KEY_NUMERIC_STAR", "KEY_POUND": "KEY_NUMERIC_POUND", "KEY_CHANNELBACK": "KEY_LAST",
         "KEY_RECALL": "KEY_LAST", "KEY_FUNCTION_M": "KEY_FN"}
UNMAPPED = ["KEY_SEEK"]
# logind (systemd 257, logind-button.c) treats KEY_POWER and KEY_POWER2 alike: "Power key pressed
# short." and then what HandlePowerKey says, poweroff by default.  This box cannot be switched off by
# software (it hangs at "reboot: Power down" until unplugged), so the remote's power key must never
# be either of them: it is KEY_EXIT, which nothing acts on unless it is bound somewhere.  Seen on the
# box 2026-12-07 18:08 (the power key as KEY_POWER2 switched it off) and 18:53 (uinput proof:
# work/mainline/evidence/ir/logind-power2-test.txt).
POWER_KEYS = ("KEY_POWER", "KEY_POWER2")


def frame(value):
    """(protocol, scancode) of a 32-bit key.xml value, or None when no NEC decoder takes it."""
    address, inv_address = value & 0xff, value >> 8 & 0xff
    command, inv_command = value >> 16 & 0xff, value >> 24 & 0xff
    if inv_command != command ^ 0xff:
        return None
    if address == inv_address:				# Linux takes equal pairs as a 32-bit scancode
        return 2, value
    if inv_address == address ^ 0xff:
        return 0, address << 8 | command
    return 1, address << 16 | inv_address << 8 | command


def parse(path):
    """{model: [(protocol, scancode, key, raw value)]}, in file order."""
    models = collections.OrderedDict()
    for model, body in re.findall(r"<([a-z]+-key)>(.*?)</\1>", path.read_text(encoding="utf-8"), flags=re.S):
        rows = []
        for raw, name in KEY.findall(body):
            note = ""
            key = ALIAS.get(name.upper(), name.upper())	# KEY_ and all: ir-keytable knows no other spelling
            if key in POWER_KEYS:				# logind switches the box off on both of them, see POWER_KEYS
                note = "power key (was " + key + ")"
                key = "KEY_EXIT"
            if key in UNMAPPED:
                rows.append((None, None, key, raw + " (no Linux key " + key + ")", ""))
                continue
            decoded = frame(int(raw, 16))
            rows.append((decoded[0], decoded[1], key, raw, note) if decoded else (None, None, key, raw, note))
        models[model] = rows
    return models


def one_model(rows):
    """Sorted (protocol, scancode, key, comment): the first name of a scancode wins, later ones
    go into the comment; frames no NEC decoder takes are left out."""
    table = collections.OrderedDict()
    for protocol, scancode, key, raw, note in rows:
        if protocol is None:
            continue
        if (protocol, scancode) not in table:
            table[protocol, scancode] = [key, [note] if note else []]
        elif key != table[protocol, scancode][0]:
            table[protocol, scancode][1].append(key)
    return [(p, s, key, "; ".join(("also " + o) if o.startswith("KEY_") else o for o in others))
            for (p, s), (key, others) in sorted(table.items())]


def toml(name, rows):
    """The layout of v4l-utils' rc_keymaps files: one [[protocols]] block per NEC kind, each with
    its own [protocols.scancodes] table (ir-keytable.c's parse_toml_protocol; strings in double
    quotes: its TOML reader is tomlc99)."""
    out = ["# generated by tools/mainline/kf-irkeymap.py: " + name,
           "# power keys are KEY_EXIT: logind switches this box off on KEY_POWER and KEY_POWER2 alike, and it cannot be switched off"]
    for kind in sorted({r[0] for r in rows}):
        out += ["", "[[protocols]]", 'name = "kf-%s"' % name, 'protocol = "nec"', 'variant = "%s"' % VARIANT[kind],
                "", "[protocols.scancodes]"]
        out += ['0x%0*x = "%s"%s' % (4 if p == 0 else 8 if p == 2 else 6, s, key, "\t# " + c if c else "")
                for p, s, key, c in rows if p == kind]
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xml", type=pathlib.Path, default=DEFAULT_XML)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--list", action="store_true", help="print the tables instead of writing files")
    args = ap.parse_args()

    models = parse(args.xml)
    missing = [m for m in ORDER if m not in models]
    if missing:
        sys.exit("%s has no section %s" % (args.xml, ", ".join(missing)))
    tables = collections.OrderedDict((m, one_model(models[m])) for m in ORDER)
    dropped = [(m, raw) for m in ORDER for protocol, _, _, raw, _ in models[m] if protocol is None]

    merged = collections.OrderedDict()
    for model in ORDER:
        for protocol, scancode, key, comment in tables[model]:
            if (protocol, scancode) not in merged:
                merged[protocol, scancode] = [key, comment]
            elif key != merged[protocol, scancode][0]:
                first = merged[protocol, scancode]
                first[1] = (first[1] + "; " if first[1] else "") + "%s has %s" % (model, key)
    tables["all"] = [(p, s, k, c) for (p, s), (k, c) in sorted(merged.items())]

    if args.list:
        for model, rows in tables.items():
            print("%s: %d keys" % (model, len(rows)))
            for protocol, scancode, key, comment in rows:
                print("  %-5s 0x%0*x %-16s %s" % (PROTOCOLS[protocol], 4 if protocol == 0 else 8 if protocol == 2 else 6,
                                                  scancode, key, comment))
        for model, raw in dropped:
            print("left out (%s): %s" % (model, raw))
        return

    args.out.mkdir(parents=True, exist_ok=True)
    for model, rows in tables.items():
        path = args.out / ("rc-kf-%s.toml" % model)
        path.write_text(toml(model, rows), encoding="utf-8")
        kinds = collections.Counter(PROTOCOLS[r[0]] for r in rows)
        print("%-26s %3d keys (%s)" % (path.name, len(rows), ", ".join("%s %d" % kv for kv in sorted(kinds.items()))))
    for model, raw in dropped:
        print("left out (%s): %s" % (model, raw))

if __name__ == "__main__":
    main()
