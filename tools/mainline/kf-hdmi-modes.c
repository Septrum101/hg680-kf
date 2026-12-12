// SPDX-License-Identifier: GPL-2.0-only
/*
 * HG680-KF: a fragment that tools/mainline/build.sh inserts into KD's hi3798mv320-hdmi.c
 * (it is not a file of the kernel tree on its own), in place of mv320_hdmi_find_mode: the
 * modes that are not in mv320_hdmi_modes.
 *
 * KD's driver carries four fixed rows and declares every other mode of a sink's EDID bad
 * (a 28C1Q: one accepted mode out of thirteen).  Any progressive mode with a pixel clock
 * from 25 to 340 MHz gets its clocks computed here; 8-bit RGB is sent, so the pixel clock is
 * the TMDS clock, and above 340 MHz (HDMI 2.0, scrambling) only the table's 4K60 rows exist.
 *
 * The numbers follow the vendor kernel of this box (Linux 4.9.118; evidence/hdmi-modes/ in
 * the project), which keeps one row per format (g_disp_format_param, 58 rows) and chooses the
 * channel divider from the format number:
 *
 *   HPLL   Fvco = 24 MHz * (fbdiv + frac / 2^24) / refdiv, Fout = Fvco / postdiv.
 *          HPLL0 = frac[23:0] | postdiv[26:24] | bit 28, HPLL1 = fbdiv[11:0] | refdiv[17:12]
 *          -- the fields hold the dividers themselves, not one less.  The rows keep Fout
 *          between 806.4 and 1546 MHz: 1188 MHz serves 1080p60 (/8) and 720p (/16), 864 MHz
 *          serves SD (/32).
 *   VDP    pixel clock = Fout / (4 * (1 + CRG 0x34c[28:24])); for the formats larger than
 *          2048x1200 (1920x1440, 2560x1440, 2560x1600, 4K) Fout / (2 * (1 + sel)) with CRG
 *          0xd8[19:18] = 3.  sel 0, 1, 3, 7 are the values the vendor uses.
 *   PHY    g_phy_div_cfg_tab, 8-bit rows, looked up by the TMDS clock.  The registers take
 *          one less than the table's divider (hal_hdmi_phy_tmds_set writes C - 1 to CRG
 *          0x110[8:6] and B - 1 to CRG 0x10c[13:10]):
 *            TMDS clock        C       B     divsel   PLL output
 *            25000..50000       8      10       3     32 x pixel clock
 *            50001..100000      4      10       2     16 x
 *            100001..200000     2      10       1      8 x
 *            200001..340000     1      10       0      4 x
 *          The transmitter runs at PLL output / C, four times the pixel clock on every
 *          row: the row picks the channel divider too, and the PLL lands between 800 and
 *          1600 MHz.  (The table's column A is 2*C and is written nowhere.  KD's row for
 *          148.5 MHz has 1 and 9: the third row.  2026-12-07: with A - 1 instead of C - 1
 *          every computed mode between 50 and 340 MHz stopped at "packets stable"; the
 *          3-bit register turned 15 into 7 for the lowest row, which is why those worked.)
 *          Drive and pre-emphasis (PHY 0x68, 0x74, 0x78) come from a second table with four
 *          clock ranges (chip type 4, which the MV320 is):
 *            25..100 MHz   0x619614  0x0000da04  0x20202003
 *            100..165      0x659654  0x0000da04  0x20202003
 *            165..340      0x69a69b  0x0002da04  0x20202003
 *          KD's rows differ from these (0x75d75d for 1080p60 with 0x74 = 0x2da00 and
 *          0x78 = 0x20202060, 0x79e79f for 4K30) and are what works on this box, so a
 *          computed mode gets those; kf_phy_vendor=1 takes the vendor's rows instead
 *          (hi3798mv320_drm.kf_phy_vendor=1, or /sys/module/hi3798mv320_drm/parameters/:
 *          the HDMI and the display driver are one built-in object).
 */

static unsigned int kf_phy_vendor;
module_param(kf_phy_vendor, uint, 0644);
MODULE_PARM_DESC(kf_phy_vendor,
		 "1: drive and pre-emphasis of the computed modes from the vendor kernel's table instead of KD's rows");

static const struct {
	u32 max_khz;
	u8 tmds_div, ssc_div, divsel;
} kf_hdmi_divs[] = {			/* tmds_div and ssc_div as written: the table's C and B, less one */
	{ 50000, 7, 9, 3 }, { 100000, 3, 9, 2 }, { 200000, 1, 9, 1 }, { 340000, 0, 9, 0 },
};

static const struct {
	u32 max_khz, drive, phy74, phy78;
} kf_hdmi_vendor_phy[] = {
	{ 100000, 0x619614, 0x0000da04, 0x20202003 },
	{ 165000, 0x659654, 0x0000da04, 0x20202003 },
	{ 340000, 0x69a69b, 0x0002da04, 0x20202003 },
};

static enum drm_mode_status kf_hdmi_mode_link(const struct drm_display_mode *mode,
					      struct mv320_hdmi_mode *link)
{
	unsigned int clock = mode->clock, base, div, fout, vco, postdiv, refdiv, rem, i, row;
	u32 fbdiv, frac;
	bool known = false;

	if (mode->flags & DRM_MODE_FLAG_INTERLACE)
		return MODE_NO_INTERLACE;		/* HD0 is programmed progressive only */
	if (mode->flags & DRM_MODE_FLAG_DBLSCAN)
		return MODE_NO_DBLESCAN;
	if (mode->flags & ~(DRM_MODE_FLAG_PHSYNC | DRM_MODE_FLAG_NHSYNC |
			    DRM_MODE_FLAG_PVSYNC | DRM_MODE_FLAG_NVSYNC))
		return MODE_BAD;			/* composite sync, no scanout */
	if (clock < 25000)
		return MODE_CLOCK_LOW;
	if (clock > kf_hdmi_divs[ARRAY_SIZE(kf_hdmi_divs) - 1].max_khz)
		return MODE_CLOCK_HIGH;
	*link = (struct mv320_hdmi_mode){
		.timing = *mode, .tmds_khz = clock, .computed = true,
		.vic = drm_match_cea_mode(mode),
	};

	/*
	 * The PHY's row follows from the TMDS clock, and the channel divider from the row: the
	 * transmitter runs at PLL output / C, four times the pixel clock, so the PLL is at 32,
	 * 16, 8 or 4 times the pixel clock (sel 7, 3, 1, 0).  Formats larger than 2048x1200 get
	 * half of those with CRG 0xd8[19:18] = 3, as the vendor's 1920x1440, 2560x1440 and
	 * 2560x1600 do; they have no divider for 25-50 MHz.
	 */
	base = mode->hdisplay > 2048 || mode->vdisplay > 1200 ? 2 : 4;
	for (row = 0; kf_hdmi_divs[row].max_khz < clock; row++)
		;
	div = 4 * (kf_hdmi_divs[row].tmds_div + 1);
	if (base == 2 && div == 32)
		return MODE_CLOCK_LOW;
	fout = div * clock;
	link->vdp_div = div / base - 1;
	link->hd0_div = base == 2 ? 3 : 0;

	/* A row of the table with this pixel clock on this scale is known to work: take it. */
	for (i = 0; i < ARRAY_SIZE(mv320_hdmi_modes); i++) {
		const struct mv320_hdmi_mode *row = &mv320_hdmi_modes[i];

		if (row->tmds_khz == clock && (row->hd0_div == 3) == (base == 2)) {
			link->hpll0 = row->hpll0;
			link->hpll1 = row->hpll1;
			link->ssc_div = row->ssc_div;
			link->tmds_div = row->tmds_div;
			link->phy_divsel = row->phy_divsel;
			link->drive = row->drive;
			known = true;
			break;
		}
	}
	if (!known) {
		/* The VCO at 852 MHz or more, as in the table; refdiv 3 below 1600 MHz. */
		postdiv = fout >= 850000 ? 1 : 2;
		vco = fout * postdiv;
		refdiv = vco >= 1600000 ? 1 : 3;
		fbdiv = div_u64_rem((u64)vco * refdiv, 24000, &rem);
		frac = div_u64(((u64)rem << 24) + 12000, 24000);
		if (frac == 1 << 24) {
			fbdiv++;
			frac = 0;
		}
		if (fbdiv < 20 || fbdiv > 360)		/* the bounds of the vendor's code */
			return MODE_BAD;
		link->hpll0 = frac | postdiv << 24 | BIT(28);
		link->hpll1 = fbdiv | refdiv << 12;
		link->tmds_div = kf_hdmi_divs[row].tmds_div;
		link->ssc_div = kf_hdmi_divs[row].ssc_div;
		link->phy_divsel = kf_hdmi_divs[row].divsel;
		link->drive = clock <= 165000 ? 0x0075d75d : 0x0079e79f;
	}
	if (kf_phy_vendor) {
		for (i = 0; kf_hdmi_vendor_phy[i].max_khz < clock; i++)
			;
		link->drive = kf_hdmi_vendor_phy[i].drive;
		link->phy74 = kf_hdmi_vendor_phy[i].phy74;
		link->phy78 = kf_hdmi_vendor_phy[i].phy78;
	} else {
		link->phy74 = 0x0002da00;
		link->phy78 = 0x20202060;
	}
	return MODE_OK;
}

static void kf_hdmi_log_link(struct mv320_hdmi *hdmi, const struct mv320_hdmi_mode *mode)
{
	const struct drm_display_mode *m = &mode->timing;
	u32 hpll0 = mode->hpll0, hpll1 = mode->hpll1;
	u64 vco = 24000ULL * (hpll1 & 0xfff) + ((24000ULL * (hpll0 & 0xffffff)) >> 24);

	dev_info(hdmi->dev,
		 "HDMI TX: computed link for " DRM_MODE_FMT " (%u kHz): pixel clock = PLL / %u, PLL = %llu kHz = 24 MHz * (%u + 0x%06x / 2^24) / %u / %u (HPLL0 0x%08x, HPLL1 0x%08x), CRG 0xd8[19:18] %u, TMDS divider %u, SSC divider %u, divsel %u, drive 0x%06x, PHY 0x74 0x%06x, 0x78 0x%08x, VIC %u\n",
		 DRM_MODE_ARG(m), m->clock, 4 * (1 + mode->vdp_div) >> (mode->hd0_div == 3),
		 div_u64(vco, ((hpll1 >> 12) & 0x3f) * ((hpll0 >> 24) & 7)), hpll1 & 0xfff,
		 hpll0 & 0xffffff, (hpll1 >> 12) & 0x3f, (hpll0 >> 24) & 7, hpll0, hpll1,
		 mode->hd0_div, mode->tmds_div, mode->ssc_div, mode->phy_divsel, mode->drive,
		 mode->phy74, mode->phy78, mode->vic);
}

/*
 * What the sink sees, from its SCDC registers: clock detected, the three channels locked
 * (Status_Flags_0, 0x40), ready (Status_Flags_1, 0x41), the character error count (Err_Detect_0,
 * 0x42).  The 28C1Q answers SCDC when it is calm (its HF-VSDB does not say so); a sink that does
 * not answer costs nothing here.  Read 200 ms after the link came up: a sink may not have locked
 * by then (the IOC 28C1Q had, on every mode tried).
 */
static void kf_hdmi_sink_status(struct mv320_hdmi *hdmi)
{
	u8 status[3];
	int ret;

	msleep(200);
	mutex_lock(&hdmi->ddc_lock);
	ret = mv320_ddc_transfer(hdmi, SCDC_ADDR, SCDC_STATUS_FLAGS_0, 0, status, 3, false);
	mutex_unlock(&hdmi->ddc_lock);
	if (ret) {
		dev_info(hdmi->dev, "HDMI TX: the sink did not answer SCDC (%d): no status of the link\n",
			 ret);
		return;
	}
	dev_info(hdmi->dev,
		 "HDMI TX: sink SCDC: status 0x%02x 0x%02x: clock %sdetected, channels locked %u%u%u%s; errors 0x%02x: count %s, checksum error %s, character errors %u\n",
		 status[0], status[1], status[0] & BIT(0) ? "" : "not ",
		 !!(status[0] & BIT(1)), !!(status[0] & BIT(2)), !!(status[0] & BIT(3)),
		 status[1] & BIT(0) ? ", ready for a mode change" : "",
		 status[2], status[2] & BIT(7) ? "valid" : "not counted",
		 status[2] & BIT(6) ? "yes" : "none", status[2] & 0xf);
}

enum drm_mode_status mv320_hdmi_find_mode(const struct drm_display_mode *mode,
					  struct mv320_hdmi_mode *link)
{
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(mv320_hdmi_modes); i++)
		if (mv320_mode_matches(mode, &mv320_hdmi_modes[i])) {
			*link = mv320_hdmi_modes[i];
			return MODE_OK;
		}
	return kf_hdmi_mode_link(mode, link);
}
