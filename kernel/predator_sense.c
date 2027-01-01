// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * predator_sense.c - Linux WMI driver for Acer Predator, Triton, and Nitro laptops
 *
 * Supports:
 * - AcerGamingFunction (7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56):
 *   - Power / thermal profiles (Predator/Triton OPERATING_MODE & Nitro SYSTEM_USAGE_MODE/COVERT)
 *   - 5-fan topology detection (CPU, SYS1, SYS2, GPU1, GPU2) & per-fan behavior/speed
 *   - hwmon sensors (CPU/GPU1/SYS/GPU2 temps, up to 5 fan RPMs & PWM controls)
 *   - Turbo LED, GPU mode (Misc 0x02), USB power-off charging (Misc 0x04),
 *     Boot sound / custom boot logo (Misc 0x06)
 *   - EC\ACPI1 4-zone RGB keyboard & leds classdev
 *   - EC\ACPI2 lightbar (SetGamingLEDBehavior, SetGamingRgbKb, SetGamingKBBacklight)
 *   - SMBIOS Type 172, WMI capabilities, and DMI device_info readouts
 * - APGeAction (61EF69EA-865C-4BC3-A502-A0DEBA0CB531) [optional]:
 *   - LCD Overdrive (0x10), Win Key Lock (0x02), 30s Backlight Timeout (0x80001/0x80002)
 * - APGeEvent (676AA15E-6A47-4D9F-A2CC-1E6D18D14026) [optional]:
 *   - Turbo/Mode hotkey input event + uevents for thermal, AC, battery boost, Type-C DP
 * - BatteryControl (79772EC5-04B1-4BFD-843C-61E7F77B6CC9) [optional]:
 *   - 80% battery charge limit (battery_charge_limit)
 */

#include <linux/acpi.h>
#include <linux/dmi.h>
#include <linux/hwmon.h>
#include <linux/input.h>
#include <linux/kernel.h>
#include <linux/leds.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_profile.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/types.h>
#include <linux/version.h>
#include <linux/wmi.h>

#define DRIVER_NAME			"predator_sense"

#define ACER_GAMING_WMI_GUID		"7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56"
#define ACER_APGE_ACTION_WMI_GUID	"61EF69EA-865C-4BC3-A502-A0DEBA0CB531"
#define ACER_APGE_EVENT_WMI_GUID	"676AA15E-6A47-4D9F-A2CC-1E6D18D14026"
#define ACER_BATTERY_WMI_GUID		"79772EC5-04B1-4BFD-843C-61E7F77B6CC9"

/* AcerGamingFunction WMI method IDs */
#define PS_WMI_SET_GAMING_PROFILE	1
#define PS_WMI_SET_GAMING_LED		2
#define PS_WMI_GET_GAMING_PROFILE	3
#define PS_WMI_GET_GAMING_LED		4
#define PS_WMI_GET_GAMING_SYS_INFO	5
#define PS_WMI_SET_GAMING_RGB_KB	6
#define PS_WMI_SET_LED_BEHAVIOR		10
#define PS_WMI_GET_LED_BEHAVIOR		11
#define PS_WMI_SET_LED_COLOR		12
#define PS_WMI_SET_FAN_BEHAVIOR		14
#define PS_WMI_GET_FAN_BEHAVIOR		15
#define PS_WMI_SET_FAN_SPEED		16
#define PS_WMI_GET_FAN_SPEED		17
#define PS_WMI_SET_KB_BACKLIGHT		20
#define PS_WMI_GET_KB_BACKLIGHT		21
#define PS_WMI_SET_MISC_SETTING		22
#define PS_WMI_GET_MISC_SETTING		23

/* GetGamingMiscSetting / SetGamingMiscSetting indices */
#define PS_MISC_GPU_MODE		0x02
#define PS_MISC_USB_CHARGING		0x04
#define PS_MISC_AUDIO_INVERT_CAP	0x05
#define PS_MISC_BOOT_SOUND_LOGO		0x06
#define PS_MISC_DGPU_MODE_CAP		0x09
#define PS_MISC_SUPPORTED_PROFILES	0x0A
#define PS_MISC_OPERATING_MODE		0x0B

/* APGeAction WMI method IDs & selectors */
#define PS_APGE_SET_FUNCTION		1
#define PS_APGE_GET_FUNCTION		2
#define PS_APGE_SEL_WIN_KEY		0x02ULL
#define PS_APGE_SEL_AC_STATUS		0x0AULL
#define PS_APGE_SEL_LCD_OVERDRIVE	0x10ULL
#define PS_APGE_SEL_BACKLIGHT_GET	0x80001ULL
#define PS_APGE_SEL_BACKLIGHT_SET	0x80002ULL

/* BatteryControl WMI method IDs */
#define PS_BAT_GET_HEALTH_STATUS	20
#define PS_BAT_SET_HEALTH_CONTROL	21

/* GetGamingSysInfo commands */
#define PS_SYSINFO_CONFIG		0x0000
#define PS_SYSINFO_BATTERY_BOOST	0x0002
#define PS_SYSINFO_CPU_TEMP		0x0101
#define PS_SYSINFO_CPU_FAN_RPM		0x0201
#define PS_SYSINFO_SYS_TEMP		0x0301
#define PS_SYSINFO_SYS1_FAN_RPM		0x0401
#define PS_SYSINFO_SYS1_ALT_RPM		0x0501
#define PS_SYSINFO_GPU1_FAN_RPM		0x0601
#define PS_SYSINFO_SYS2_FAN_RPM		0x0801
#define PS_SYSINFO_GPU2_FAN_RPM		0x0901
#define PS_SYSINFO_GPU1_TEMP		0x0A01
#define PS_SYSINFO_GPU2_TEMP		0x0B01

/* Fan behavior values */
#define PS_FAN_BEHAVIOR_AUTO		1
#define PS_FAN_BEHAVIOR_TURBO		2
#define PS_FAN_BEHAVIOR_CUSTOM		3

/* Fan bitmask positions for SetGamingFanBehavior / GetGamingFanBehavior */
#define PS_FAN_MASK_CPU			BIT(0)
#define PS_FAN_MASK_SYS1		BIT(1)
#define PS_FAN_MASK_SYS2		BIT(2)
#define PS_FAN_MASK_GPU1		BIT(3)
#define PS_FAN_MASK_GPU2		BIT(4)

/* Fan IDs for SetGamingFanSpeed / GetGamingFanSpeed */
#define PS_FAN_ID_CPU			1
#define PS_FAN_ID_SYS1			2
#define PS_FAN_ID_SYS2			3
#define PS_FAN_ID_GPU1			4
#define PS_FAN_ID_GPU2			5

/* SMBIOS Type 172 (Acer Gaming Capability) */
#define PS_SMBIOS_TYPE_ACER		172
#define PS_SMBIOS_MAX_RAW		64

/* Lightbar legacy off payload */
#define PS_LIGHTBAR_OFF_U64		0xFFF5000000000010ULL

enum ps_series {
	PS_SERIES_UNKNOWN = 0,
	PS_SERIES_PREDATOR,
	PS_SERIES_TRITON,
	PS_SERIES_NITRO,
};

enum ps_profile_table {
	PS_PROF_TABLE_PREDATOR = 0,
	PS_PROF_TABLE_NITRO,
	PS_PROF_TABLE_NITRO_COVERT,
};

enum ps_logical_mode {
	PS_MODE_ECO = 0,
	PS_MODE_QUIET,
	PS_MODE_BALANCED,
	PS_MODE_EXTREME,
	PS_MODE_TURBO,
	PS_MODE_COUNT
};

enum ps_fan_slot {
	PS_SLOT_CPU = 0,
	PS_SLOT_GPU1,
	PS_SLOT_SYS1,
	PS_SLOT_SYS2,
	PS_SLOT_GPU2,
	PS_FAN_SLOT_COUNT
};

struct ps_fan_desc {
	const char *name;
	const char *label;
	u32 mask_bit;
	u8 behavior_shift;
	u8 behavior_get_shift;
	u8 fan_id;
	u32 rpm_cmd;
	u32 rpm_alt_cmd;
};

static const struct ps_fan_desc ps_fans[PS_FAN_SLOT_COUNT] = {
	[PS_SLOT_CPU] = {
		.name = "cpu",
		.label = "CPU Fan",
		.mask_bit = PS_FAN_MASK_CPU,
		.behavior_shift = 0,
		.behavior_get_shift = 8,
		.fan_id = PS_FAN_ID_CPU,
		.rpm_cmd = PS_SYSINFO_CPU_FAN_RPM,
		.rpm_alt_cmd = PS_SYSINFO_SYS1_FAN_RPM,
	},
	[PS_SLOT_GPU1] = {
		.name = "gpu1",
		.label = "GPU1 Fan",
		.mask_bit = PS_FAN_MASK_GPU1,
		.behavior_shift = 6,
		.behavior_get_shift = 14,
		.fan_id = PS_FAN_ID_GPU1,
		.rpm_cmd = PS_SYSINFO_GPU1_FAN_RPM,
		.rpm_alt_cmd = 0,
	},
	[PS_SLOT_SYS1] = {
		.name = "sys1",
		.label = "SYS1 Fan",
		.mask_bit = PS_FAN_MASK_SYS1,
		.behavior_shift = 2,
		.behavior_get_shift = 10,
		.fan_id = PS_FAN_ID_SYS1,
		.rpm_cmd = PS_SYSINFO_SYS1_FAN_RPM,
		.rpm_alt_cmd = PS_SYSINFO_SYS1_ALT_RPM,
	},
	[PS_SLOT_SYS2] = {
		.name = "sys2",
		.label = "SYS2 Fan",
		.mask_bit = PS_FAN_MASK_SYS2,
		.behavior_shift = 4,
		.behavior_get_shift = 12,
		.fan_id = PS_FAN_ID_SYS2,
		.rpm_cmd = PS_SYSINFO_SYS2_FAN_RPM,
		.rpm_alt_cmd = 0,
	},
	[PS_SLOT_GPU2] = {
		.name = "gpu2",
		.label = "GPU2 Fan",
		.mask_bit = PS_FAN_MASK_GPU2,
		.behavior_shift = 8,
		.behavior_get_shift = 16,
		.fan_id = PS_FAN_ID_GPU2,
		.rpm_cmd = PS_SYSINFO_GPU2_FAN_RPM,
		.rpm_alt_cmd = 0,
	},
};

struct ps_mode_entry {
	const char *name;
	enum platform_profile_option pp_opt;
};

static const struct ps_mode_entry ps_logical_modes[PS_MODE_COUNT] = {
	[PS_MODE_ECO]      = { "eco",      PLATFORM_PROFILE_LOW_POWER },
	[PS_MODE_QUIET]    = { "quiet",    PLATFORM_PROFILE_QUIET },
	[PS_MODE_BALANCED] = { "balanced", PLATFORM_PROFILE_BALANCED },
	[PS_MODE_EXTREME]  = { "extreme",  PLATFORM_PROFILE_BALANCED_PERFORMANCE },
	[PS_MODE_TURBO]    = { "turbo",    PLATFORM_PROFILE_PERFORMANCE },
};

struct ps_data {
	struct wmi_device *wdev;
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
	struct device *ppdev;
#else
	struct platform_profile_handler pp_handler;
	bool pp_registered;
#endif
	struct device *hwmon_dev;
	struct led_classdev kbd_led;
	struct mutex lock;

	enum ps_series series;
	enum ps_profile_table profile_table;
	u8 mode_codes[PS_MODE_COUNT];
	u32 supported_profiles;
	u32 sysinfo_fan_mask;
	u32 dgpu_mode_cap;
	u32 audio_invert_cap;

	bool fan_present[PS_FAN_SLOT_COUNT];
	bool has_gpu2_temp;
	u8 cpu_fans;
	u8 sys_fans;
	u8 gpu_fans;

	bool smbios_t172_present;
	u8 smbios_t172_major;
	u8 smbios_t172_minor;
	u8 smbios_t172_raw[PS_SMBIOS_MAX_RAW];
	u8 smbios_t172_raw_len;
	u8 led_init_len;

	/* Optional capability flags */
	bool cap_turbo_led;
	bool cap_gpu_mode;
	bool cap_boot_sound_logo;
	bool cap_usb_charging;
	bool cap_lcd_overdrive;
	bool cap_win_key_lock;
	bool cap_kbd_timeout_30s;
	bool cap_battery_limit;

	/* Cached keyboard & lightbar state */
	u8 kbd_brightness;
	u8 kbd_mode;
	u8 kbd_speed;
	u8 kbd_direction;
	u8 kbd_color[3];
	u8 zone_colors[4][3];
	bool kbd_zones_active;
	bool kbd_timeout_30s;

	bool lightbar_on;
	u8 lightbar_mode;
	u8 lightbar_speed;
	u8 lightbar_brightness;
	u8 lightbar_color[3];
	u8 lightbar_zone_mask;
	u8 lightbar_behavior_bytes[16];
	u8 lightbar_behavior_len;
};

/* Global auxiliary WMI device pointers and locks */
static DEFINE_MUTEX(ps_aux_lock);
static DEFINE_MUTEX(ps_primary_lock);
static DEFINE_MUTEX(ps_apge_lock);
static DEFINE_MUTEX(ps_battery_lock);
static struct ps_data *ps_primary_data;
static struct wmi_device *ps_apge_action_wdev;
static struct wmi_device *ps_apge_event_wdev;
static struct wmi_device *ps_battery_wdev;
static struct input_dev *ps_event_input_dev;

/* ---- WMI Evaluation Helpers ---- */

static int ps_wmi_eval_raw(struct wmi_device *wdev, struct mutex *lock, u32 method_id,
			   const void *in_buf, size_t in_len,
			   u64 *out_val, u8 *out_bytes, size_t *out_len)
{
	struct acpi_buffer in = { in_len, (void *)in_buf };
	struct acpi_buffer out = { ACPI_ALLOCATE_BUFFER, NULL };
	union acpi_object *obj;
	acpi_status status;
	int ret = 0;

	if (!wdev)
		return -ENODEV;

	mutex_lock(lock);
	status = wmidev_evaluate_method(wdev, 0, method_id, &in, &out);
	mutex_unlock(lock);

	if (ACPI_FAILURE(status))
		return -EIO;

	obj = out.pointer;
	if (obj && (out_val || (out_bytes && out_len))) {
		if (obj->type == ACPI_TYPE_INTEGER) {
			if (out_val)
				*out_val = obj->integer.value;
			if (out_bytes && out_len) {
				size_t copy_len = min_t(size_t, *out_len, sizeof(u64));
				__le64 le = cpu_to_le64(obj->integer.value);

				memcpy(out_bytes, &le, copy_len);
				*out_len = copy_len;
			}
		} else if (obj->type == ACPI_TYPE_BUFFER) {
			if (out_val) {
				__le64 le = 0;
				size_t n = min_t(size_t, obj->buffer.length, sizeof(le));

				if (n == 0) {
					ret = -ENOMSG;
				} else {
					memcpy(&le, obj->buffer.pointer, n);
					*out_val = le64_to_cpu(le);
				}
			}
			if (!ret && out_bytes && out_len) {
				size_t copy_len = min_t(size_t, *out_len, obj->buffer.length);

				memcpy(out_bytes, obj->buffer.pointer, copy_len);
				*out_len = copy_len;
			}
		} else {
			ret = -ENOMSG;
		}
	}

	kfree(obj);
	return ret;
}

static int ps_wmi_eval_u32(struct ps_data *data, u32 method_id, u32 in_val, u64 *out_val)
{
	__le32 le_in = cpu_to_le32(in_val);

	return ps_wmi_eval_raw(data->wdev, &data->lock, method_id,
			       &le_in, sizeof(le_in), out_val, NULL, NULL);
}

static int ps_wmi_eval_u64(struct ps_data *data, u32 method_id, u64 in_val, u64 *out_val)
{
	__le64 le_in = cpu_to_le64(in_val);

	return ps_wmi_eval_raw(data->wdev, &data->lock, method_id,
			       &le_in, sizeof(le_in), out_val, NULL, NULL);
}

static int ps_wmi_eval_buf(struct ps_data *data, u32 method_id, const u8 *buf,
			   size_t len, u64 *out_val)
{
	return ps_wmi_eval_raw(data->wdev, &data->lock, method_id,
			       buf, len, out_val, NULL, NULL);
}

static int ps_eval_aux_wdev(struct wmi_device **wdev_ptr, struct mutex *dev_lock,
			    u32 method_id, const void *in_buf, size_t in_len,
			    u64 *out_val, u8 *out_bytes, size_t *out_len)
{
	struct wmi_device *wdev;
	int ret;

	mutex_lock(&ps_aux_lock);
	wdev = *wdev_ptr;
	if (wdev)
		get_device(&wdev->dev);
	mutex_unlock(&ps_aux_lock);
	if (!wdev)
		return -ENODEV;

	ret = ps_wmi_eval_raw(wdev, dev_lock, method_id, in_buf, in_len,
			      out_val, out_bytes, out_len);
	put_device(&wdev->dev);
	return ret;
}

static int ps_apge_get(u64 selector, u64 *out_val)
{
	__le64 le_in = cpu_to_le64(selector);

	return ps_eval_aux_wdev(&ps_apge_action_wdev, &ps_apge_lock,
				PS_APGE_GET_FUNCTION, &le_in, sizeof(le_in),
				out_val, NULL, NULL);
}

static int ps_apge_set(u64 input, u64 *out_val)
{
	__le64 le_in = cpu_to_le64(input);

	return ps_eval_aux_wdev(&ps_apge_action_wdev, &ps_apge_lock,
				PS_APGE_SET_FUNCTION, &le_in, sizeof(le_in),
				out_val, NULL, NULL);
}

/* ---- SMBIOS & Series Detection ---- */

static void ps_smbios_detect(const struct dmi_header *dm, void *priv)
{
	struct ps_data *data = priv;
	const u8 *d = (const u8 *)dm;

	if (dm->type != PS_SMBIOS_TYPE_ACER || dm->length < 6)
		return;

	data->smbios_t172_present = true;
	data->smbios_t172_major = d[4];
	data->smbios_t172_minor = d[5];
	data->smbios_t172_raw_len = min_t(u8, dm->length, PS_SMBIOS_MAX_RAW);
	memcpy(data->smbios_t172_raw, d, data->smbios_t172_raw_len);

	/*
	 * AcerECKeyboardController.dll::SendColors uses 16 bytes for
	 * SMBIOS Type 172 version >= 3.0 or 2.91+, 12 bytes for 2.86..2.90,
	 * and 8 bytes for older revisions.
	 */
	if (d[4] > 2 || (d[4] == 2 && d[5] >= 0x5b))
		data->led_init_len = 16;
	else if (d[4] == 2 && d[5] >= 0x56)
		data->led_init_len = 12;
	else
		data->led_init_len = 8;
}

static enum ps_series ps_detect_series(void)
{
	const char *prod = dmi_get_system_info(DMI_PRODUCT_NAME);

	if (!prod)
		return PS_SERIES_UNKNOWN;
	if (strnstr(prod, "Nitro", 64))
		return PS_SERIES_NITRO;
	if (strnstr(prod, "Predator PT", 64) || strnstr(prod, "Triton", 64))
		return PS_SERIES_TRITON;
	if (strnstr(prod, "Predator", 64))
		return PS_SERIES_PREDATOR;
	return PS_SERIES_UNKNOWN;
}

static const char *ps_series_str(enum ps_series series)
{
	switch (series) {
	case PS_SERIES_PREDATOR: return "predator";
	case PS_SERIES_TRITON:   return "triton";
	case PS_SERIES_NITRO:    return "nitro";
	default:                 return "unknown";
	}
}

static const char *ps_profile_table_str(enum ps_profile_table tbl)
{
	switch (tbl) {
	case PS_PROF_TABLE_PREDATOR:     return "predator";
	case PS_PROF_TABLE_NITRO:        return "nitro";
	case PS_PROF_TABLE_NITRO_COVERT: return "nitro_covert";
	default:                         return "unknown";
	}
}

/* ---- Power / Operating Mode ---- */

static void ps_init_profile_mapping(struct ps_data *data)
{
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_SUPPORTED_PROFILES, &out);
	if (ret || (out & 0xFF) != 0 || (out >> 8) == 0) {
		/* Fallback to standard Predator OPERATING_MODE profiles */
		data->supported_profiles = BIT(0) | BIT(1) | BIT(4) | BIT(5) | BIT(6);
	} else {
		data->supported_profiles = (u32)(out >> 8);
	}

	if (data->series == PS_SERIES_NITRO && (data->supported_profiles & (BIT(2) | BIT(3)))) {
		if (data->supported_profiles & BIT(6)) {
			data->profile_table = PS_PROF_TABLE_NITRO_COVERT;
			data->mode_codes[PS_MODE_QUIET]    = 5;
			data->mode_codes[PS_MODE_BALANCED] = 1;
			data->mode_codes[PS_MODE_EXTREME]  = 2;
			data->mode_codes[PS_MODE_TURBO]    = 3;
			data->mode_codes[PS_MODE_ECO]      = 6;
		} else {
			data->profile_table = PS_PROF_TABLE_NITRO;
			data->mode_codes[PS_MODE_QUIET] =
				((data->supported_profiles & BIT(5)) &&
				 !(data->supported_profiles & BIT(0))) ? 5 : 0;
			data->mode_codes[PS_MODE_BALANCED] = 1;
			data->mode_codes[PS_MODE_EXTREME]  = 2;
			data->mode_codes[PS_MODE_TURBO]    = 3;
			data->mode_codes[PS_MODE_ECO]      = 4;
		}
	} else {
		data->profile_table = PS_PROF_TABLE_PREDATOR;
		data->mode_codes[PS_MODE_QUIET]    = 0;
		data->mode_codes[PS_MODE_BALANCED] = 1;
		data->mode_codes[PS_MODE_EXTREME]  = 4;
		data->mode_codes[PS_MODE_TURBO]    = 5;
		data->mode_codes[PS_MODE_ECO]      = 6;
	}
}

static bool ps_mode_supported(const struct ps_data *data, enum ps_logical_mode lm)
{
	return !!(data->supported_profiles & BIT(data->mode_codes[lm]));
}

static int ps_hw_code_to_logical(const struct ps_data *data, u8 hw_code,
				  enum ps_logical_mode *out_lm)
{
	int i;

	for (i = 0; i < PS_MODE_COUNT; i++) {
		if (data->mode_codes[i] == hw_code) {
			*out_lm = i;
			return 0;
		}
	}
	/* Nitro SYSTEM_USAGE_MODE may report either 0 (Silent) or 5 (Quiet) */
	if (data->profile_table == PS_PROF_TABLE_NITRO && (hw_code == 0 || hw_code == 5)) {
		*out_lm = PS_MODE_QUIET;
		return 0;
	}
	return -EOPNOTSUPP;
}

static int ps_get_operating_mode(struct ps_data *data, u8 *mode)
{
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_OPERATING_MODE, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	*mode = (out >> 8) & 0xFF;
	return 0;
}

static int ps_set_operating_mode(struct ps_data *data, enum ps_logical_mode lm)
{
	u8 hw_code = data->mode_codes[lm];
	u64 input = PS_MISC_OPERATING_MODE | ((u64)hw_code << 8);
	u64 out = 0;
	int ret;

	if (!ps_mode_supported(data, lm))
		return -EOPNOTSUPP;

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_MISC_SETTING, input, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	/* Sync Turbo LED when entering or leaving Turbo operating mode */
	ps_wmi_eval_u64(data, PS_WMI_SET_GAMING_LED,
			lm == PS_MODE_TURBO ? 0x10001ULL : 0x00001ULL, NULL);
	return 0;
}

#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)
static int ps_platform_profile_probe(void *drvdata, unsigned long *choices)
{
	struct ps_data *data = drvdata;
	int i;

	for (i = 0; i < PS_MODE_COUNT; i++) {
		if (ps_mode_supported(data, i))
			set_bit(ps_logical_modes[i].pp_opt, choices);
	}
	return 0;
}

static int ps_platform_profile_get(struct device *dev, enum platform_profile_option *profile)
{
	struct ps_data *data = dev_get_drvdata(dev);
	enum ps_logical_mode lm;
	u8 hw_code = 0;
	int ret;

	ret = ps_get_operating_mode(data, &hw_code);
	if (ret)
		return ret;

	ret = ps_hw_code_to_logical(data, hw_code, &lm);
	if (ret)
		return ret;

	*profile = ps_logical_modes[lm].pp_opt;
	return 0;
}

static int ps_platform_profile_set(struct device *dev, enum platform_profile_option profile)
{
	struct ps_data *data = dev_get_drvdata(dev);
	int i;

	for (i = 0; i < PS_MODE_COUNT; i++) {
		if (ps_logical_modes[i].pp_opt == profile)
			return ps_set_operating_mode(data, i);
	}
	return -EOPNOTSUPP;
}

static const struct platform_profile_ops ps_platform_profile_ops = {
	.probe = ps_platform_profile_probe,
	.profile_get = ps_platform_profile_get,
	.profile_set = ps_platform_profile_set,
};

static void ps_pp_register(struct ps_data *data)
{
	data->ppdev = devm_platform_profile_register(&data->wdev->dev, DRIVER_NAME,
						     data, &ps_platform_profile_ops);
	if (IS_ERR(data->ppdev)) {
		dev_warn(&data->wdev->dev, "platform_profile registration failed: %ld\n",
			 PTR_ERR(data->ppdev));
		data->ppdev = NULL;
	}
}

static void ps_pp_unregister(struct ps_data *data)
{
}

static void ps_pp_notify(struct ps_data *data)
{
	if (data && data->ppdev)
		platform_profile_notify(data->ppdev);
}
#else
static int ps_platform_profile_get_old(struct platform_profile_handler *pprof,
				       enum platform_profile_option *profile)
{
	struct ps_data *data = container_of(pprof, struct ps_data, pp_handler);
	enum ps_logical_mode lm;
	u8 hw_code = 0;
	int ret;

	ret = ps_get_operating_mode(data, &hw_code);
	if (ret)
		return ret;

	ret = ps_hw_code_to_logical(data, hw_code, &lm);
	if (ret)
		return ret;

	*profile = ps_logical_modes[lm].pp_opt;
	return 0;
}

static int ps_platform_profile_set_old(struct platform_profile_handler *pprof,
				       enum platform_profile_option profile)
{
	struct ps_data *data = container_of(pprof, struct ps_data, pp_handler);
	int i;

	for (i = 0; i < PS_MODE_COUNT; i++) {
		if (ps_logical_modes[i].pp_opt == profile)
			return ps_set_operating_mode(data, i);
	}
	return -EOPNOTSUPP;
}

static void ps_pp_register(struct ps_data *data)
{
	int i, ret;

	data->pp_handler.profile_get = ps_platform_profile_get_old;
	data->pp_handler.profile_set = ps_platform_profile_set_old;
	for (i = 0; i < PS_MODE_COUNT; i++) {
		if (ps_mode_supported(data, i))
			set_bit(ps_logical_modes[i].pp_opt, data->pp_handler.choices);
	}
	ret = platform_profile_register(&data->pp_handler);
	if (ret)
		dev_warn(&data->wdev->dev, "platform_profile registration failed: %d\n", ret);
	else
		data->pp_registered = true;
}

static void ps_pp_unregister(struct ps_data *data)
{
	if (data->pp_registered) {
		platform_profile_remove();
		data->pp_registered = false;
	}
}

static void ps_pp_notify(struct ps_data *data)
{
	if (data && data->pp_registered)
		platform_profile_notify();
}
#endif

/* ---- Fan Behavior & Speed Helpers ---- */

static u32 ps_build_fan_mask(const struct ps_data *data)
{
	u32 mask = 0;
	int i;

	for (i = 0; i < PS_FAN_SLOT_COUNT; i++) {
		if (data->fan_present[i])
			mask |= ps_fans[i].mask_bit;
	}
	return mask;
}

static u64 ps_build_fan_behavior_input(u32 fan_mask, const u8 behaviors[PS_FAN_SLOT_COUNT])
{
	u64 modes = 0;
	int i;

	for (i = 0; i < PS_FAN_SLOT_COUNT; i++) {
		if (fan_mask & ps_fans[i].mask_bit)
			modes |= (u64)(behaviors[i] & 0x3) << ps_fans[i].behavior_shift;
	}
	return (modes << 16) | fan_mask;
}

static int ps_get_fan_behaviors(struct ps_data *data, u8 behaviors[PS_FAN_SLOT_COUNT])
{
	u32 mask = ps_build_fan_mask(data);
	u64 out = 0;
	int i, ret;

	ret = ps_wmi_eval_u32(data, PS_WMI_GET_FAN_BEHAVIOR, mask, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	for (i = 0; i < PS_FAN_SLOT_COUNT; i++)
		behaviors[i] = (out >> ps_fans[i].behavior_get_shift) & 0x3;

	return 0;
}

static int ps_set_single_fan_behavior(struct ps_data *data, enum ps_fan_slot slot, u8 behavior)
{
	u8 behaviors[PS_FAN_SLOT_COUNT] = { 0 };
	u64 in_val, out = 0;
	int ret;

	if (behavior < PS_FAN_BEHAVIOR_AUTO || behavior > PS_FAN_BEHAVIOR_CUSTOM)
		return -EINVAL;
	if (!data->fan_present[slot])
		return -ENODEV;

	behaviors[slot] = behavior;
	in_val = ps_build_fan_behavior_input(ps_fans[slot].mask_bit, behaviors);
	ret = ps_wmi_eval_u64(data, PS_WMI_SET_FAN_BEHAVIOR, in_val, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

static int ps_set_all_fans_behavior(struct ps_data *data, u8 behavior)
{
	u8 behaviors[PS_FAN_SLOT_COUNT];
	u32 mask = ps_build_fan_mask(data);
	u64 in_val, out = 0;
	int i, ret;

	if (behavior < PS_FAN_BEHAVIOR_AUTO || behavior > PS_FAN_BEHAVIOR_CUSTOM)
		return -EINVAL;

	for (i = 0; i < PS_FAN_SLOT_COUNT; i++)
		behaviors[i] = behavior;

	in_val = ps_build_fan_behavior_input(mask, behaviors);
	ret = ps_wmi_eval_u64(data, PS_WMI_SET_FAN_BEHAVIOR, in_val, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

static int ps_get_fan_speed_pct(struct ps_data *data, enum ps_fan_slot slot, u8 *pct)
{
	u64 out = 0;
	int ret;

	if (!data->fan_present[slot])
		return -ENODEV;

	ret = ps_wmi_eval_u32(data, PS_WMI_GET_FAN_SPEED, ps_fans[slot].fan_id, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	*pct = (out >> 8) & 0xFF;
	return 0;
}

static int ps_set_fan_speed_pct(struct ps_data *data, enum ps_fan_slot slot, u8 pct)
{
	u64 out = 0;
	int ret;

	if (pct > 100)
		return -EINVAL;
	if (!data->fan_present[slot])
		return -ENODEV;

	ret = ps_set_single_fan_behavior(data, slot, PS_FAN_BEHAVIOR_CUSTOM);
	if (ret)
		return ret;

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_FAN_SPEED,
			      ((u64)pct << 8) | ps_fans[slot].fan_id, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

static int ps_get_sysinfo_val(struct ps_data *data, u32 cmd, long *val)
{
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32(data, PS_WMI_GET_GAMING_SYS_INFO, cmd, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	*val = (out >> 8) & 0xFFFF;
	return 0;
}

static int ps_get_fan_rpm(struct ps_data *data, enum ps_fan_slot slot, long *val)
{
	int ret = ps_get_sysinfo_val(data, ps_fans[slot].rpm_cmd, val);

	if (ret && ps_fans[slot].rpm_alt_cmd)
		ret = ps_get_sysinfo_val(data, ps_fans[slot].rpm_alt_cmd, val);
	return ret;
}

/* ---- Keyboard & Lightbar Helpers ---- */

static int ps_enable_kbd_zones(struct ps_data *data, u8 zone_mask)
{
	u8 buf[16] = { 0 };
	size_t len = data->led_init_len ? data->led_init_len : 16;

	buf[0] = 0x08;
	buf[5] = zone_mask & 0x0F;
	return ps_wmi_eval_buf(data, PS_WMI_SET_GAMING_LED, buf, len, NULL);
}

static int ps_set_kbd_effect(struct ps_data *data, u8 mode, u8 speed, u8 brightness,
			     u8 direction, u8 r, u8 g, u8 b)
{
	u8 payload[16] = { 0 };
	int ret;

	if (mode > 7 || speed > 9 || brightness > 100 || direction > 2)
		return -EINVAL;

	ret = ps_enable_kbd_zones(data, brightness > 0 ? 0x0F : 0x00);
	if (ret)
		return ret;

	/* 16-byte SetGamingKBBacklight layout (matches docs/DEVICES_AND_PROTOCOLS.md & facer_rgb):
	 * [0]=mode, [1]=speed, [2]=brightness, [3]=0x08(wave)/0x00, [4]=direction,
	 * [5]=R, [6]=G, [7]=B, [8]=0x03, [9]=0x01
	 */
	payload[0] = mode;
	payload[1] = speed;
	payload[2] = brightness;
	payload[3] = (mode == 3) ? 0x08 : 0x00;
	payload[4] = direction;
	payload[5] = r;
	payload[6] = g;
	payload[7] = b;
	payload[8] = 0x03;
	payload[9] = 0x01;

	ret = ps_wmi_eval_buf(data, PS_WMI_SET_KB_BACKLIGHT, payload, sizeof(payload), NULL);
	if (!ret) {
		data->kbd_mode = mode;
		data->kbd_speed = speed;
		data->kbd_brightness = brightness;
		data->kbd_direction = direction;
		data->kbd_color[0] = r;
		data->kbd_color[1] = g;
		data->kbd_color[2] = b;
		data->kbd_zones_active = false;
	}
	return ret;
}

static int ps_set_kbd_static_zones(struct ps_data *data, u8 brightness, const u8 colors[4][3])
{
	u8 payload[16] = { 0 };
	bool need_init;
	int ret, z;

	if (brightness > 100)
		return -EINVAL;

	need_init = !data->kbd_zones_active || data->kbd_mode != 0 ||
		    data->kbd_brightness != brightness || brightness == 0;

	if (need_init) {
		ret = ps_enable_kbd_zones(data, brightness > 0 ? 0x0F : 0x00);
		if (ret)
			return ret;

		payload[2] = brightness;
		payload[8] = 0x03;
		payload[9] = 0x01;
		ret = ps_wmi_eval_buf(data, PS_WMI_SET_KB_BACKLIGHT, payload, sizeof(payload), NULL);
		if (ret)
			return ret;
	}

	for (z = 0; z < 4; z++) {
		u64 val;

		if (!need_init && memcmp(data->zone_colors[z], colors[z], 3) == 0)
			continue;

		/* Acer EC 4-zone SetGamingRgbKb: byte 0 = zone bit, byte 1 = R, byte 2 = G, byte 3 = B */
		val = ((u64)colors[z][2] << 24) |
		      ((u64)colors[z][1] << 16) |
		      ((u64)colors[z][0] << 8)  |
		      BIT(z);
		ret = ps_wmi_eval_u64(data, PS_WMI_SET_GAMING_RGB_KB, val, NULL);
		if (ret)
			return ret;
		memcpy(data->zone_colors[z], colors[z], 3);
	}

	data->kbd_mode = 0;
	data->kbd_brightness = brightness;
	data->kbd_zones_active = (brightness > 0);
	return 0;
}

static int ps_set_lightbar_behavior(struct ps_data *data, bool enable, u8 slot_mask, u8 zone_bits)
{
	u8 buf[16];
	u64 out = 0;
	size_t len = (data->led_init_len == 12 || data->led_init_len == 16) ?
		     data->led_init_len : 16;
	int ret, i;

	if (!enable) {
		ret = ps_wmi_eval_u64(data, PS_WMI_SET_LED_BEHAVIOR, PS_LIGHTBAR_OFF_U64, &out);
		if (ret)
			return ret;
		if ((out & 0xFF) != 0)
			return -EIO;
		data->lightbar_on = false;
		return 0;
	}

	/* Per AcerECLightbarController.dll::FUN_180007520 / FUN_180006fa0 */
	memset(buf, 0xFF, sizeof(buf));
	buf[0] = 0x10;
	for (i = 0; i < 4; i++) {
		if (slot_mask & BIT(i))
			buf[1 + i] = zone_bits;
	}

	ret = ps_wmi_eval_buf(data, PS_WMI_SET_LED_BEHAVIOR, buf, len, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	data->lightbar_on = true;
	data->lightbar_zone_mask = zone_bits;
	data->lightbar_behavior_len = len;
	memcpy(data->lightbar_behavior_bytes, buf, len);
	return 0;
}

static int ps_set_lightbar_color(struct ps_data *data, u8 zone_mask, u8 brightness,
				 u8 r, u8 g, u8 b)
{
	u64 val, out = 0;
	int ret;

	if (brightness > 100)
		return -EINVAL;

	/*
	 * AcerECLightbarController.dll::FUN_180007220 (SetGamingRgbKb):
	 * byte 1 = B, byte 2 = G, byte 3 = R, byte 4 = brightness, byte 5 = zone mask
	 */
	val = ((u64)zone_mask << 40) |
	      ((u64)brightness << 32) |
	      ((u64)r << 24) |
	      ((u64)g << 16) |
	      ((u64)b << 8);

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_GAMING_RGB_KB, val, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	data->lightbar_zone_mask = zone_mask;
	data->lightbar_brightness = brightness;
	data->lightbar_color[0] = r;
	data->lightbar_color[1] = g;
	data->lightbar_color[2] = b;
	return 0;
}

static int ps_set_lightbar_effect(struct ps_data *data, u8 mode, u8 speed, u8 brightness,
				  u8 r, u8 g, u8 b)
{
	u8 payload[16] = { 0 };
	u64 out = 0;
	int ret;

	if (brightness > 100)
		return -EINVAL;

	/* AcerECLightbarController.dll::FUN_180007520 */
	payload[2] = mode;
	payload[6] = 0x03;
	payload[7] = 0x02;

	ret = ps_wmi_eval_buf(data, PS_WMI_SET_KB_BACKLIGHT, payload, sizeof(payload), &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	if (brightness > 0 || r || g || b) {
		ret = ps_set_lightbar_color(data, data->lightbar_zone_mask ?
					    data->lightbar_zone_mask : 0x0F,
					    brightness, r, g, b);
		if (ret)
			return ret;
	}

	data->lightbar_on = brightness > 0;
	data->lightbar_mode = mode;
	data->lightbar_speed = speed;
	data->lightbar_brightness = brightness;
	data->lightbar_color[0] = r;
	data->lightbar_color[1] = g;
	data->lightbar_color[2] = b;
	return 0;
}

/* ---- BatteryControl Helpers ---- */

static int ps_battery_get_health(struct ps_data *data, bool *supported, bool *enabled)
{
	u8 in_buf[4] = { 1, 1, 0, 0 };
	u8 out_buf[8] = { 0 };
	size_t out_len = sizeof(out_buf);
	int ret;

	ret = ps_eval_aux_wdev(&ps_battery_wdev, &ps_battery_lock,
			       PS_BAT_GET_HEALTH_STATUS, in_buf, sizeof(in_buf),
			       NULL, out_buf, &out_len);
	if (ret)
		return ret;
	if (out_len < 5)
		return -ENOMSG;

	if (supported)
		*supported = !!(out_buf[0] & BIT(0));
	if (enabled)
		*enabled = !!(out_buf[4] & BIT(0));
	return 0;
}

static int ps_battery_set_health(struct ps_data *data, bool enable)
{
	u8 in_buf[24] = { 1, 1, enable ? 1 : 0, 0 };
	u64 out = 0;
	int ret;

	ret = ps_eval_aux_wdev(&ps_battery_wdev, &ps_battery_lock,
			       PS_BAT_SET_HEALTH_CONTROL, in_buf, sizeof(in_buf),
			       &out, NULL, NULL);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

/* ---- HWMON Interface ---- */

static umode_t ps_hwmon_is_visible(const void *drvdata, enum hwmon_sensor_types type,
				   u32 attr, int channel)
{
	const struct ps_data *data = drvdata;

	switch (type) {
	case hwmon_temp:
		if (attr != hwmon_temp_input && attr != hwmon_temp_label)
			return 0;
		if (channel < 3)
			return 0444;
		if (channel == 3 && (data->fan_present[PS_SLOT_GPU2] || data->has_gpu2_temp))
			return 0444;
		break;
	case hwmon_fan:
		if (attr != hwmon_fan_input && attr != hwmon_fan_label)
			return 0;
		if (channel >= 0 && channel < PS_FAN_SLOT_COUNT && data->fan_present[channel])
			return 0444;
		break;
	case hwmon_pwm:
		if (attr != hwmon_pwm_input && attr != hwmon_pwm_enable)
			return 0;
		if (channel >= 0 && channel < PS_FAN_SLOT_COUNT && data->fan_present[channel])
			return 0644;
		break;
	default:
		break;
	}
	return 0;
}

static int ps_hwmon_read(struct device *dev, enum hwmon_sensor_types type,
			 u32 attr, int channel, long *val)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 behaviors[PS_FAN_SLOT_COUNT] = { 0 };
	u8 pct = 0;
	long tmp = 0;
	int ret;

	switch (type) {
	case hwmon_temp:
		if (attr != hwmon_temp_input)
			return -EOPNOTSUPP;
		switch (channel) {
		case 0:
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_CPU_TEMP, &tmp);
			break;
		case 1:
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_GPU1_TEMP, &tmp);
			break;
		case 2:
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_SYS_TEMP, &tmp);
			break;
		case 3:
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_GPU2_TEMP, &tmp);
			break;
		default:
			return -EOPNOTSUPP;
		}
		if (ret)
			return ret;
		*val = tmp * 1000L;
		return 0;
	case hwmon_fan:
		if (attr != hwmon_fan_input || channel < 0 || channel >= PS_FAN_SLOT_COUNT)
			return -EOPNOTSUPP;
		return ps_get_fan_rpm(data, channel, val);
	case hwmon_pwm:
		if (channel < 0 || channel >= PS_FAN_SLOT_COUNT)
			return -EOPNOTSUPP;
		if (attr == hwmon_pwm_enable) {
			ret = ps_get_fan_behaviors(data, behaviors);
			if (ret)
				return ret;
			tmp = behaviors[channel];
			/* Linux hwmon convention: 0=full/turbo, 1=manual, 2=auto */
			if (tmp == PS_FAN_BEHAVIOR_TURBO)
				*val = 0;
			else if (tmp == PS_FAN_BEHAVIOR_CUSTOM)
				*val = 1;
			else
				*val = 2;
			return 0;
		}
		if (attr == hwmon_pwm_input) {
			ret = ps_get_fan_speed_pct(data, channel, &pct);
			if (ret)
				return ret;
			*val = DIV_ROUND_CLOSEST(pct * 255, 100);
			return 0;
		}
		break;
	default:
		break;
	}
	return -EOPNOTSUPP;
}

static int ps_hwmon_read_string(struct device *dev, enum hwmon_sensor_types type,
				u32 attr, int channel, const char **str)
{
	static const char *const temp_labels[] = { "CPU", "GPU1", "System", "GPU2" };

	if (type == hwmon_temp && attr == hwmon_temp_label &&
	    channel >= 0 && channel < ARRAY_SIZE(temp_labels)) {
		*str = temp_labels[channel];
		return 0;
	}
	if (type == hwmon_fan && attr == hwmon_fan_label &&
	    channel >= 0 && channel < PS_FAN_SLOT_COUNT) {
		*str = ps_fans[channel].label;
		return 0;
	}
	return -EOPNOTSUPP;
}

static int ps_hwmon_write(struct device *dev, enum hwmon_sensor_types type,
			  u32 attr, int channel, long val)
{
	struct ps_data *data = dev_get_drvdata(dev);

	if (type != hwmon_pwm || channel < 0 || channel >= PS_FAN_SLOT_COUNT)
		return -EOPNOTSUPP;

	if (attr == hwmon_pwm_enable) {
		if (val == 0)
			return ps_set_single_fan_behavior(data, channel, PS_FAN_BEHAVIOR_TURBO);
		if (val == 1)
			return ps_set_single_fan_behavior(data, channel, PS_FAN_BEHAVIOR_CUSTOM);
		if (val == 2)
			return ps_set_single_fan_behavior(data, channel, PS_FAN_BEHAVIOR_AUTO);
		return -EINVAL;
	}

	if (attr == hwmon_pwm_input) {
		u8 pct = clamp_val(DIV_ROUND_CLOSEST(val * 100, 255), 0, 100);

		return ps_set_fan_speed_pct(data, channel, pct);
	}

	return -EOPNOTSUPP;
}

static const struct hwmon_channel_info *const ps_hwmon_info[] = {
	HWMON_CHANNEL_INFO(temp,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL),
	HWMON_CHANNEL_INFO(fan,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL),
	HWMON_CHANNEL_INFO(pwm,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE),
	NULL
};

static const struct hwmon_ops ps_hwmon_ops = {
	.is_visible = ps_hwmon_is_visible,
	.read = ps_hwmon_read,
	.read_string = ps_hwmon_read_string,
	.write = ps_hwmon_write,
};

static const struct hwmon_chip_info ps_hwmon_chip_info = {
	.ops = &ps_hwmon_ops,
	.info = ps_hwmon_info,
};

/* ---- LED Classdev (Keyboard Brightness) ---- */

static int ps_kbd_led_set(struct led_classdev *led_cdev, enum led_brightness brightness)
{
	struct ps_data *data = container_of(led_cdev, struct ps_data, kbd_led);
	u8 br = (u8)clamp_t(unsigned int, brightness, 0, 100);

	if (data->kbd_mode == 0)
		return ps_set_kbd_static_zones(data, br, data->zone_colors);

	return ps_set_kbd_effect(data, data->kbd_mode, data->kbd_speed, br,
				 data->kbd_direction, data->kbd_color[0],
				 data->kbd_color[1], data->kbd_color[2]);
}

static enum led_brightness ps_kbd_led_get(struct led_classdev *led_cdev)
{
	struct ps_data *data = container_of(led_cdev, struct ps_data, kbd_led);

	return data->kbd_brightness;
}

/* ---- Sysfs Attributes ---- */

static ssize_t power_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	enum ps_logical_mode lm;
	u8 hw_code = 0;
	int ret;

	ret = ps_get_operating_mode(data, &hw_code);
	if (ret)
		return ret;
	if (ps_hw_code_to_logical(data, hw_code, &lm) == 0)
		return sysfs_emit(buf, "%s\n", ps_logical_modes[lm].name);
	return sysfs_emit(buf, "unknown(%u)\n", hw_code);
}

static ssize_t power_mode_store(struct device *dev, struct device_attribute *attr,
				const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	enum ps_logical_mode lm;
	int ret;

	if (sysfs_streq(buf, "eco") || sysfs_streq(buf, "low-power"))
		lm = PS_MODE_ECO;
	else if (sysfs_streq(buf, "quiet") || sysfs_streq(buf, "silent"))
		lm = PS_MODE_QUIET;
	else if (sysfs_streq(buf, "balanced") || sysfs_streq(buf, "normal") ||
		 sysfs_streq(buf, "default"))
		lm = PS_MODE_BALANCED;
	else if (sysfs_streq(buf, "extreme") || sysfs_streq(buf, "performance") ||
		 sysfs_streq(buf, "balanced-performance"))
		lm = PS_MODE_EXTREME;
	else if (sysfs_streq(buf, "turbo"))
		lm = PS_MODE_TURBO;
	else
		return -EINVAL;

	ret = ps_set_operating_mode(data, lm);
	if (ret)
		return ret;
	ps_pp_notify(data);
	return count;
}
static DEVICE_ATTR_RW(power_mode);

static ssize_t available_power_modes_show(struct device *dev, struct device_attribute *attr,
					  char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	int i, len = 0;

	for (i = 0; i < PS_MODE_COUNT; i++) {
		if (ps_mode_supported(data, i))
			len += sysfs_emit_at(buf, len, "%s ", ps_logical_modes[i].name);
	}
	if (len > 0)
		buf[len - 1] = '\n';
	else
		len = sysfs_emit(buf, "\n");
	return len;
}
static DEVICE_ATTR_RO(available_power_modes);

static ssize_t available_fans_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	int i, len = 0;

	for (i = 0; i < PS_FAN_SLOT_COUNT; i++) {
		if (data->fan_present[i])
			len += sysfs_emit_at(buf, len, "%s ", ps_fans[i].name);
	}
	if (len > 0)
		buf[len - 1] = '\n';
	else
		len = sysfs_emit(buf, "\n");
	return len;
}
static DEVICE_ATTR_RO(available_fans);

static const char *ps_fan_behavior_to_str(u8 b)
{
	switch (b) {
	case PS_FAN_BEHAVIOR_AUTO:   return "auto";
	case PS_FAN_BEHAVIOR_TURBO:  return "turbo";
	case PS_FAN_BEHAVIOR_CUSTOM: return "custom";
	default:                     return "unknown";
	}
}

static int ps_parse_fan_behavior(const char *buf, u8 *b)
{
	if (sysfs_streq(buf, "auto"))
		*b = PS_FAN_BEHAVIOR_AUTO;
	else if (sysfs_streq(buf, "turbo") || sysfs_streq(buf, "max"))
		*b = PS_FAN_BEHAVIOR_TURBO;
	else if (sysfs_streq(buf, "custom") || sysfs_streq(buf, "manual"))
		*b = PS_FAN_BEHAVIOR_CUSTOM;
	else
		return -EINVAL;
	return 0;
}

static ssize_t fan_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 behaviors[PS_FAN_SLOT_COUNT] = { 0 };
	int i, ret;
	int first = -1;

	ret = ps_get_fan_behaviors(data, behaviors);
	if (ret)
		return ret;

	for (i = 0; i < PS_FAN_SLOT_COUNT; i++) {
		if (!data->fan_present[i])
			continue;
		if (first < 0)
			first = behaviors[i];
		else if (behaviors[i] != first)
			return sysfs_emit(buf, "mixed\n");
	}
	return sysfs_emit(buf, "%s\n", first >= 0 ? ps_fan_behavior_to_str(first) : "unknown");
}

static ssize_t fan_mode_store(struct device *dev, struct device_attribute *attr,
			      const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 b;
	int ret;

	ret = ps_parse_fan_behavior(buf, &b);
	if (ret)
		return ret;
	ret = ps_set_all_fans_behavior(data, b);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(fan_mode);

static ssize_t ps_fan_mode_show_slot(struct device *dev, enum ps_fan_slot slot, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 behaviors[PS_FAN_SLOT_COUNT] = { 0 };
	int ret = ps_get_fan_behaviors(data, behaviors);

	return ret ? ret : sysfs_emit(buf, "%s\n", ps_fan_behavior_to_str(behaviors[slot]));
}

static ssize_t ps_fan_mode_store_slot(struct device *dev, enum ps_fan_slot slot,
				      const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 b;
	int ret = ps_parse_fan_behavior(buf, &b);

	if (ret)
		return ret;
	ret = ps_set_single_fan_behavior(data, slot, b);
	return ret ? ret : count;
}

static ssize_t ps_fan_speed_show_slot(struct device *dev, enum ps_fan_slot slot, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 pct = 0;
	int ret = ps_get_fan_speed_pct(data, slot, &pct);

	return ret ? ret : sysfs_emit(buf, "%u\n", pct);
}

static ssize_t ps_fan_speed_store_slot(struct device *dev, enum ps_fan_slot slot,
				       const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 pct;
	int ret;

	ret = kstrtou8(buf, 10, &pct);
	if (ret || pct > 100)
		return -EINVAL;
	ret = ps_set_fan_speed_pct(data, slot, pct);
	return ret ? ret : count;
}

#define PS_FAN_ATTRS(_attr_prefix, _slot)							\
static ssize_t _attr_prefix##_fan_mode_show(struct device *dev,				\
					    struct device_attribute *attr, char *buf)	\
{ return ps_fan_mode_show_slot(dev, _slot, buf); }					\
static ssize_t _attr_prefix##_fan_mode_store(struct device *dev,				\
					     struct device_attribute *attr,		\
					     const char *buf, size_t count)		\
{ return ps_fan_mode_store_slot(dev, _slot, buf, count); }				\
static DEVICE_ATTR_RW(_attr_prefix##_fan_mode);						\
static ssize_t _attr_prefix##_fan_speed_show(struct device *dev,				\
					     struct device_attribute *attr, char *buf)	\
{ return ps_fan_speed_show_slot(dev, _slot, buf); }					\
static ssize_t _attr_prefix##_fan_speed_store(struct device *dev,				\
					      struct device_attribute *attr,		\
					      const char *buf, size_t count)		\
{ return ps_fan_speed_store_slot(dev, _slot, buf, count); }				\
static DEVICE_ATTR_RW(_attr_prefix##_fan_speed)

PS_FAN_ATTRS(cpu,  PS_SLOT_CPU);
PS_FAN_ATTRS(gpu,  PS_SLOT_GPU1);
PS_FAN_ATTRS(gpu1, PS_SLOT_GPU1);
PS_FAN_ATTRS(sys1, PS_SLOT_SYS1);
PS_FAN_ATTRS(sys2, PS_SLOT_SYS2);
PS_FAN_ATTRS(gpu2, PS_SLOT_GPU2);

static ssize_t turbo_led_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u64 out = 0;
	int ret = ps_wmi_eval_u32(data, PS_WMI_GET_GAMING_LED, 1, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;
	return sysfs_emit(buf, "%llu\n", (out >> 8) & 0x3);
}

static ssize_t turbo_led_store(struct device *dev, struct device_attribute *attr,
			       const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	bool on;
	int ret;

	ret = kstrtobool(buf, &on);
	if (ret)
		return ret;
	ret = ps_wmi_eval_u64(data, PS_WMI_SET_GAMING_LED,
			      on ? 0x10001ULL : 0x00001ULL, NULL);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(turbo_led);

static ssize_t kbd_rgb_effect_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u %u %u %u %u %u %u\n",
			  data->kbd_mode, data->kbd_speed, data->kbd_brightness,
			  data->kbd_direction, data->kbd_color[0],
			  data->kbd_color[1], data->kbd_color[2]);
}

static ssize_t kbd_rgb_effect_store(struct device *dev, struct device_attribute *attr,
				    const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int mode, speed, brightness, direction, r, g, b;
	int ret;

	if (sscanf(buf, "%u %u %u %u %u %u %u",
		   &mode, &speed, &brightness, &direction, &r, &g, &b) != 7)
		return -EINVAL;
	if (mode > 7 || speed > 9 || brightness > 100 || direction > 2 ||
	    r > 255 || g > 255 || b > 255)
		return -EINVAL;

	ret = ps_set_kbd_effect(data, mode, speed, brightness, direction, r, g, b);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(kbd_rgb_effect);

static ssize_t kbd_rgb_zones_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u %u %u %u %u %u %u %u %u %u %u %u %u\n",
			  data->kbd_brightness,
			  data->zone_colors[0][0], data->zone_colors[0][1], data->zone_colors[0][2],
			  data->zone_colors[1][0], data->zone_colors[1][1], data->zone_colors[1][2],
			  data->zone_colors[2][0], data->zone_colors[2][1], data->zone_colors[2][2],
			  data->zone_colors[3][0], data->zone_colors[3][1], data->zone_colors[3][2]);
}

static ssize_t kbd_rgb_zones_store(struct device *dev, struct device_attribute *attr,
				   const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int br, v[12];
	u8 colors[4][3];
	int i, ret;

	if (sscanf(buf, "%u %u %u %u %u %u %u %u %u %u %u %u %u",
		   &br, &v[0], &v[1], &v[2], &v[3], &v[4], &v[5],
		   &v[6], &v[7], &v[8], &v[9], &v[10], &v[11]) != 13)
		return -EINVAL;
	if (br > 100)
		return -EINVAL;
	for (i = 0; i < 12; i++) {
		if (v[i] > 255)
			return -EINVAL;
		colors[i / 3][i % 3] = (u8)v[i];
	}

	ret = ps_set_kbd_static_zones(data, (u8)br, colors);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(kbd_rgb_zones);

/* ---- EC\ACPI2 Lightbar Sysfs Attributes ---- */

static ssize_t lightbar_behavior_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u 0x%02x\n", data->lightbar_on ? 1 : 0,
			  data->lightbar_zone_mask);
}

static ssize_t lightbar_behavior_store(struct device *dev, struct device_attribute *attr,
				       const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int slot_mask = 0x0F, zone_bits = 0x55;
	int ret;

	if (sysfs_streq(buf, "off") || sysfs_streq(buf, "0")) {
		ret = ps_set_lightbar_behavior(data, false, 0, 0);
		return ret ? ret : count;
	}
	if (sysfs_streq(buf, "on") || sysfs_streq(buf, "1")) {
		ret = ps_set_lightbar_behavior(data, true, 0x0F, 0x55);
		return ret ? ret : count;
	}
	if (sscanf(buf, "%i %i", &slot_mask, &zone_bits) != 2 ||
	    slot_mask > 0x0F || zone_bits > 0xFF)
		return -EINVAL;

	ret = ps_set_lightbar_behavior(data, slot_mask != 0, (u8)slot_mask, (u8)zone_bits);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(lightbar_behavior);

static ssize_t lightbar_color_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);

	return sysfs_emit(buf, "0x%02x %u %u %u %u\n",
			  data->lightbar_zone_mask, data->lightbar_brightness,
			  data->lightbar_color[0], data->lightbar_color[1],
			  data->lightbar_color[2]);
}

static ssize_t lightbar_color_store(struct device *dev, struct device_attribute *attr,
				    const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int zmask = 0x0F, br, r, g, b;
	int ret;

	if (sscanf(buf, "%i %u %u %u %u", &zmask, &br, &r, &g, &b) == 5) {
		if (zmask > 0xFF)
			return -EINVAL;
	} else if (sscanf(buf, "%u %u %u %u", &br, &r, &g, &b) == 4) {
		zmask = 0x0F;
	} else {
		return -EINVAL;
	}
	if (br > 100 || r > 255 || g > 255 || b > 255)
		return -EINVAL;

	ret = ps_set_lightbar_color(data, (u8)zmask, (u8)br, (u8)r, (u8)g, (u8)b);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(lightbar_color);

static ssize_t lightbar_effect_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u %u %u %u %u %u\n",
			  data->lightbar_mode, data->lightbar_speed,
			  data->lightbar_brightness, data->lightbar_color[0],
			  data->lightbar_color[1], data->lightbar_color[2]);
}

static ssize_t lightbar_effect_store(struct device *dev, struct device_attribute *attr,
				     const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int mode, speed, br, dir = 1, r, g, b;
	int ret;

	if (sscanf(buf, "%u %u %u %u %u %u %u", &mode, &speed, &br, &dir, &r, &g, &b) == 7) {
		if (dir > 2)
			return -EINVAL;
	} else if (sscanf(buf, "%u %u %u %u %u %u", &mode, &speed, &br, &r, &g, &b) != 6) {
		return -EINVAL;
	}
	if (mode > 255 || speed > 9 || br > 100 || r > 255 || g > 255 || b > 255)
		return -EINVAL;

	ret = ps_set_lightbar_effect(data, (u8)mode, (u8)speed, (u8)br,
				     (u8)r, (u8)g, (u8)b);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(lightbar_effect);

/* ---- Optional Feature & APGeAction Sysfs Attributes ---- */

static ssize_t lcd_overdrive_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	u64 out = 0;
	int ret = ps_apge_get(PS_APGE_SEL_LCD_OVERDRIVE, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;
	return sysfs_emit(buf, "%llu\n", (out >> 8) & 1ULL);
}

static ssize_t lcd_overdrive_store(struct device *dev, struct device_attribute *attr,
				   const char *buf, size_t count)
{
	bool on;
	u64 out = 0;
	int ret = kstrtobool(buf, &on);

	if (ret)
		return ret;
	ret = ps_apge_set((on ? (1ULL << 48) : 0ULL) | PS_APGE_SEL_LCD_OVERDRIVE, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : count;
}
static DEVICE_ATTR_RW(lcd_overdrive);

static ssize_t win_key_lock_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	u64 out = 0;
	int ret = ps_apge_get(PS_APGE_SEL_WIN_KEY, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;
	return sysfs_emit(buf, "%llu\n", (out >> 8) & 1ULL);
}

static ssize_t win_key_lock_store(struct device *dev, struct device_attribute *attr,
				  const char *buf, size_t count)
{
	bool lock;
	u64 out = 0;
	int ret = kstrtobool(buf, &lock);

	if (ret)
		return ret;
	ret = ps_apge_set(lock ? 0x01000002ULL : PS_APGE_SEL_WIN_KEY, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : count;
}
static DEVICE_ATTR_RW(win_key_lock);

static ssize_t kbd_timeout_30s_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u64 out = 0;
	int ret = ps_apge_get(PS_APGE_SEL_BACKLIGHT_GET, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;
	data->kbd_timeout_30s = ((out >> 40) & 0xFF) != 0;
	return sysfs_emit(buf, "%u\n", data->kbd_timeout_30s ? 1 : 0);
}

static ssize_t kbd_timeout_30s_store(struct device *dev, struct device_attribute *attr,
				     const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	bool on;
	u64 out = 0;
	u8 br;
	int ret = kstrtobool(buf, &on);

	if (ret)
		return ret;

	ret = ps_apge_get(PS_APGE_SEL_BACKLIGHT_GET, &out);
	if (ret == 0 && (out & 0xFF) == 0 && ((out >> 24) & 0xFF) > 0)
		br = (out >> 24) & 0xFF;
	else
		br = data->kbd_brightness;

	ret = ps_apge_set(PS_APGE_SEL_BACKLIGHT_SET |
			  ((u64)br << 24) |
			  (on ? (0x1EULL << 40) : 0ULL), &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	data->kbd_timeout_30s = on;
	return count;
}
static DEVICE_ATTR_RW(kbd_timeout_30s);

static ssize_t boot_sound_logo_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u64 out = 0;
	int ret = ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_BOOT_SOUND_LOGO, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;
	return sysfs_emit(buf, "%llu\n", (out >> 8) & 0xFF);
}

static ssize_t boot_sound_logo_store(struct device *dev, struct device_attribute *attr,
				     const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 val;
	u64 out = 0;
	int ret = kstrtou8(buf, 10, &val);

	if (ret || val > 3)
		return -EINVAL;
	ret = ps_wmi_eval_u64(data, PS_WMI_SET_MISC_SETTING,
			      ((u64)(val & 0x3) << 8) | PS_MISC_BOOT_SOUND_LOGO, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : count;
}
static DEVICE_ATTR_RW(boot_sound_logo);

static ssize_t gpu_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u64 out = 0;
	u8 val;
	int ret = ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_GPU_MODE, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	val = (out >> 8) & 0xFF;
	if (val >= 1 && val <= 3)
		return sysfs_emit(buf, "%u\n", val - 1);
	return sysfs_emit(buf, "%u\n", val);
}

static ssize_t gpu_mode_store(struct device *dev, struct device_attribute *attr,
			      const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 raw_mode;
	u64 out = 0;
	int ret;

	if (sysfs_streq(buf, "optimus") || sysfs_streq(buf, "0"))
		raw_mode = 1;
	else if (sysfs_streq(buf, "mshybrid") || sysfs_streq(buf, "auto") || sysfs_streq(buf, "1"))
		raw_mode = 2;
	else if (sysfs_streq(buf, "discrete") || sysfs_streq(buf, "dgpu") || sysfs_streq(buf, "2"))
		raw_mode = 3;
	else
		return -EINVAL;

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_MISC_SETTING,
			      ((u64)raw_mode << 8) | PS_MISC_GPU_MODE, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : count;
}
static DEVICE_ATTR_RW(gpu_mode);

static ssize_t usb_charging_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u64 out = 0;
	u8 state;
	int ret = ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_USB_CHARGING, &out);

	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	state = (out >> 8) & 0xFF;
	return sysfs_emit(buf, "%u\n", state ? 1 : 0);
}

static ssize_t usb_charging_store(struct device *dev, struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int state = 0, limit = 10;
	u64 out = 0;
	int n, ret;

	n = sscanf(buf, "%u %u", &state, &limit);
	if (n < 1 || state > 1)
		return -EINVAL;
	if (n == 1) {
		if (ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING,
				    PS_MISC_USB_CHARGING, &out) == 0 && (out & 0xFF) == 0) {
			u8 cur_limit = (out >> 16) & 0xFF;

			if (cur_limit >= 10 && cur_limit <= 90)
				limit = cur_limit;
		}
	} else if (limit > 90) {
		return -EINVAL;
	}

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_MISC_SETTING,
			      (((u64)limit << 8) | state) << 8 | PS_MISC_USB_CHARGING, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : count;
}
static DEVICE_ATTR_RW(usb_charging);

static ssize_t battery_charge_limit_show(struct device *dev, struct device_attribute *attr,
					 char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	bool supported = false, enabled = false;
	int ret = ps_battery_get_health(data, &supported, &enabled);

	if (ret)
		return ret;
	if (!supported)
		return -EOPNOTSUPP;
	return sysfs_emit(buf, "%u\n", enabled ? 80 : 100);
}

static ssize_t battery_charge_limit_store(struct device *dev, struct device_attribute *attr,
					  const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	unsigned int val;
	bool enable;
	int ret;

	ret = kstrtouint(buf, 10, &val);
	if (ret)
		return ret;
	if (val == 80 || val == 1)
		enable = true;
	else if (val == 100 || val == 0)
		enable = false;
	else
		return -EINVAL;

	ret = ps_battery_set_health(data, enable);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(battery_charge_limit);

/* ---- Capability & Diagnostics Sysfs Attributes ---- */

static ssize_t smbios_type172_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	int len = 0, i;

	if (!data->smbios_t172_present)
		return sysfs_emit(buf, "\n");

	for (i = 0; i < data->smbios_t172_raw_len; i++)
		len += sysfs_emit_at(buf, len, "%02x", data->smbios_t172_raw[i]);
	len += sysfs_emit_at(buf, len, "\n");
	return len;
}
static DEVICE_ATTR_RO(smbios_type172);

static ssize_t wmi_capabilities_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	bool has_action, has_event, has_battery;

	mutex_lock(&ps_aux_lock);
	has_action = !!ps_apge_action_wdev;
	has_event = !!ps_apge_event_wdev;
	has_battery = !!ps_battery_wdev;
	mutex_unlock(&ps_aux_lock);

	return sysfs_emit(buf,
			  "sysinfo_fan_mask=0x%04x\n"
			  "supported_profiles_mask=0x%04x\n"
			  "profile_table=%s\n"
			  "dgpu_mode_cap=0x%x\n"
			  "audio_invert_cap=0x%x\n"
			  "apge_action=%u\n"
			  "apge_event=%u\n"
			  "battery_control=%u\n"
			  "lcd_overdrive=%u\n"
			  "boot_sound_logo=%u\n"
			  "gpu_mode=%u\n"
			  "win_key_lock=%u\n"
			  "kbd_timeout_30s=%u\n"
			  "usb_charging=%u\n"
			  "battery_charge_limit=%u\n"
			  "turbo_led=%u\n",
			  data->sysinfo_fan_mask,
			  data->supported_profiles,
			  ps_profile_table_str(data->profile_table),
			  data->dgpu_mode_cap,
			  data->audio_invert_cap,
			  has_action ? 1 : 0,
			  has_event ? 1 : 0,
			  has_battery ? 1 : 0,
			  data->cap_lcd_overdrive ? 1 : 0,
			  data->cap_boot_sound_logo ? 1 : 0,
			  data->cap_gpu_mode ? 1 : 0,
			  data->cap_win_key_lock ? 1 : 0,
			  data->cap_kbd_timeout_30s ? 1 : 0,
			  data->cap_usb_charging ? 1 : 0,
			  data->cap_battery_limit ? 1 : 0,
			  data->cap_turbo_led ? 1 : 0);
}
static DEVICE_ATTR_RO(wmi_capabilities);

static ssize_t device_info_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	const char *prod = dmi_get_system_info(DMI_PRODUCT_NAME);
	const char *board = dmi_get_system_info(DMI_BOARD_NAME);
	const char *bios = dmi_get_system_info(DMI_BIOS_VERSION);

	return sysfs_emit(buf,
			  "product_name=%s\n"
			  "board_name=%s\n"
			  "bios_version=%s\n"
			  "series=%s\n"
			  "cpu_fans=%u\n"
			  "sys_fans=%u\n"
			  "gpu_fans=%u\n"
			  "led_init_len=%u\n",
			  prod ? prod : "unknown",
			  board ? board : "unknown",
			  bios ? bios : "unknown",
			  ps_series_str(data->series),
			  data->cpu_fans,
			  data->sys_fans,
			  data->gpu_fans,
			  data->led_init_len);
}
static DEVICE_ATTR_RO(device_info);

/* Always-present core & compatibility attributes */
static struct attribute *ps_core_attrs[] = {
	&dev_attr_power_mode.attr,
	&dev_attr_available_power_modes.attr,
	&dev_attr_available_fans.attr,
	&dev_attr_fan_mode.attr,
	&dev_attr_kbd_rgb_effect.attr,
	&dev_attr_kbd_rgb_zones.attr,
	&dev_attr_lightbar_behavior.attr,
	&dev_attr_lightbar_color.attr,
	&dev_attr_lightbar_effect.attr,
	&dev_attr_smbios_type172.attr,
	&dev_attr_wmi_capabilities.attr,
	&dev_attr_device_info.attr,
	NULL
};

static const struct attribute_group ps_core_group = {
	.attrs = ps_core_attrs,
};

/* Conditionally visible per-fan & optional WMI attributes */
static struct attribute *ps_opt_attrs[] = {
	&dev_attr_cpu_fan_mode.attr,
	&dev_attr_cpu_fan_speed.attr,
	&dev_attr_gpu_fan_mode.attr,
	&dev_attr_gpu_fan_speed.attr,
	&dev_attr_gpu1_fan_mode.attr,
	&dev_attr_gpu1_fan_speed.attr,
	&dev_attr_sys1_fan_mode.attr,
	&dev_attr_sys1_fan_speed.attr,
	&dev_attr_sys2_fan_mode.attr,
	&dev_attr_sys2_fan_speed.attr,
	&dev_attr_gpu2_fan_mode.attr,
	&dev_attr_gpu2_fan_speed.attr,
	&dev_attr_turbo_led.attr,
	&dev_attr_lcd_overdrive.attr,
	&dev_attr_boot_sound_logo.attr,
	&dev_attr_gpu_mode.attr,
	&dev_attr_win_key_lock.attr,
	&dev_attr_kbd_timeout_30s.attr,
	&dev_attr_usb_charging.attr,
	&dev_attr_battery_charge_limit.attr,
	NULL
};

static umode_t ps_opt_is_visible(struct kobject *kobj, struct attribute *attr, int n)
{
	struct device *dev = kobj_to_dev(kobj);
	struct ps_data *data = dev_get_drvdata(dev);

	if (attr == &dev_attr_cpu_fan_mode.attr || attr == &dev_attr_cpu_fan_speed.attr)
		return data->fan_present[PS_SLOT_CPU] ? attr->mode : 0;
	if (attr == &dev_attr_gpu_fan_mode.attr || attr == &dev_attr_gpu_fan_speed.attr ||
	    attr == &dev_attr_gpu1_fan_mode.attr || attr == &dev_attr_gpu1_fan_speed.attr)
		return data->fan_present[PS_SLOT_GPU1] ? attr->mode : 0;
	if (attr == &dev_attr_sys1_fan_mode.attr || attr == &dev_attr_sys1_fan_speed.attr)
		return data->fan_present[PS_SLOT_SYS1] ? attr->mode : 0;
	if (attr == &dev_attr_sys2_fan_mode.attr || attr == &dev_attr_sys2_fan_speed.attr)
		return data->fan_present[PS_SLOT_SYS2] ? attr->mode : 0;
	if (attr == &dev_attr_gpu2_fan_mode.attr || attr == &dev_attr_gpu2_fan_speed.attr)
		return data->fan_present[PS_SLOT_GPU2] ? attr->mode : 0;

	if (attr == &dev_attr_turbo_led.attr)
		return data->cap_turbo_led ? attr->mode : 0;
	if (attr == &dev_attr_lcd_overdrive.attr)
		return data->cap_lcd_overdrive ? attr->mode : 0;
	if (attr == &dev_attr_boot_sound_logo.attr)
		return data->cap_boot_sound_logo ? attr->mode : 0;
	if (attr == &dev_attr_gpu_mode.attr)
		return data->cap_gpu_mode ? attr->mode : 0;
	if (attr == &dev_attr_win_key_lock.attr)
		return data->cap_win_key_lock ? attr->mode : 0;
	if (attr == &dev_attr_kbd_timeout_30s.attr)
		return data->cap_kbd_timeout_30s ? attr->mode : 0;
	if (attr == &dev_attr_usb_charging.attr)
		return data->cap_usb_charging ? attr->mode : 0;
	if (attr == &dev_attr_battery_charge_limit.attr)
		return data->cap_battery_limit ? attr->mode : 0;

	return attr->mode;
}

static const struct attribute_group ps_opt_group = {
	.attrs = ps_opt_attrs,
	.is_visible = ps_opt_is_visible,
};

static const struct attribute_group *ps_groups[] = {
	&ps_core_group,
	&ps_opt_group,
	NULL
};

/* ---- Primary WMI Driver (AcerGamingFunction) ---- */

static void ps_probe_apge_caps(struct ps_data *data)
{
	u64 out = 0;

	if (ps_apge_get(PS_APGE_SEL_LCD_OVERDRIVE, &out) == 0 && (out & 0xFF) == 0)
		data->cap_lcd_overdrive = true;

	if (ps_apge_get(PS_APGE_SEL_WIN_KEY, &out) == 0 && (out & 0xFF) == 0)
		data->cap_win_key_lock = true;

	if (ps_apge_get(PS_APGE_SEL_BACKLIGHT_GET, &out) == 0 && (out & 0xFF) == 0) {
		data->cap_kbd_timeout_30s = true;
		data->kbd_timeout_30s = ((out >> 40) & 0xFF) != 0;
	}
}

static void ps_probe_battery_caps(struct ps_data *data)
{
	bool bat_sup = false;

	if (ps_battery_get_health(data, &bat_sup, NULL) == 0 && bat_sup)
		data->cap_battery_limit = true;
}

static void ps_refresh_primary_caps(bool probe_apge, bool probe_battery)
{
	struct ps_data *primary;
	struct wmi_device *wdev = NULL;

	mutex_lock(&ps_primary_lock);
	mutex_lock(&ps_aux_lock);
	primary = ps_primary_data;
	if (primary && primary->wdev) {
		wdev = primary->wdev;
		get_device(&wdev->dev);
	}
	mutex_unlock(&ps_aux_lock);

	if (!wdev) {
		mutex_unlock(&ps_primary_lock);
		return;
	}

	if (probe_apge)
		ps_probe_apge_caps(primary);
	if (probe_battery)
		ps_probe_battery_caps(primary);

	sysfs_update_group(&wdev->dev.kobj, &ps_opt_group);
	kobject_uevent(&wdev->dev.kobj, KOBJ_CHANGE);
	put_device(&wdev->dev);
	mutex_unlock(&ps_primary_lock);
}

static void ps_probe_capabilities(struct ps_data *data)
{
	u64 out = 0;
	long tmp = 0;

	if (ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_DGPU_MODE_CAP, &out) == 0 &&
	    (out & 0xFF) == 0)
		data->dgpu_mode_cap = (u32)(out >> 8);

	if (ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_AUDIO_INVERT_CAP, &out) == 0 &&
	    (out & 0xFF) == 0)
		data->audio_invert_cap = (u32)(out >> 8);

	if (ps_wmi_eval_u32(data, PS_WMI_GET_GAMING_LED, 1, &out) == 0 && (out & 0xFF) == 0)
		data->cap_turbo_led = true;

	if (ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_GPU_MODE, &out) == 0 &&
	    (out & 0xFF) == 0) {
		u8 mode = (out >> 8) & 0xFF;

		if (mode >= 1 && mode <= 3)
			data->cap_gpu_mode = true;
	}

	if (ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_BOOT_SOUND_LOGO, &out) == 0 &&
	    (out & 0xFF) == 0)
		data->cap_boot_sound_logo = true;

	if (ps_wmi_eval_u32(data, PS_WMI_GET_MISC_SETTING, PS_MISC_USB_CHARGING, &out) == 0 &&
	    (out & 0xFF) == 0)
		data->cap_usb_charging = true;

	ps_probe_apge_caps(data);
	ps_probe_battery_caps(data);

	if (ps_get_sysinfo_val(data, PS_SYSINFO_GPU2_TEMP, &tmp) == 0 && tmp > 0)
		data->has_gpu2_temp = true;
}

static int ps_wmi_probe(struct wmi_device *wdev, const void *context)
{
	struct ps_data *data;
	u64 sys_cfg = 0;
	int ret, z;

	data = devm_kzalloc(&wdev->dev, sizeof(*data), GFP_KERNEL);
	if (!data)
		return -ENOMEM;

	data->wdev = wdev;
	mutex_init(&data->lock);
	dev_set_drvdata(&wdev->dev, data);

	/* Detect series and SMBIOS Type 172 capabilities */
	data->series = ps_detect_series();
	data->led_init_len = 16;
	dmi_walk(ps_smbios_detect, data);

	/*
	 * Query supported fan topology via GetGamingSysInfo(0).
	 * AcerAgentService.exe::FUN_14003c9d0 extracts (uint16_t)(out >> 24):
	 *   BIT(1) = CPU, BIT(3) = SYS1, BIT(5) = GPU1, BIT(7) = SYS2, BIT(8) = GPU2
	 */
	if (ps_wmi_eval_u32(data, PS_WMI_GET_GAMING_SYS_INFO, PS_SYSINFO_CONFIG, &sys_cfg) == 0 &&
	    (sys_cfg & 0xFF) == 0) {
		u32 fan_bits = (u32)((sys_cfg >> 24) & 0xFFFF);

		data->sysinfo_fan_mask = fan_bits;
		data->fan_present[PS_SLOT_CPU]  = !!(fan_bits & BIT(1));
		data->fan_present[PS_SLOT_SYS1] = !!(fan_bits & BIT(3));
		data->fan_present[PS_SLOT_GPU1] = !!(fan_bits & BIT(5));
		data->fan_present[PS_SLOT_SYS2] = !!(fan_bits & BIT(7));
		data->fan_present[PS_SLOT_GPU2] = !!(fan_bits & BIT(8));
	}
	if (!data->fan_present[PS_SLOT_CPU] && !data->fan_present[PS_SLOT_SYS1] &&
	    !data->fan_present[PS_SLOT_SYS2] && !data->fan_present[PS_SLOT_GPU1] &&
	    !data->fan_present[PS_SLOT_GPU2]) {
		data->fan_present[PS_SLOT_CPU] = true;
		data->fan_present[PS_SLOT_GPU1] = true;
	}

	data->cpu_fans = data->fan_present[PS_SLOT_CPU] ? 1 : 0;
	data->sys_fans = (data->fan_present[PS_SLOT_SYS1] ? 1 : 0) +
			 (data->fan_present[PS_SLOT_SYS2] ? 1 : 0);
	data->gpu_fans = (data->fan_present[PS_SLOT_GPU1] ? 1 : 0) +
			 (data->fan_present[PS_SLOT_GPU2] ? 1 : 0);

	ps_init_profile_mapping(data);
	ps_probe_capabilities(data);

	/* Initialize keyboard zone state */
	data->kbd_brightness = 100;
	data->kbd_mode = 0;
	data->kbd_speed = 5;
	data->kbd_direction = 1;
	data->kbd_color[0] = 0;
	data->kbd_color[1] = 200;
	data->kbd_color[2] = 255;
	for (z = 0; z < 4; z++) {
		data->zone_colors[z][0] = 0;
		data->zone_colors[z][1] = 200;
		data->zone_colors[z][2] = 255;
	}
	ps_enable_kbd_zones(data, 0x0F);

	ps_pp_register(data);

	data->hwmon_dev = devm_hwmon_device_register_with_info(&wdev->dev, DRIVER_NAME,
							       data, &ps_hwmon_chip_info, NULL);
	if (IS_ERR(data->hwmon_dev)) {
		dev_warn(&wdev->dev, "hwmon registration failed: %ld\n",
			 PTR_ERR(data->hwmon_dev));
		data->hwmon_dev = NULL;
	}

	data->kbd_led.name = "predator::kbd_backlight";
	data->kbd_led.max_brightness = 100;
	data->kbd_led.brightness_set_blocking = ps_kbd_led_set;
	data->kbd_led.brightness_get = ps_kbd_led_get;
	ret = devm_led_classdev_register(&wdev->dev, &data->kbd_led);
	if (ret)
		dev_warn(&wdev->dev, "keyboard LED registration failed: %d\n", ret);

	mutex_lock(&ps_aux_lock);
	ps_primary_data = data;
	mutex_unlock(&ps_aux_lock);

	dev_info(&wdev->dev,
		 "PredatorSense WMI driver initialized (series=%s, fan_mask=0x%04x, cpu=%u, sys=%u, gpu=%u, led_init_len=%u)\n",
		 ps_series_str(data->series), data->sysinfo_fan_mask,
		 data->cpu_fans, data->sys_fans, data->gpu_fans, data->led_init_len);
	return 0;
}

static void ps_wmi_remove(struct wmi_device *wdev)
{
	struct ps_data *data = dev_get_drvdata(&wdev->dev);

	mutex_lock(&ps_aux_lock);
	if (ps_primary_data && ps_primary_data->wdev == wdev)
		ps_primary_data = NULL;
	mutex_unlock(&ps_aux_lock);

	/* Ensure any in-flight ps_refresh_primary_caps() finishes before devres frees data */
	mutex_lock(&ps_primary_lock);
	mutex_unlock(&ps_primary_lock);

	if (data)
		ps_pp_unregister(data);

	dev_info(&wdev->dev, "PredatorSense WMI driver removed\n");
}

static const struct wmi_device_id ps_wmi_id_table[] = {
	{ ACER_GAMING_WMI_GUID, NULL },
	{ }
};
MODULE_DEVICE_TABLE(wmi, ps_wmi_id_table);

static struct wmi_driver ps_wmi_driver = {
	.driver = {
		.name = DRIVER_NAME,
		.dev_groups = ps_groups,
	},
	.id_table = ps_wmi_id_table,
	.probe = ps_wmi_probe,
	.remove = ps_wmi_remove,
};

/* ---- Optional APGeAction WMI Driver ---- */

static int ps_apge_action_probe(struct wmi_device *wdev, const void *context)
{
	mutex_lock(&ps_aux_lock);
	ps_apge_action_wdev = wdev;
	mutex_unlock(&ps_aux_lock);
	ps_refresh_primary_caps(true, false);
	dev_info(&wdev->dev, "PredatorSense APGeAction WMI interface bound\n");
	return 0;
}

static void ps_apge_action_remove(struct wmi_device *wdev)
{
	mutex_lock(&ps_aux_lock);
	if (ps_apge_action_wdev == wdev)
		ps_apge_action_wdev = NULL;
	mutex_unlock(&ps_aux_lock);

	/* Ensure any in-flight APGeAction WMI call completes before unbind finishes */
	mutex_lock(&ps_apge_lock);
	mutex_unlock(&ps_apge_lock);
}

static const struct wmi_device_id ps_apge_action_id_table[] = {
	{ ACER_APGE_ACTION_WMI_GUID, NULL },
	{ }
};
MODULE_DEVICE_TABLE(wmi, ps_apge_action_id_table);

static struct wmi_driver ps_apge_action_driver = {
	.driver = {
		.name = "predator_sense_action",
	},
	.id_table = ps_apge_action_id_table,
	.probe = ps_apge_action_probe,
	.remove = ps_apge_action_remove,
};

/* ---- Optional APGeEvent WMI Driver ---- */

static void ps_handle_apge_event(struct wmi_device *wdev, const u8 *buf, size_t len)
{
	char ev_str[40];
	char sub_str[32];
	char param_str[32];
	char *envp[] = { ev_str, sub_str, param_str, NULL };
	u8 ev_type, b1, b2;
	struct ps_data *primary;
	struct input_dev *idev;

	if (!buf || len < 2)
		return;

	ev_type = buf[0];
	b1 = buf[1];
	b2 = len >= 3 ? buf[2] : 0;

	snprintf(sub_str, sizeof(sub_str), "PS_SUBTYPE=0x%02x", b1);
	snprintf(param_str, sizeof(param_str), "PS_PARAM=0x%02x", b2);

	switch (ev_type) {
	case 0x01:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=hotkey");
		break;
	case 0x05:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=typec_dp_warning");
		break;
	case 0x06:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=thermal");
		break;
	case 0x07:
		if (b1 == 0x04 || b1 == 0x05)
			snprintf(ev_str, sizeof(ev_str), "PS_EVENT=turbo_hotkey");
		else
			snprintf(ev_str, sizeof(ev_str), "PS_EVENT=mode_hotkey");
		break;
	case 0x08:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=ac_status");
		break;
	case 0x09:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=battery_boost");
		break;
	case 0x0A:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=sim_card");
		break;
	case 0x0B:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=battery_calibration");
		break;
	case 0x10:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=battery_charging");
		break;
	default:
		snprintf(ev_str, sizeof(ev_str), "PS_EVENT=unknown_0x%02x", ev_type);
		break;
	}

	kobject_uevent_env(&wdev->dev.kobj, KOBJ_CHANGE, envp);

	mutex_lock(&ps_aux_lock);
	primary = ps_primary_data;
	idev = ps_event_input_dev;
	if (ev_type == 0x07 && (b1 == 0x04 || b1 == 0x05) && idev) {
		input_report_key(idev, KEY_PROG1, 1);
		input_sync(idev);
		input_report_key(idev, KEY_PROG1, 0);
		input_sync(idev);
	} else if (ev_type == 0x01 && idev) {
		input_report_key(idev, KEY_PROG3, 1);
		input_sync(idev);
		input_report_key(idev, KEY_PROG3, 0);
		input_sync(idev);
	}
	if (primary && primary->wdev)
		kobject_uevent_env(&primary->wdev->dev.kobj, KOBJ_CHANGE, envp);
	if (primary && (ev_type == 0x06 || ev_type == 0x07 || ev_type == 0x08))
		ps_pp_notify(primary);
	mutex_unlock(&ps_aux_lock);
}

#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 0, 0)
static void ps_apge_event_notify_new(struct wmi_device *wdev, const struct wmi_buffer *buf)
{
	if (!buf || !buf->data)
		return;
	ps_handle_apge_event(wdev, buf->data, buf->length);
}
#else
static void ps_apge_event_notify(struct wmi_device *wdev, union acpi_object *obj)
{
	if (!obj)
		return;
	if (obj->type == ACPI_TYPE_BUFFER) {
		ps_handle_apge_event(wdev, obj->buffer.pointer, obj->buffer.length);
	} else if (obj->type == ACPI_TYPE_INTEGER) {
		__le64 le = cpu_to_le64(obj->integer.value);

		ps_handle_apge_event(wdev, (const u8 *)&le, sizeof(le));
	}
}
#endif

static int ps_apge_event_probe(struct wmi_device *wdev, const void *context)
{
	struct input_dev *idev;
	int ret;

	idev = devm_input_allocate_device(&wdev->dev);
	if (!idev)
		return -ENOMEM;

	idev->name = "PredatorSense WMI hotkeys";
	idev->phys = "wmi/input0";
	idev->id.bustype = BUS_HOST;
	set_bit(EV_KEY, idev->evbit);
	set_bit(KEY_PROG1, idev->keybit);
	set_bit(KEY_PROG3, idev->keybit);

	ret = input_register_device(idev);
	if (ret) {
		dev_warn(&wdev->dev, "input device registration failed: %d\n", ret);
		idev = NULL;
	}

	mutex_lock(&ps_aux_lock);
	ps_apge_event_wdev = wdev;
	ps_event_input_dev = idev;
	mutex_unlock(&ps_aux_lock);

	dev_info(&wdev->dev, "PredatorSense APGeEvent WMI interface bound\n");
	return 0;
}

static void ps_apge_event_remove(struct wmi_device *wdev)
{
	mutex_lock(&ps_aux_lock);
	if (ps_apge_event_wdev == wdev) {
		ps_apge_event_wdev = NULL;
		ps_event_input_dev = NULL;
	}
	mutex_unlock(&ps_aux_lock);
}

static const struct wmi_device_id ps_apge_event_id_table[] = {
	{ ACER_APGE_EVENT_WMI_GUID, NULL },
	{ }
};
MODULE_DEVICE_TABLE(wmi, ps_apge_event_id_table);

static struct wmi_driver ps_apge_event_driver = {
	.driver = {
		.name = "predator_sense_event",
	},
	.id_table = ps_apge_event_id_table,
	.probe = ps_apge_event_probe,
	.remove = ps_apge_event_remove,
#if LINUX_VERSION_CODE >= KERNEL_VERSION(7, 0, 0)
	.min_event_size = 1,
	.notify_new = ps_apge_event_notify_new,
#else
	.no_notify_data = false,
	.notify = ps_apge_event_notify,
#endif
};

/* ---- Optional BatteryControl WMI Driver ---- */

static int ps_battery_probe(struct wmi_device *wdev, const void *context)
{
	mutex_lock(&ps_aux_lock);
	ps_battery_wdev = wdev;
	mutex_unlock(&ps_aux_lock);
	ps_refresh_primary_caps(false, true);
	dev_info(&wdev->dev, "PredatorSense BatteryControl WMI interface bound\n");
	return 0;
}

static void ps_battery_remove(struct wmi_device *wdev)
{
	mutex_lock(&ps_aux_lock);
	if (ps_battery_wdev == wdev)
		ps_battery_wdev = NULL;
	mutex_unlock(&ps_aux_lock);

	/* Ensure any in-flight BatteryControl WMI call completes before unbind finishes */
	mutex_lock(&ps_battery_lock);
	mutex_unlock(&ps_battery_lock);
}

static const struct wmi_device_id ps_battery_id_table[] = {
	{ ACER_BATTERY_WMI_GUID, NULL },
	{ }
};
MODULE_DEVICE_TABLE(wmi, ps_battery_id_table);

static struct wmi_driver ps_battery_driver = {
	.driver = {
		.name = "predator_sense_battery",
	},
	.id_table = ps_battery_id_table,
	.probe = ps_battery_probe,
	.remove = ps_battery_remove,
};

/* ---- Module Init & Exit ---- */

static bool ps_action_registered;
static bool ps_event_registered;
static bool ps_battery_registered;

static int __init ps_init(void)
{
	int ret;

	/*
	 * Register optional auxiliary WMI drivers BEFORE the primary driver so
	 * their wmi_device pointers are available when ps_wmi_probe() evaluates
	 * optional sysfs attribute visibility.
	 */
	if (wmi_driver_register(&ps_apge_action_driver) == 0)
		ps_action_registered = true;

	if (wmi_driver_register(&ps_apge_event_driver) == 0)
		ps_event_registered = true;

	if (wmi_driver_register(&ps_battery_driver) == 0)
		ps_battery_registered = true;

	ret = wmi_driver_register(&ps_wmi_driver);
	if (ret) {
		if (ps_battery_registered)
			wmi_driver_unregister(&ps_battery_driver);
		if (ps_event_registered)
			wmi_driver_unregister(&ps_apge_event_driver);
		if (ps_action_registered)
			wmi_driver_unregister(&ps_apge_action_driver);
		return ret;
	}

	return 0;
}

static void __exit ps_exit(void)
{
	wmi_driver_unregister(&ps_wmi_driver);
	if (ps_battery_registered)
		wmi_driver_unregister(&ps_battery_driver);
	if (ps_event_registered)
		wmi_driver_unregister(&ps_apge_event_driver);
	if (ps_action_registered)
		wmi_driver_unregister(&ps_apge_action_driver);
}

module_init(ps_init);
module_exit(ps_exit);

MODULE_AUTHOR("PredatorSense Linux Port");
MODULE_DESCRIPTION("Acer PredatorSense 5.x WMI Driver (Predator, Triton, Nitro)");
MODULE_LICENSE("GPL");
MODULE_VERSION("1.1.1");
