// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * predator_sense.c - Linux WMI driver for Acer PredatorSense 5.x (PHN16-71 & compatible)
 *
 * Implements power profiles (platform_profile), fan mode & custom speed control,
 * CPU/GPU temperature & fan RPM hwmon sensors, Turbo LED, and 4-zone EC RGB
 * keyboard backlight control via AcerGamingFunction (WMID_GUID4).
 */

#include <linux/acpi.h>
#include <linux/dmi.h>
#include <linux/hwmon.h>
#include <linux/kernel.h>
#include <linux/leds.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_profile.h>
#include <linux/slab.h>
#include <linux/types.h>
#include <linux/wmi.h>

#define DRIVER_NAME "predator_sense"
#define ACER_GAMING_WMI_GUID "7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56"

/* AcerGamingFunction WMI method IDs */
#define PS_WMI_SET_GAMING_LED		2
#define PS_WMI_GET_GAMING_LED		4
#define PS_WMI_GET_GAMING_SYS_INFO	5
#define PS_WMI_SET_GAMING_RGB_KB	6
#define PS_WMI_SET_FAN_BEHAVIOR		14
#define PS_WMI_GET_FAN_BEHAVIOR		15
#define PS_WMI_SET_FAN_SPEED		16
#define PS_WMI_GET_FAN_SPEED		17
#define PS_WMI_SET_KB_BACKLIGHT		20
#define PS_WMI_GET_KB_BACKLIGHT		21
#define PS_WMI_SET_MISC_SETTING		22
#define PS_WMI_GET_MISC_SETTING		23

/* GetGamingMiscSetting / SetGamingMiscSetting indices */
#define PS_MISC_SUPPORTED_PROFILES	0x0A
#define PS_MISC_OPERATING_MODE		0x0B

/* Operating mode IDs (PredatorSense 5.2.109) */
#define PS_OP_MODE_QUIET		0
#define PS_OP_MODE_BALANCED		1
#define PS_OP_MODE_EXTREME		4
#define PS_OP_MODE_TURBO		5
#define PS_OP_MODE_ECO			6

/* GetGamingSysInfo commands */
#define PS_SYSINFO_CONFIG		0x0000
#define PS_SYSINFO_CPU_TEMP		0x0101
#define PS_SYSINFO_CPU_FAN_RPM		0x0201
#define PS_SYSINFO_SYS_TEMP		0x0301
#define PS_SYSINFO_GPU1_FAN_RPM		0x0601
#define PS_SYSINFO_GPU1_TEMP		0x0A01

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

struct ps_data {
	struct wmi_device *wdev;
	struct device *ppdev;
	struct device *hwmon_dev;
	struct led_classdev kbd_led;
	struct mutex lock;

	u32 supported_profiles;
	u8 cpu_fans;
	u8 sys_fans;
	u8 gpu_fans;
	u8 led_init_len;

	u8 kbd_brightness;
	u8 kbd_mode;
	u8 kbd_speed;
	u8 kbd_direction;
	u8 kbd_color[3];
	u8 zone_colors[4][3];
};

static int ps_wmi_eval_u32_u64(struct ps_data *data, u32 method_id, u32 in_val, u64 *out_val)
{
	struct acpi_buffer in = { sizeof(in_val), &in_val };
	struct acpi_buffer out = { ACPI_ALLOCATE_BUFFER, NULL };
	union acpi_object *obj;
	acpi_status status;
	int ret = 0;

	mutex_lock(&data->lock);
	status = wmidev_evaluate_method(data->wdev, 0, method_id, &in, &out);
	mutex_unlock(&data->lock);

	if (ACPI_FAILURE(status))
		return -EIO;

	obj = out.pointer;
	if (obj && out_val) {
		if (obj->type == ACPI_TYPE_INTEGER) {
			*out_val = obj->integer.value;
		} else if (obj->type == ACPI_TYPE_BUFFER) {
			if (obj->buffer.length >= sizeof(u64))
				*out_val = le64_to_cpup((__le64 *)obj->buffer.pointer);
			else if (obj->buffer.length >= sizeof(u32))
				*out_val = le32_to_cpup((__le32 *)obj->buffer.pointer);
			else
				ret = -ENOMSG;
		} else {
			ret = -ENOMSG;
		}
	}

	kfree(obj);
	return ret;
}

static int ps_wmi_eval_u64(struct ps_data *data, u32 method_id, u64 in_val, u64 *out_val)
{
	struct acpi_buffer in = { sizeof(in_val), &in_val };
	struct acpi_buffer out = { ACPI_ALLOCATE_BUFFER, NULL };
	union acpi_object *obj;
	acpi_status status;
	int ret = 0;

	mutex_lock(&data->lock);
	status = wmidev_evaluate_method(data->wdev, 0, method_id, &in, &out);
	mutex_unlock(&data->lock);

	if (ACPI_FAILURE(status))
		return -EIO;

	obj = out.pointer;
	if (obj && out_val) {
		if (obj->type == ACPI_TYPE_INTEGER) {
			*out_val = obj->integer.value;
		} else if (obj->type == ACPI_TYPE_BUFFER) {
			if (obj->buffer.length >= sizeof(u64))
				*out_val = le64_to_cpup((__le64 *)obj->buffer.pointer);
			else if (obj->buffer.length >= sizeof(u32))
				*out_val = le32_to_cpup((__le32 *)obj->buffer.pointer);
			else
				ret = -ENOMSG;
		} else {
			ret = -ENOMSG;
		}
	}

	kfree(obj);
	return ret;
}

static int ps_wmi_eval_buf(struct ps_data *data, u32 method_id, const u8 *buf, size_t len)
{
	struct acpi_buffer in = { len, (void *)buf };
	struct acpi_buffer out = { ACPI_ALLOCATE_BUFFER, NULL };
	acpi_status status;

	mutex_lock(&data->lock);
	status = wmidev_evaluate_method(data->wdev, 0, method_id, &in, &out);
	mutex_unlock(&data->lock);

	kfree(out.pointer);
	return ACPI_FAILURE(status) ? -EIO : 0;
}

static void ps_smbios_detect(const struct dmi_header *dm, void *priv)
{
	struct ps_data *data = priv;
	const u8 *d = (const u8 *)dm;

	if (dm->type != PS_SMBIOS_TYPE_ACER || dm->length < 6)
		return;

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

static int ps_enable_kbd_zones(struct ps_data *data, u8 zone_mask)
{
	u8 buf[16] = { 0 };
	size_t len = data->led_init_len ? data->led_init_len : 16;

	buf[0] = 0x08;
	buf[5] = zone_mask & 0x0F;
	return ps_wmi_eval_buf(data, PS_WMI_SET_GAMING_LED, buf, len);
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

	/* Exact 16-byte layout from AcerECKeyboardController.dll::SetMode */
	payload[0] = mode;
	payload[1] = speed;
	payload[2] = brightness;
	payload[3] = direction;
	payload[4] = r;
	payload[5] = g;
	payload[6] = b;
	payload[7] = 0x00;
	payload[8] = 0x03;
	payload[9] = 0x01;

	ret = ps_wmi_eval_buf(data, PS_WMI_SET_KB_BACKLIGHT, payload, sizeof(payload));
	if (!ret) {
		data->kbd_mode = mode;
		data->kbd_speed = speed;
		data->kbd_brightness = brightness;
		data->kbd_direction = direction;
		data->kbd_color[0] = r;
		data->kbd_color[1] = g;
		data->kbd_color[2] = b;
	}
	return ret;
}

static int ps_set_kbd_static_zones(struct ps_data *data, u8 brightness, const u8 colors[4][3])
{
	u8 payload[16] = { 0 };
	int ret, z;

	if (brightness > 100)
		return -EINVAL;

	ret = ps_enable_kbd_zones(data, brightness > 0 ? 0x0F : 0x00);
	if (ret)
		return ret;

	/* Tell EC to switch to static mode with requested brightness */
	payload[2] = brightness;
	payload[8] = 0x03;
	payload[9] = 0x01;
	ret = ps_wmi_eval_buf(data, PS_WMI_SET_KB_BACKLIGHT, payload, sizeof(payload));
	if (ret)
		return ret;

	for (z = 0; z < 4; z++) {
		u64 val = ((u64)colors[z][0] << 24) |
			  ((u64)colors[z][1] << 16) |
			  ((u64)colors[z][2] << 8)  |
			  BIT(z);
		ret = ps_wmi_eval_u64(data, PS_WMI_SET_GAMING_RGB_KB, val, NULL);
		if (ret)
			return ret;
		memcpy(data->zone_colors[z], colors[z], 3);
	}

	data->kbd_mode = 0;
	data->kbd_brightness = brightness;
	return 0;
}

/* ---- Power / Operating Mode ---- */

static int ps_get_operating_mode(struct ps_data *data, u8 *mode)
{
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32_u64(data, PS_WMI_GET_MISC_SETTING, PS_MISC_OPERATING_MODE, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	*mode = (out >> 8) & 0xFF;
	return 0;
}

static int ps_set_operating_mode(struct ps_data *data, u8 mode)
{
	u64 out = 0;
	u64 input = PS_MISC_OPERATING_MODE | ((u64)mode << 8);
	int ret;

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_MISC_SETTING, input, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	/* Sync Turbo LED with Turbo operating mode */
	ps_wmi_eval_u64(data, PS_WMI_SET_GAMING_LED,
			mode == PS_OP_MODE_TURBO ? 0x10001ULL : 0x00001ULL, NULL);
	return 0;
}

static int ps_platform_profile_probe(void *drvdata, unsigned long *choices)
{
	struct ps_data *data = drvdata;
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32_u64(data, PS_WMI_GET_MISC_SETTING, PS_MISC_SUPPORTED_PROFILES, &out);
	if (ret || (out & 0xFF) != 0) {
		/* Fallback to PHN16-71 standard Predator profiles if query fails */
		data->supported_profiles = BIT(PS_OP_MODE_QUIET) |
					   BIT(PS_OP_MODE_BALANCED) |
					   BIT(PS_OP_MODE_EXTREME) |
					   BIT(PS_OP_MODE_TURBO) |
					   BIT(PS_OP_MODE_ECO);
	} else {
		data->supported_profiles = (u32)(out >> 8);
	}

	if (data->supported_profiles & BIT(PS_OP_MODE_ECO))
		set_bit(PLATFORM_PROFILE_LOW_POWER, choices);
	if (data->supported_profiles & BIT(PS_OP_MODE_QUIET))
		set_bit(PLATFORM_PROFILE_QUIET, choices);
	if (data->supported_profiles & BIT(PS_OP_MODE_BALANCED))
		set_bit(PLATFORM_PROFILE_BALANCED, choices);
	if (data->supported_profiles & BIT(PS_OP_MODE_EXTREME))
		set_bit(PLATFORM_PROFILE_BALANCED_PERFORMANCE, choices);
	if (data->supported_profiles & BIT(PS_OP_MODE_TURBO))
		set_bit(PLATFORM_PROFILE_PERFORMANCE, choices);

	return 0;
}

static int ps_platform_profile_get(struct device *dev, enum platform_profile_option *profile)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 mode = 0;
	int ret;

	ret = ps_get_operating_mode(data, &mode);
	if (ret)
		return ret;

	switch (mode) {
	case PS_OP_MODE_ECO:
		*profile = PLATFORM_PROFILE_LOW_POWER;
		break;
	case PS_OP_MODE_QUIET:
		*profile = PLATFORM_PROFILE_QUIET;
		break;
	case PS_OP_MODE_BALANCED:
		*profile = PLATFORM_PROFILE_BALANCED;
		break;
	case PS_OP_MODE_EXTREME:
		*profile = PLATFORM_PROFILE_BALANCED_PERFORMANCE;
		break;
	case PS_OP_MODE_TURBO:
		*profile = PLATFORM_PROFILE_PERFORMANCE;
		break;
	default:
		return -EOPNOTSUPP;
	}
	return 0;
}

static int ps_platform_profile_set(struct device *dev, enum platform_profile_option profile)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 mode;

	switch (profile) {
	case PLATFORM_PROFILE_LOW_POWER:
		mode = PS_OP_MODE_ECO;
		break;
	case PLATFORM_PROFILE_QUIET:
		mode = PS_OP_MODE_QUIET;
		break;
	case PLATFORM_PROFILE_BALANCED:
		mode = PS_OP_MODE_BALANCED;
		break;
	case PLATFORM_PROFILE_BALANCED_PERFORMANCE:
		mode = PS_OP_MODE_EXTREME;
		break;
	case PLATFORM_PROFILE_PERFORMANCE:
		mode = PS_OP_MODE_TURBO;
		break;
	default:
		return -EOPNOTSUPP;
	}

	return ps_set_operating_mode(data, mode);
}

static const struct platform_profile_ops ps_platform_profile_ops = {
	.probe = ps_platform_profile_probe,
	.profile_get = ps_platform_profile_get,
	.profile_set = ps_platform_profile_set,
};

/* ---- Fan Behavior & Speed Helpers ---- */

static u32 ps_build_fan_mask(const struct ps_data *data)
{
	u32 mask = 0;
	int i;

	if (data->cpu_fans > 0)
		mask |= PS_FAN_MASK_CPU;
	for (i = 0; i < data->sys_fans && i < 2; i++)
		mask |= BIT(1 + i);
	for (i = 0; i < data->gpu_fans && i < 2; i++)
		mask |= BIT(3 + i);
	return mask;
}

static u64 ps_build_fan_behavior_input(u32 fan_mask, u8 cpu_b, u8 sys1_b, u8 sys2_b,
				       u8 gpu1_b, u8 gpu2_b)
{
	u64 modes = 0;

	if (fan_mask & PS_FAN_MASK_CPU)
		modes |= (u64)(cpu_b & 0x3) << 0;
	if (fan_mask & PS_FAN_MASK_SYS1)
		modes |= (u64)(sys1_b & 0x3) << 2;
	if (fan_mask & PS_FAN_MASK_SYS2)
		modes |= (u64)(sys2_b & 0x3) << 4;
	if (fan_mask & PS_FAN_MASK_GPU1)
		modes |= (u64)(gpu1_b & 0x3) << 6;
	if (fan_mask & PS_FAN_MASK_GPU2)
		modes |= (u64)(gpu2_b & 0x3) << 8;

	return (modes << 16) | fan_mask;
}

static int ps_get_fan_behaviors(struct ps_data *data, u8 *cpu_b, u8 *gpu1_b)
{
	u32 mask = ps_build_fan_mask(data);
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32_u64(data, PS_WMI_GET_FAN_BEHAVIOR, mask, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	if (cpu_b)
		*cpu_b = (out >> 8) & 0x3;
	if (gpu1_b)
		*gpu1_b = (out >> 14) & 0x3;
	return 0;
}

static int ps_set_single_fan_behavior(struct ps_data *data, u32 single_mask, u8 behavior)
{
	u64 in_val = 0;
	u64 out = 0;
	int ret;

	if (behavior < PS_FAN_BEHAVIOR_AUTO || behavior > PS_FAN_BEHAVIOR_CUSTOM)
		return -EINVAL;

	in_val = ps_build_fan_behavior_input(single_mask, behavior, behavior, behavior,
					     behavior, behavior);
	ret = ps_wmi_eval_u64(data, PS_WMI_SET_FAN_BEHAVIOR, in_val, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

static int ps_set_all_fans_behavior(struct ps_data *data, u8 behavior)
{
	u32 mask = ps_build_fan_mask(data);
	u64 in_val;
	u64 out = 0;
	int ret;

	if (behavior < PS_FAN_BEHAVIOR_AUTO || behavior > PS_FAN_BEHAVIOR_CUSTOM)
		return -EINVAL;

	in_val = ps_build_fan_behavior_input(mask, behavior, behavior, behavior,
					     behavior, behavior);
	ret = ps_wmi_eval_u64(data, PS_WMI_SET_FAN_BEHAVIOR, in_val, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

static int ps_get_fan_speed_pct(struct ps_data *data, u8 fan_id, u8 *pct)
{
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32_u64(data, PS_WMI_GET_FAN_SPEED, fan_id, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	*pct = (out >> 8) & 0xFF;
	return 0;
}

static int ps_set_fan_speed_pct(struct ps_data *data, u32 mask, u8 fan_id, u8 pct)
{
	u64 out = 0;
	int ret;

	if (pct > 100)
		return -EINVAL;

	ret = ps_set_single_fan_behavior(data, mask, PS_FAN_BEHAVIOR_CUSTOM);
	if (ret)
		return ret;

	ret = ps_wmi_eval_u64(data, PS_WMI_SET_FAN_SPEED, ((u64)pct << 8) | fan_id, &out);
	if (ret)
		return ret;
	return (out & 0xFF) ? -EIO : 0;
}

static int ps_get_sysinfo_val(struct ps_data *data, u32 cmd, long *val)
{
	u64 out = 0;
	int ret;

	ret = ps_wmi_eval_u32_u64(data, PS_WMI_GET_GAMING_SYS_INFO, cmd, &out);
	if (ret)
		return ret;
	if ((out & 0xFF) != 0)
		return -EIO;

	if (cmd == PS_SYSINFO_CPU_FAN_RPM || cmd == PS_SYSINFO_GPU1_FAN_RPM)
		*val = (out >> 8) & 0x1FFF;
	else
		*val = (out >> 8) & 0xFFFF;
	return 0;
}

/* ---- HWMON Interface ---- */

static umode_t ps_hwmon_is_visible(const void *drvdata, enum hwmon_sensor_types type,
				   u32 attr, int channel)
{
	switch (type) {
	case hwmon_temp:
		if (attr == hwmon_temp_input && channel < 3)
			return 0444;
		if (attr == hwmon_temp_label && channel < 3)
			return 0444;
		break;
	case hwmon_fan:
		if ((attr == hwmon_fan_input || attr == hwmon_fan_label) && channel < 2)
			return 0444;
		break;
	case hwmon_pwm:
		if ((attr == hwmon_pwm_input || attr == hwmon_pwm_enable) && channel < 2)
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
	u8 b_cpu = 1, b_gpu = 1, pct = 0;
	long tmp = 0;
	int ret;

	switch (type) {
	case hwmon_temp:
		if (attr != hwmon_temp_input)
			return -EOPNOTSUPP;
		if (channel == 0)
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_CPU_TEMP, &tmp);
		else if (channel == 1)
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_GPU1_TEMP, &tmp);
		else
			ret = ps_get_sysinfo_val(data, PS_SYSINFO_SYS_TEMP, &tmp);
		if (ret)
			return ret;
		*val = tmp * 1000L;
		return 0;
	case hwmon_fan:
		if (attr != hwmon_fan_input)
			return -EOPNOTSUPP;
		return ps_get_sysinfo_val(data,
					  channel == 0 ? PS_SYSINFO_CPU_FAN_RPM : PS_SYSINFO_GPU1_FAN_RPM,
					  val);
	case hwmon_pwm:
		if (attr == hwmon_pwm_enable) {
			ret = ps_get_fan_behaviors(data, &b_cpu, &b_gpu);
			if (ret)
				return ret;
			tmp = (channel == 0) ? b_cpu : b_gpu;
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
			ret = ps_get_fan_speed_pct(data,
						   channel == 0 ? PS_FAN_ID_CPU : PS_FAN_ID_GPU1,
						   &pct);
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
	static const char *const temp_labels[] = { "CPU", "GPU", "System" };
	static const char *const fan_labels[] = { "CPU Fan", "GPU Fan" };

	if (type == hwmon_temp && attr == hwmon_temp_label && channel < 3) {
		*str = temp_labels[channel];
		return 0;
	}
	if (type == hwmon_fan && attr == hwmon_fan_label && channel < 2) {
		*str = fan_labels[channel];
		return 0;
	}
	return -EOPNOTSUPP;
}

static int ps_hwmon_write(struct device *dev, enum hwmon_sensor_types type,
			  u32 attr, int channel, long val)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u32 mask = (channel == 0) ? PS_FAN_MASK_CPU : PS_FAN_MASK_GPU1;
	u8 fan_id = (channel == 0) ? PS_FAN_ID_CPU : PS_FAN_ID_GPU1;

	if (type != hwmon_pwm)
		return -EOPNOTSUPP;

	if (attr == hwmon_pwm_enable) {
		if (val == 0)
			return ps_set_single_fan_behavior(data, mask, PS_FAN_BEHAVIOR_TURBO);
		if (val == 1)
			return ps_set_single_fan_behavior(data, mask, PS_FAN_BEHAVIOR_CUSTOM);
		if (val == 2)
			return ps_set_single_fan_behavior(data, mask, PS_FAN_BEHAVIOR_AUTO);
		return -EINVAL;
	}

	if (attr == hwmon_pwm_input) {
		u8 pct = clamp_val(DIV_ROUND_CLOSEST(val * 100, 255), 0, 100);

		return ps_set_fan_speed_pct(data, mask, fan_id, pct);
	}

	return -EOPNOTSUPP;
}

static const struct hwmon_channel_info *const ps_hwmon_info[] = {
	HWMON_CHANNEL_INFO(temp,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL),
	HWMON_CHANNEL_INFO(fan,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL),
	HWMON_CHANNEL_INFO(pwm,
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
	u8 br = clamp_val((u8)brightness, 0, 100);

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

static const char *ps_mode_to_str(u8 mode)
{
	switch (mode) {
	case PS_OP_MODE_ECO: return "eco";
	case PS_OP_MODE_QUIET: return "quiet";
	case PS_OP_MODE_BALANCED: return "balanced";
	case PS_OP_MODE_EXTREME: return "extreme";
	case PS_OP_MODE_TURBO: return "turbo";
	default: return "unknown";
	}
}

static ssize_t power_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 mode = 0;
	int ret;

	ret = ps_get_operating_mode(data, &mode);
	if (ret)
		return ret;
	return sysfs_emit(buf, "%s\n", ps_mode_to_str(mode));
}

static ssize_t power_mode_store(struct device *dev, struct device_attribute *attr,
				const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 mode;
	int ret;

	if (sysfs_streq(buf, "eco") || sysfs_streq(buf, "low-power"))
		mode = PS_OP_MODE_ECO;
	else if (sysfs_streq(buf, "quiet"))
		mode = PS_OP_MODE_QUIET;
	else if (sysfs_streq(buf, "balanced"))
		mode = PS_OP_MODE_BALANCED;
	else if (sysfs_streq(buf, "extreme") || sysfs_streq(buf, "performance") ||
		 sysfs_streq(buf, "balanced-performance"))
		mode = PS_OP_MODE_EXTREME;
	else if (sysfs_streq(buf, "turbo"))
		mode = PS_OP_MODE_TURBO;
	else
		return -EINVAL;

	ret = ps_set_operating_mode(data, mode);
	if (ret)
		return ret;
	if (data->ppdev)
		platform_profile_notify(data->ppdev);
	return count;
}
static DEVICE_ATTR_RW(power_mode);

static ssize_t available_power_modes_show(struct device *dev, struct device_attribute *attr,
					  char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	int len = 0;

	if (data->supported_profiles & BIT(PS_OP_MODE_ECO))
		len += sysfs_emit_at(buf, len, "eco ");
	if (data->supported_profiles & BIT(PS_OP_MODE_QUIET))
		len += sysfs_emit_at(buf, len, "quiet ");
	if (data->supported_profiles & BIT(PS_OP_MODE_BALANCED))
		len += sysfs_emit_at(buf, len, "balanced ");
	if (data->supported_profiles & BIT(PS_OP_MODE_EXTREME))
		len += sysfs_emit_at(buf, len, "extreme ");
	if (data->supported_profiles & BIT(PS_OP_MODE_TURBO))
		len += sysfs_emit_at(buf, len, "turbo ");
	if (len > 0)
		buf[len - 1] = '\n';
	else
		len = sysfs_emit(buf, "\n");
	return len;
}
static DEVICE_ATTR_RO(available_power_modes);

static const char *ps_fan_behavior_to_str(u8 b)
{
	switch (b) {
	case PS_FAN_BEHAVIOR_AUTO: return "auto";
	case PS_FAN_BEHAVIOR_TURBO: return "turbo";
	case PS_FAN_BEHAVIOR_CUSTOM: return "custom";
	default: return "unknown";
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
	u8 cpu_b = 0, gpu_b = 0;
	int ret;

	ret = ps_get_fan_behaviors(data, &cpu_b, &gpu_b);
	if (ret)
		return ret;
	return sysfs_emit(buf, "%s\n",
			  cpu_b == gpu_b ? ps_fan_behavior_to_str(cpu_b) : "mixed");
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

static ssize_t cpu_fan_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 cpu_b = 0;
	int ret = ps_get_fan_behaviors(data, &cpu_b, NULL);

	return ret ? ret : sysfs_emit(buf, "%s\n", ps_fan_behavior_to_str(cpu_b));
}

static ssize_t cpu_fan_mode_store(struct device *dev, struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 b;
	int ret = ps_parse_fan_behavior(buf, &b);

	if (ret)
		return ret;
	ret = ps_set_single_fan_behavior(data, PS_FAN_MASK_CPU, b);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(cpu_fan_mode);

static ssize_t gpu_fan_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 gpu_b = 0;
	int ret = ps_get_fan_behaviors(data, NULL, &gpu_b);

	return ret ? ret : sysfs_emit(buf, "%s\n", ps_fan_behavior_to_str(gpu_b));
}

static ssize_t gpu_fan_mode_store(struct device *dev, struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 b;
	int ret = ps_parse_fan_behavior(buf, &b);

	if (ret)
		return ret;
	ret = ps_set_single_fan_behavior(data, PS_FAN_MASK_GPU1, b);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(gpu_fan_mode);

static ssize_t cpu_fan_speed_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 pct = 0;
	int ret = ps_get_fan_speed_pct(data, PS_FAN_ID_CPU, &pct);

	return ret ? ret : sysfs_emit(buf, "%u\n", pct);
}

static ssize_t cpu_fan_speed_store(struct device *dev, struct device_attribute *attr,
				   const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 pct;
	int ret;

	ret = kstrtou8(buf, 10, &pct);
	if (ret || pct > 100)
		return -EINVAL;
	ret = ps_set_fan_speed_pct(data, PS_FAN_MASK_CPU, PS_FAN_ID_CPU, pct);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(cpu_fan_speed);

static ssize_t gpu_fan_speed_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 pct = 0;
	int ret = ps_get_fan_speed_pct(data, PS_FAN_ID_GPU1, &pct);

	return ret ? ret : sysfs_emit(buf, "%u\n", pct);
}

static ssize_t gpu_fan_speed_store(struct device *dev, struct device_attribute *attr,
				   const char *buf, size_t count)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u8 pct;
	int ret;

	ret = kstrtou8(buf, 10, &pct);
	if (ret || pct > 100)
		return -EINVAL;
	ret = ps_set_fan_speed_pct(data, PS_FAN_MASK_GPU1, PS_FAN_ID_GPU1, pct);
	return ret ? ret : count;
}
static DEVICE_ATTR_RW(gpu_fan_speed);

static ssize_t turbo_led_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct ps_data *data = dev_get_drvdata(dev);
	u64 out = 0;
	int ret = ps_wmi_eval_u32_u64(data, PS_WMI_GET_GAMING_LED, 1, &out);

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

static struct attribute *ps_attrs[] = {
	&dev_attr_power_mode.attr,
	&dev_attr_available_power_modes.attr,
	&dev_attr_fan_mode.attr,
	&dev_attr_cpu_fan_mode.attr,
	&dev_attr_gpu_fan_mode.attr,
	&dev_attr_cpu_fan_speed.attr,
	&dev_attr_gpu_fan_speed.attr,
	&dev_attr_turbo_led.attr,
	&dev_attr_kbd_rgb_effect.attr,
	&dev_attr_kbd_rgb_zones.attr,
	NULL
};

ATTRIBUTE_GROUPS(ps);

/* ---- WMI Driver Probe & Remove ---- */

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

	/* Detect SMBIOS Type 172 for LED init buffer sizing */
	data->led_init_len = 16;
	dmi_walk(ps_smbios_detect, data);

	/* Query supported fan topology via GetGamingSysInfo(0) */
	if (ps_wmi_eval_u32_u64(data, PS_WMI_GET_GAMING_SYS_INFO, PS_SYSINFO_CONFIG, &sys_cfg) == 0 &&
	    (sys_cfg & 0xFF) == 0) {
		u32 fan_bits = (sys_cfg >> 16) & 0xFFFF;

		data->cpu_fans = (fan_bits & BIT(1)) ? 1 : 0;
		data->sys_fans = ((fan_bits & BIT(3)) ? 1 : 0) + ((fan_bits & BIT(7)) ? 1 : 0);
		data->gpu_fans = ((fan_bits & BIT(5)) ? 1 : 0) + ((fan_bits & BIT(8)) ? 1 : 0);
	}
	if (data->cpu_fans == 0 && data->gpu_fans == 0) {
		data->cpu_fans = 1;
		data->gpu_fans = 1;
	}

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

	data->ppdev = devm_platform_profile_register(&wdev->dev, DRIVER_NAME,
						     data, &ps_platform_profile_ops);
	if (IS_ERR(data->ppdev)) {
		dev_warn(&wdev->dev, "platform_profile registration failed: %ld\n",
			 PTR_ERR(data->ppdev));
		data->ppdev = NULL;
	}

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

	dev_info(&wdev->dev,
		 "PredatorSense WMI driver initialized (cpu_fans=%u, sys_fans=%u, gpu_fans=%u, led_init_len=%u)\n",
		 data->cpu_fans, data->sys_fans, data->gpu_fans, data->led_init_len);
	return 0;
}

static void ps_wmi_remove(struct wmi_device *wdev)
{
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

module_wmi_driver(ps_wmi_driver);

MODULE_AUTHOR("PredatorSense Linux Port");
MODULE_DESCRIPTION("Acer PredatorSense 5.x WMI Driver (Power, Fans, Sensors, RGB)");
MODULE_LICENSE("GPL");
