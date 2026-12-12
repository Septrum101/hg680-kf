#!/usr/bin/env python3
"""Runs ON the box (python3, root, nothing to install): the front LED of the HG680-KF as a small
daemon.  It needs the LED devices of the kernel, /sys/class/leds/red and /sys/class/leds/green
(the gpio-leds node of the board file: red is GPIO5_0, green is GPIO5_1, both lit by a low
level), and clears their triggers.

    kf-frontled.py [--interface eth0] [--red red] [--green green] [--link-only] [--ping HOST]
                   [--min-pps 10] [--flash-ms 40] [--max-flashes 12] [--once] [-v]

red     no usable network: no carrier, or a carrier but no address (ignored with --link-only),
        or --ping HOST does not answer
green   the network is usable; steady while less than --min-pps packets a second pass
blinks  with traffic the green light goes dark for --flash-ms a few times a second: once a
        second from --min-pps packets a second, once more per doubling of the traffic, up to
        --max-flashes (10-19 packets/s: 1, 20-39/s: 2, 40-79/s: 3 ... 20480/s and more: 12)

--once looks one time, prints what it would show and leaves the lights alone.
Nothing is written anywhere but the two brightness files.
"""
import argparse
import collections
import fcntl
import math
import os
import socket
import struct
import threading
import time

SIOCGIFADDR = 0x8915


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Net:
    """carrier, addresses and packet counters of one interface, from sysfs and /proc"""

    def __init__(self, name):
        self.name = name
        self.dir = "/sys/class/net/%s/" % name
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.last = self.counters()

    def read(self, what, default=None):
        try:
            with open(self.dir + what) as f:
                return int(f.read())
        except (OSError, ValueError):
            return default

    def carrier(self):
        return self.read("carrier", 0) == 1

    def addresses(self):
        """([IPv4 address], [global IPv6 addresses]) of the interface"""
        v4, v6 = [], []
        try:
            packed = struct.pack("256s", self.name[:15].encode())
            v4.append(socket.inet_ntoa(fcntl.ioctl(self.sock.fileno(), SIOCGIFADDR, packed)[20:24]))
        except OSError:
            pass
        try:
            with open("/proc/net/if_inet6") as f:
                for line in f:
                    p = line.split()
                    if len(p) >= 6 and p[5] == self.name and p[3] == "00":            # scope 00 = global
                        v6.append(socket.inet_ntop(socket.AF_INET6, bytes.fromhex(p[0])))
        except OSError:
            pass
        return v4, v6

    def counters(self):
        rx, tx = self.read("statistics/rx_packets"), self.read("statistics/tx_packets")
        return None if rx is None or tx is None else rx + tx

    def packets_since(self):
        """packets received and transmitted since the last call (None when the counters cannot be read)"""
        n = self.counters()
        if n is None:
            return None
        d = max(0, n - self.last)                     # a smaller counter: the interface restarted
        self.last = n
        return d


def checksum(data):
    data = data + b"\0" * (len(data) % 2)
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    total = (total & 0xFFFF) + (total >> 16)
    return (~(total & 0xFFFF) + (total >> 16)) & 0xFFFF


class Ping:
    """one ICMP echo request every interval seconds, in a thread of its own so that the lights keep
    their timing; ok is the verdict of the last round"""

    def __init__(self, host, interval, timeout):
        self.host, self.interval, self.timeout = host, interval, timeout
        self.ok = True                                # nothing has failed yet

    def run(self):
        while True:
            result = self.round()
            if result is not None:                    # None: the name did not resolve, keep the verdict
                self.ok = result
            time.sleep(self.interval)

    def round(self):
        try:
            dst = socket.getaddrinfo(self.host, None, socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)[0][4][0]
            s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
        except (OSError, IndexError):
            return None
        s.settimeout(self.timeout)
        ident, seq = os.getpid() & 0xFFFF, 1
        head = struct.pack("!BBHHH", 8, 0, 0, ident, seq)
        s.sendto(head[:2] + struct.pack("!H", checksum(head + b"kf-frontled")) + head[4:] + b"kf-frontled", (dst, 0))
        end = time.monotonic() + self.timeout
        try:
            while True:
                data, addr = s.recvfrom(4096)
                if addr[0] == dst and data[20] == 0 and data[24:28] == struct.pack("!HH", ident, seq):
                    return True                       # echo reply (type 0) to our request
                if time.monotonic() >= end:
                    return False
        except OSError:
            return False
        finally:
            s.close()


class Led:
    def __init__(self, name):
        try:
            with open("/sys/class/leds/%s/trigger" % name, "w") as f:
                f.write("none")                       # a trigger would write the brightness itself
        except OSError as exc:
            raise SystemExit("no LED device %r (/sys/class/leds/%s): %s" % (name, name, exc))
        self.path = "/sys/class/leds/%s/brightness" % name
        self.value = None

    def set(self, on):
        if on != self.value:
            with open(self.path, "w") as f:
                f.write("255" if on else "0")
            self.value = on


def flashes(pps, minimum, maximum):
    """flashes a second: one at the threshold, one more per doubling of the traffic, up to maximum"""
    if pps < minimum:
        return 0
    return min(maximum, 1 + int(math.log2(pps / minimum)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interface", default="eth0")
    ap.add_argument("--red", default="red")
    ap.add_argument("--green", default="green")
    ap.add_argument("--link-only", action="store_true", help="a carrier alone is a network: no address needed")
    ap.add_argument("--ping", help="HOST: the network only counts while HOST answers an echo request")
    ap.add_argument("--ping-interval", type=float, default=5)
    ap.add_argument("--ping-timeout", type=float, default=1)
    ap.add_argument("--min-pps", type=float, default=10, help="packets a second below which the light stays steady")
    ap.add_argument("--flash-ms", type=float, default=40, help="how long the green light goes dark per flash")
    ap.add_argument("--max-flashes", type=int, default=12)
    ap.add_argument("--hold", type=float, default=2, help="the state has to be stable this many seconds before the colour changes")
    ap.add_argument("--once", action="store_true", help="look one time, print it, change nothing")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--report", type=float, default=10, help="with -v: seconds between two report lines")
    a = ap.parse_args()

    net = Net(a.interface)
    pinger = None
    if a.ping:
        pinger = Ping(a.ping, a.ping_interval, a.ping_timeout)
        threading.Thread(target=pinger.run, daemon=True).start()
    if pinger:
        threading.Thread(target=pinger.run, daemon=True).start()
    red, green = (None, None) if a.once else (Led(a.red), Led(a.green))

    def network(now, cache):
        """usable network: carrier, and an address unless --link-only, and an answering --ping host"""
        if now - cache[0] >= 1:
            cache[0], cache[1] = now, any(sum(net.addresses(), []))
        return net.carrier() and (a.link_only or cache[1]) and (pinger is None or pinger.ok)

    if a.once:
        cache = [0.0, False]
        good = network(time.monotonic(), cache)
        v4, v6 = net.addresses()
        log("carrier %s, addresses %s, %d packets so far -> %s" % (
            "up" if net.carrier() else "down", v4 + v6 or "-", net.counters() or 0,
            "green (network usable)" if good else "red (no network)"))
        return

    colour, candidate, since = None, None, time.monotonic()  # what the lights show / the state waiting for --hold
    cache = [0.0, False]
    history = collections.deque()                      # (time, packets since the sample before) of the last second
    reported = 0.0

    def rate(now):
        """packets a second, from the samples the loop has taken in the last second"""
        d = net.packets_since()
        history.append((now, d or 0))
        while history and history[0][0] < now - 1.0:
            history.popleft()
        return sum(n for _, n in history)

    def idle(seconds):
        """sleep while the light is steady: nothing to time then.  Two wake-ups a second, because
        right after a sleep the CPU runs at its lowest frequency and every sysfs read costs a
        millisecond there (measured 2026-12-06: 1.9 % of a core at five wake-ups a second)"""
        time.sleep(seconds)

    red.set(True)
    while True:
        now = time.monotonic()
        good = network(now, cache)
        if good != candidate:
            candidate, since = good, now
        if colour is None or (good != colour and now - since >= a.hold):
            if good != colour:
                log("network", "up: green" if good else "down: red")
            colour = good
        pps = rate(now)
        n = flashes(pps, a.min_pps, a.max_flashes)
        if a.verbose and now - reported >= a.report:
            reported = now
            log("packets/s %d -> %d flashes/s" % (pps, n))
        red.set(not colour)
        if not colour:
            green.set(False)
            idle(0.5)
            continue
        if n == 0:
            green.set(True)
            idle(0.5)
            continue
        # one flash, then the rest of its period in the light, looking at the counters meanwhile
        green.set(False)
        time.sleep(a.flash_ms / 1000.0)
        green.set(True)
        light_until = time.monotonic() + max(0.0, 1.0 / n - a.flash_ms / 1000.0)
        while True:
            left = light_until - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(0.1, left))
            now = time.monotonic()
            if network(now, cache) != colour:      # the network changed: the main loop decides
                break
            if flashes(rate(now), a.min_pps, a.max_flashes) != n:
                break                              # the rate changed: the next period gets the new one


if __name__ == "__main__":
    main()
