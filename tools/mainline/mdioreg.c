/* mdioreg.c -- read and write a PHY's registers through the kernel's MDIO bus, with no libc.
 *
 *   mdioreg IF PHY               registers 0-7 and 16-25 of the PHY at address PHY
 *   mdioreg IF PHY REG           one register, printed as a hex number
 *   mdioreg IF PHY REG VALUE     written, then read back and printed
 *
 * SIOCGMIIREG / SIOCSMIIREG with the netdev's name in the ifreq (what mii-tool does); the
 * PHY must be attached, i.e. the interface open.  A static aarch64 program of a few KiB for the rescue image
 * of the HG680-KF, where a base64 copy of it can be typed on the console:
 *
 *   docker run --rm -v "$PWD:/w" hg680-mainline-build gcc -static -nostdlib -O2 \
 *       -o /w/work/mainline/evidence/rescue/mdioreg /w/tools/mainline/mdioreg.c
 */
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long u64;
typedef long i64;

#define AF_INET 2
#define SOCK_DGRAM 1
#define SIOCGMIIREG 0x8948
#define SIOCSMIIREG 0x8949

/* aarch64: socket 198, ioctl 29, write 64, exit 93 */
static i64 sys6(i64 n, i64 a, i64 b, i64 c, i64 d, i64 e, i64 f)
{
	register i64 x8 asm("x8") = n;
	register i64 x0 asm("x0") = a;
	register i64 x1 asm("x1") = b;
	register i64 x2 asm("x2") = c;
	register i64 x3 asm("x3") = d;
	register i64 x4 asm("x4") = e;
	register i64 x5 asm("x5") = f;
	asm volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5)
		     : "memory", "cc");
	return x0;
}

struct mii_ioctl_data {
	u16 phy_id;
	u16 reg_num;
	u16 val_in;
	u16 val_out;
};

/* gcc turns the loops below into calls of these */
void *memset(void *d, int c, u64 n)
{
	char *p = d;

	while (n--)
		*p++ = (char)c;
	return d;
}

void *memcpy(void *d, const void *s, u64 n)
{
	char *p = d;

	while (n--)
		*p++ = *(const char *)s++;
	return d;
}

u64 strlen(const char *s)
{
	u64 n = 0;

	while (s[n])
		n++;
	return n;
}

static u64 slen(const char *s)
{
	u64 n = 0;

	while (s[n])
		n++;
	return n;
}

static void out(const char *s)
{
	sys6(64, 1, (i64)s, slen(s), 0, 0, 0);
}

static void outhex(u32 v, int digits)
{
	char b[12];
	int i;

	for (i = digits - 1; i >= 0; i--) {
		u32 d = (v >> (i * 4)) & 15;
		b[digits - 1 - i] = d < 10 ? '0' + d : 'a' + d - 10;
	}
	b[digits] = 0;
	out(b);
}

static u64 tonumber(const char *s)
{
	u64 v = 0;

	if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X'))
		s += 2;
	while (*s) {
		char c = *s++;
		v *= 16;
		if (c >= '0' && c <= '9')
			v += c - '0';
		else if (c >= 'a' && c <= 'f')
			v += c - 'a' + 10;
		else if (c >= 'A' && c <= 'F')
			v += c - 'A' + 10;
	}
	return v;
}

/* one register access: an ifreq -- the interface's name, then the MII data at offset 16
 * (if_mii), which is how dev_ioctl finds the netdev and its PHY */
static i64 mii(int fd, const char *ifname, u16 phy, u16 reg, u16 val, int write)
{
	char req[24];
	struct mii_ioctl_data *m = (struct mii_ioctl_data *)(req + 16);
	i64 r;

	memset(req, 0, sizeof req);
	for (u64 i = 0; ifname[i] && i < 15; i++)
		req[i] = ifname[i];
	m->phy_id = phy;
	m->reg_num = reg;
	m->val_in = val;
	m->val_out = 0;
	r = sys6(29, fd, write ? SIOCSMIIREG : SIOCGMIIREG, (i64)req, 0, 0, 0);
	if (r < 0)
		return r;
	return m->val_out;
}

/* the one register read, printed as "reg=value" or "reg=err<N>"; 0 when read */
static int one(int fd, const char *ifname, u16 phy, int reg)
{
	i64 v = mii(fd, ifname, phy, reg, 0, 0);

	outhex(reg, 2);
	out("=");
	if (v < 0) {
		out("err");
		outhex((u32)-v, 1);
	} else {
		outhex((u32)v, 4);
	}
	return v < 0;
}

int cmain(int argc, char **argv)
{
	int fd, bad = 0;
	u64 phy, reg, val;

	if (argc < 3) {
		out("mdioreg IF PHY [REG [VALUE]]\n");
		return 2;
	}
	phy = tonumber(argv[2]);
	fd = (int)sys6(198, AF_INET, SOCK_DGRAM, 0, 0, 0, 0);
	if (fd < 0) {
		out("no socket\n");
		return 1;
	}
	if (argc == 3) {
		out("phy ");
		outhex((u32)phy, 1);
		out(":");
		for (int k = 0; k < 8; k++) {
			out(" ");
			bad |= one(fd, argv[1], phy, k);
		}
		for (int k = 16; k < 26; k++) {
			out(" ");
			bad |= one(fd, argv[1], phy, k);
		}
		out("\n");
	} else {
		reg = tonumber(argv[3]);
		if (argc > 4) {
			val = tonumber(argv[4]);
			i64 r = mii(fd, argv[1], phy, reg, val, 1);

			out("write ");
			outhex((u32)reg, 2);
			out("=");
			outhex((u32)val, 4);
			out(r < 0 ? ": err\n" : ": ok\n");
			bad |= r < 0;
		}
		bad |= one(fd, argv[1], phy, reg);
		out("\n");
	}
	return bad ? 1 : 0;
}

__asm__(".globl _start\n"
	"_start:\n"
	"	ldr x0, [sp]\n"
	"	add x1, sp, 8\n"
	"	bl cmain\n"
	"	mov x8, #93\n"
	"	svc 0\n");
