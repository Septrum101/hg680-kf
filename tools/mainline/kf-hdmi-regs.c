// SPDX-License-Identifier: GPL-2.0-only
/*
 * HG680-KF: a fragment that tools/mainline/build.sh appends to KD's hi3798mv320-hdmi.c (it is
 * not a file of the kernel tree on its own): the transmitter's registers in debugfs, for
 * bring-up on a new sink or board.
 *
 *   /sys/kernel/debug/dri/N/hdmi-regs      N = the minor of "hi3798mv320-vdp" (1 with lima)
 *
 * Reading lists them, one "<block> <offset> <value>" per line (crg lines name the register).
 * Writing "<block> <offset> <value>" or "crg <name> <value>" changes one.  Blocks: tx, video,
 * audio, packets, phy, aon (offsets within the windows of the device tree) and crg (hpll0,
 * hpll1, hd0, tx, phy, vdp; lock is read only).  Root only; the changes last until the next
 * link setup, which programs most of them anew.
 */

static const struct {
	const char *name;
	unsigned int member, size;
} mv320_hdmi_blocks[] = {
	{ "tx", 0, 0x134 }, { "video", 1, 0x1ac }, { "audio", 2, 0x54 },
	{ "packets", 3, 0x284 }, { "phy", 4, 0xc0 }, { "aon", 5, 0x64 },
};

static const struct {
	unsigned int offset;
	const char *name;
	bool writable;
} mv320_hdmi_crg[] = {
	{ CRG_HPLL0, "hpll0", true }, { CRG_HPLL1, "hpll1", true }, { CRG_HD0, "hd0", true },
	{ CRG_TX, "tx", true }, { CRG_PHY, "phy", true }, { CRG_PLL_LOCK, "lock", false },
	{ CRG_VDP, "vdp", true },
};

static void __iomem *mv320_hdmi_block(struct mv320_hdmi *hdmi, const char *name,
				      unsigned int *size)
{
	void __iomem *bases[] = { hdmi->tx, hdmi->video, hdmi->audio, hdmi->packets, hdmi->phy,
				  hdmi->aon };
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(mv320_hdmi_blocks); i++)
		if (sysfs_streq(name, mv320_hdmi_blocks[i].name)) {
			*size = mv320_hdmi_blocks[i].size;
			return bases[mv320_hdmi_blocks[i].member];
		}
	return NULL;
}

static int mv320_hdmi_regs_show(struct seq_file *s, void *v)
{
	struct mv320_hdmi *hdmi = s->private;
	unsigned int b, i, size, value;

	for (b = 0; b < ARRAY_SIZE(mv320_hdmi_blocks); b++) {
		void __iomem *base = mv320_hdmi_block(hdmi, mv320_hdmi_blocks[b].name, &size);

		for (i = 0; i < size; i += 4) {
			if (b == 0 && i == DDC_OUT)
				continue;          /* reading it pops the receive FIFO */
			seq_printf(s, "%s %03x %08x\n", mv320_hdmi_blocks[b].name, i,
				   readl(base + i));
		}
	}
	for (i = 0; i < ARRAY_SIZE(mv320_hdmi_crg); i++)
		if (!regmap_read(hdmi->crg, mv320_hdmi_crg[i].offset, &value))
			seq_printf(s, "crg %s %08x\n", mv320_hdmi_crg[i].name, value);
	return 0;
}

static int mv320_hdmi_regs_open(struct inode *inode, struct file *file)
{
	return single_open(file, mv320_hdmi_regs_show, inode->i_private);
}

static ssize_t mv320_hdmi_regs_write(struct file *file, const char __user *user, size_t size,
				     loff_t *pos)
{
	struct mv320_hdmi *hdmi = file_inode(file)->i_private;
	char buf[64], block[16];
	unsigned int off, value, block_size;
	void __iomem *base;
	int i, n;

	if (!size || size >= sizeof(buf) || copy_from_user(buf, user, size))
		return -EINVAL;
	buf[size] = '\0';
	n = sscanf(buf, "%15s %x %x", block, &off, &value);
	if (!n)
		return -EINVAL;
	base = mv320_hdmi_block(hdmi, block, &block_size);
	if (base) {
		if (n != 3 || off >= block_size || off % 4)
			return -EINVAL;
		writel(value, base + off);
		return size;
	}
	for (i = 0; i < ARRAY_SIZE(mv320_hdmi_crg); i++)
		if (mv320_hdmi_crg[i].writable && sysfs_streq(block, mv320_hdmi_crg[i].name)) {
			if (n != 2 || sscanf(buf, "%*s %x", &value) != 1)
				return -EINVAL;
			regmap_write(hdmi->crg, mv320_hdmi_crg[i].offset, value);
			return size;
		}
	return -EINVAL;
}

static const struct file_operations mv320_hdmi_regs_fops = {
	.owner = THIS_MODULE,
	.open = mv320_hdmi_regs_open,
	.read = seq_read,
	.write = mv320_hdmi_regs_write,
	.llseek = seq_lseek,
	.release = single_release,
};

void mv320_hdmi_debugfs_init(struct mv320_hdmi *hdmi, struct dentry *root)
{
	debugfs_create_file("hdmi-regs", 0600, root, hdmi, &mv320_hdmi_regs_fops);
}
