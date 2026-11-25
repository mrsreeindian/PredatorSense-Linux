# Acer Predator / Nitro / Triton Devices & Protocols Specification

Derived via reverse engineering of **PredatorSense 5.2.109** (`Predator Sense_Acer_5.2.109_W11x64_A.zip` / `extracted/PredatorSense_Acer_5.2.109_W11x64/`) using static configuration extraction and headless Ghidra (`tools/ghidra/ghidra_tool.py`) against `AcerAgentService.exe`, `AcerHardwareService.exe`, `AcerQAAgent.exe`, `AcerECLightbarController.dll`, `AcerECKeyboardController.dll`, `AcerUSBController.dll`, `DarfonUSBController.dll`, `SunrexUSBKeyboard.dll`, and UWP Electron assets (`203f545e452e4a19a7d769ada309f3da.appx::app.asar`).

---

## 1. Critical Fixes & Divergences vs `predatorsense-linux` `v0.1.0`

| Area | `v0.1.0` Behavior | Verified Hardware / Firmware Behavior | Required Fix |
| :--- | :--- | :--- | :--- |
| **Fan topology bitmask** | `kernel/predator_sense.c:1101` shifts `GetGamingSysInfo(0)` by `>> 16`, producing `cpu_fans=0` on `Predator PHN16-71`. | `AcerAgentService.exe::FUN_14003c9d0` extracts `(uint16_t)(out >> 24)` (`0x18` bits right!). | Shift `GetGamingSysInfo(0)` output by `>> 24` (`u16`): bit `1` (`0x02`) = CPU, bit `3` (`0x08`) = SYS1, bit `5` (`0x20`) = GPU1, bit `7` (`0x80`) = SYS2, bit `8` (`0x100`) = GPU2. |
| **`SYS2` & `GPU2` telemetry** | `v0.1.0` omits `SYS2` (`0x0801`) and `GPU2` (`0x0901`) / `GPU2 temp` (`0x0B01`). | `AcerAgentService.exe` (`FUN_14003cf70`..`14003d060`) queries `0x0801` (`SYS2`), `0x0901` (`GPU2` fan), `0x0B01` (`GPU2` temp). Note `SYS1` also maps to `0x0201`. | Expose `fan3`/`fan4` or `SYS2`/`GPU2` hwmon channels dynamically when `(mask & 0x80)` or `(mask & 0x100)` is set. |
| **`GPU_MODE` vs `LCD_OVERDRIVE`** | Unimplemented / conflated under `MiscSetting`. | `MiscSetting 0x02` is **GPU_MODE** (Optimus / MSHybrid / dGPU-only: `Get` returns `1..3`, UI uses `val - 1`; `Set` writes `((val + 1) << 8) | 0x02`). **LCD Overdrive** is `APGeAction::SetFunction` selector **`0x10`** (`(status << 48) | 0x10`), NOT `MiscSetting 0x02`. | Bind `APGeAction` (`61EF69EA-865C-4BC3-A502-A0DEBA0CB531`) in kernel or separate WMI calls; map `GPU_MODE` to `MiscSetting 0x02` and `LCD_OVERDRIVE` to `APGeAction 0x10`. |
| **`WIN_KEY` & `BACKLIGHT_30S`** | Only EC WMI path assumed. | On **EC 4-zone** (`KeyBoardArea != 0`): `WIN_KEY` uses `APGeAction 0x02`; `BACKLIGHT_30S` uses `APGeAction 0x80001`/`0x80002`. On **USB Per-Key** (`KeyBoardArea == 0`): `AcerHardwareService` (`acer::KYD100::KeyboardHID`) uses **8-byte USB HID Feature Reports** (`0x30`/`0xB0` and `0x03`/`0x83`). | Backend/daemon must dispatch based on `keyboard_led_type` (`0 = PERKEY` -> HID; `>0` -> `APGeAction`). |
| **Sysfs & `hidraw` permissions** | `udev/99-predator-sense.rules` uses `ACTION=="add"`, missing WMI attributes created at driver `bind`; `/dev/hidraw*` stays `0600 root:root`. | WMI sysfs attributes appear after `bind`; `power-profiles-daemon` fails to find driver if `predator_sense` loads late. | Fix udev rule (`ACTION=="add|change|bind"` + `TAG+="uaccess"` on `hidraw` VIDs `04F2`, `05AF`, `0D62`), move privileged WMI writes into a `systemd` / D-Bus daemon (`predatorsensed`) with PolicyKit, and blacklist/unload conflicting `facer`. |
| **Event & Turbo hotkey** | No `APGeEvent` (`676AA15E-...`) listener. | `APGeEvent` emits `EventDetail` byte array (`[type, b1, b2, ...]`) for Turbo key (`type=7, b1=4|5`), AC status (`type=8`), Battery Boost (`type=9`), Thermal (`type=6`), Type-C DP warning (`type=5`). | Subscribe to WMI notify GUID `676AA15E-6A47-4D9F-A2CC-1E6D18D14026` in `predator_sense.ko` and emit input/netlink/uevent notifications. |

---

## 2. Device Discovery, Series Detection & Model Capabilities

### 2.1 Series Detection (`Predator` / `Triton` / `Nitro`)

Windows determines hardware family via three complementary mechanisms:

1. **ACPI Software Component PNP IDs** (`PredatorServiceExtension.inf`, `acerqa_ext.inf`, `acercc_ext.inf`, `acerdi_ext.inf`, `AcerServiceExtension.inf`, `EZServiceExtension.inf`):
   ```text
   ACPI\VEN_1025&DEV_165F&SUBSYS_<gen><brand>1025
   ```
   - `<gen>` generation codes (`PredatorServiceExtension.inf` / `acerqa_ext.inf`):
     - `10`: Baseline / legacy generation
     - `11`: Next-Gen x86
     - `12`: ARM64
     - `13`: Next-Gen AMD
     - `14`: Gaming Handheld
   - `<brand>` codes:
     - `01`: **Predator** (includes Helios `PH*`/`PHN*` and Triton `PT*`/`PTN*`/`PTX*`)
     - `02`: **Nitro** (`AN*`/`ANV*`)
     - `03`: Aspire, `04`: Swift, `05`: TravelMate, `06`: Extensa (`16` also matched in `PredatorServiceExtension.inf` for OEM Predator).

2. **SMBIOS DMI `product_name` (`/sys/class/dmi/id/product_name`)**:
   - `AcerHardwareService.exe::FUN_1400095d0` inspects `Model_Name_1st` against substrings `"Nitro"`, `"Predator"`, `"TravelMate"`, `"Swift"`, `"Aspire"` (default `"Predator"`).
   - **Triton** models carry `"Predator PT*"`, `"Predator PTN*"`, or `"Predator PTX*"`.
   - **Predator Helios / Neo** carry `"Predator PH*"` or `"Predator PHN*"`.
   - **Nitro** models carry `"Nitro AN*"` or `"Nitro ANV*"`.

3. **SMBIOS Type 172 (`Acer Gaming Capability`)**:
   - Queried by `AcerECKeyboardController.dll`, `AcerECLightbarController.dll`, and `predator_sense.c` for hardware capabilities such as Lightbar Type (`0x01` = EC, `0x02` = USB, `0xFF` = unsupported), keyboard layout, and thermal/gaming feature bits.

---

### 2.2 Complete Model Inventory & Capability Matrix

#### A. All 42 `.ini` Profiles (`AgentService/driver/x64/*.ini`, excluding `RGBDevice.ini`)

Every `.ini` file defines NVIDIA dGPU PCI IDs under `[OC_GPU]` and per-profile core/VRAM clock offsets (`MHz`) under each `[PCI\VEN_10DE&DEV_*&SUBSYS_*]` section. Notice two naming generations for OC mode keys:
- **Legacy (`2022–2023` style):** `Quiet`, `Default`, `Extreme`, `Turbo` (+ `RAM_*`).
- **2024+ style:** `Quiet`, `Balanced`, `Performance`, `Turbo` (+ `RAM_*`).

| Model (`.ini` stem) | Series | GPU Entries | `[FanSupport]` / `[OC_CPU]` / `[PL_CPU]` | Power Mode Keys | Max GPU Core OC (`MHz`) | Max GPU VRAM OC (`MHz`) | Notes |
| :--- | :--- | :---: | :--- | :--- | :---: | :---: | :--- |
| `Nitro AN14-41` | Nitro | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 | — |
| `Nitro AN16-41` | Nitro | 4 | — | `Quiet,Default,Extreme,Turbo` | +50 (Extreme), +100 (Turbo) | 0 | — |
| `Nitro AN16-42` | Nitro | 4 | — | `Quiet,Balanced,Performance,Turbo` | +50 (Perf), +100 (Turbo) | 0 | — |
| `Nitro AN16-43` | Nitro | 3 | — | `Quiet,Balanced,Performance,Turbo` | +50 (Perf), +100 (Turbo) | 0 | — |
| `Nitro AN16-51` | Nitro | 4 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro AN16-71` | Nitro | 3 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro AN16-72` | Nitro | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 or +200 (Turbo, SKU-dep) | — |
| `Nitro AN16-73` | Nitro | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 | — |
| `Nitro AN17-41` | Nitro | 4 | — | `Quiet,Default,Extreme,Turbo` | +50 (Extreme), +100 (Turbo) | 0 | — |
| `Nitro AN17-42` | Nitro | 4 | — | `Quiet,Balanced,Performance,Turbo` | +50 (Perf), +100 (Turbo) | 0 | — |
| `Nitro AN17-51` | Nitro | 4 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro AN17-71` | Nitro | 3 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro AN17-72` | Nitro | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 or +200 (Turbo, SKU-dep) | — |
| `Nitro AN515-58` | Nitro | 10 (`7` sec) | `OC_CPU={Count:0}`, `PL_CPU={BIOSVersion:000}` | `Quiet,Default,Performance` | +100 (Perf) | +200 (Perf) | No Turbo mode |
| `Nitro AN517-55` | Nitro | 9 (`6` sec) | `OC_CPU={Count:0}`, `PL_CPU={BIOSVersion:000}` | `Quiet,Default,Performance` | +100 (Perf) | +200 (Perf) | No Turbo mode |
| `Nitro ANV14-61` | Nitro | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 | — |
| `Nitro ANV15-41` | Nitro | 4 | — | `Quiet,Balanced,Performance` | +100 (Perf) | 0 or +200 (Perf, SKU-dep) | No Turbo mode |
| `Nitro ANV15-42` | Nitro | 2 | — | `Quiet,Balanced,Performance` | +100 (Perf) | 0 | No Turbo mode |
| `Nitro ANV15-51` | Nitro | 3 | — | `Quiet,Default,Extreme` | +100 (Extreme) | 0 or +200 (Extreme, SKU-dep) | No Turbo mode |
| `Nitro ANV15-52` | Nitro | 3 | — | `Quiet,Default,Extreme` | +100 (Extreme) | 0 or +200 (Extreme, SKU-dep) | No Turbo mode |
| `Nitro ANV16-41` | Nitro | 4 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 or +200 (Turbo, SKU-dep) | — |
| `Nitro ANV16-42` | Nitro | 2 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro ANV16-61` | Nitro | 2 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro ANV16-71` | Nitro | 4 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 or +200 (Turbo, SKU-dep) | — |
| `Nitro ANV17-41` | Nitro | 2 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Nitro ANV17-61` | Nitro | 2 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Predator PH16-71` | Predator | 6 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Predator PH16-72` | Predator | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 or +200 (Turbo, SKU-dep) | 2024 Rear Lightbar (`cK`) |
| `Predator PH18-71` | Predator | 6 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | — |
| `Predator PH18-72` | Predator | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 or +200 (Turbo, SKU-dep) | 2024 Rear Lightbar (`cK`) |
| `Predator PH315-55` | Predator | 8 | `OC_CPU=1 (i9-10980HK)`, `PL_CPU=1 (i7-10875H)` | `Quiet,Default,Extreme,Turbo` | +100 (Ext/Turbo) | +200 (Ext/Turbo) | `SpecialHotkey={SpecialType:2}`, `HotkeyDefaultSettingGroup1..3` |
| `Predator PH315-55s` | Predator | 8 | `OC_CPU=1`, `PL_CPU=1` | `Quiet,Default,Extreme,Turbo` | +100 (Ext/Turbo) | +200 (Ext/Turbo) | Same as `PH315-55` |
| `Predator PH3D15-71` | Predator | 2 | `OC_CPU=1`, `PL_CPU=1` | `Quiet,Default,Extreme,Turbo` | +100 (Ext/Turbo) | +200 (Ext/Turbo) | SpatialLabs 3D (`Helios_GLA_RTX`) |
| `Predator PHN14-51` | Predator | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 | — |
| `Predator PHN16-71` | Predator | 5 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | +200 (Turbo) | Local target test hardware |
| `Predator PHN16-72` | Predator | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | +200 (Turbo) | `IsV2024` |
| `Predator PHN18-71` | Predator | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | +200 (Turbo) | `IsV2024` |
| `Predator PT14-51` | Triton | 3 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | 0 | — |
| `Predator PT16-51` | Triton | 4 | — | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | 0 | — |
| `Predator PTN16-51` | Triton | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 | — |
| `Predator PTX17-71` | Triton | 1 | **`FanSupport={CPU:1,GPU:2,System:0}`** | `Quiet,Default,Extreme,Turbo` | +100 (Turbo) | 0 | **3 fans:** 1 CPU + 2 GPU (`GPU2`) |
| `T7001` | Predator (ref) | 3 | — | `Quiet,Balanced,Performance,Turbo` | +100 (Turbo) | 0 | Engineering / bring-up target |

#### B. Additional UWP Models (`assets/SupportedModel.txt` & `widgets/main/*.js` enums `vi`, `a2`, `Di`, `wu`)

- **Predator / Triton (`SupportedModel.txt` + enum `vi`):**
  - Classic / 2023-2024: `Predator PH16-71`, `PH18-71`, `PH3D15-71`, `PHN16-71`, `PT14-51`, `PT16-51`, `PTX17-71`, `PH16-72`, `PH18-72`, `PHN14-51`, `PHN16-72`, `PHN18-71`, `PTN16-51`, `T7001`.
  - 2025–2026 Per-Key (`l7`/`f7`): `Predator PH16-73`, `Predator PH18-73`, `Predator PT14-52T` (`IsMulliner_LNV`), `Predator PH18-I71`, `Predator PH18-I72`.
  - 2025–2026 Zone (`vK`/`gK`): `Predator PTN16-71`, `Predator PHN16S-71`, `Predator PHN14-71`, `Predator PHN16-73`, `Predator PHN18-72`, `Predator PHN18-I71`, `Predator PHN16_I71` (`PHN16-I71`), `Predator PHN16-I31`, `Predator PHN16S-I51`, `Predator PHN16S-I71`.
  - Debug: `Predator DLY` (`TEST_DY2025`).
- **Nitro 2025+ (`a2`, routed into `Is2025Prezone` via `pK()`):**
  `Nitro AN16-61`, `Nitro AN16-74`, `Nitro AN18-61`, `Nitro AN18-71`, `Nitro ANV14-62`, `Nitro ANV14-71`, `Nitro ANV16-61`, `Nitro ANV16-72`, `Nitro ANV17-61`, `Nitro ANV17-71`, `Nitro ANV16S-61`, `Nitro ANV16S-71`, `Nitro AN16S-61`.
- **Keyboard Device / MagKey Predicates (`Di`, `V_e`):**
  MagKey models (`Helios_Etron_RTX`, `Helios_IONIQ_RTX`, `Helios_Emira_ARX`, `Helios_Vantage_ARX`, `Helios_Valour`); Triton models (`Triton`, `Trition_Mulliner_LNV`); `DynamicLighting` (`IsDynamicLightingModel` = Microsoft Dynamic Lighting / `HID` 2025+); `Lightbar` (`cK`: `PH16-72`, `PH18-72`).

---

### 2.3 JSON-Friendly Model Capability Schema

Note: Runtime OEM capability files (`Predator/<Model>.json`) are installed per-SKU on Windows into `C:\Windows\System32\OEM\Predator\...` (`main.js::getModelSettings`), while hardware discovery on Linux should combine DMI + WMI (`GetGamingSysInfo(0)`, `GetGamingMiscSetting(0x0A)`, `GetGamingMiscSetting(0x09)`, `SMBIOS Type 172`) + USB `hidraw` VID/PID probing + `.ini` OC tables.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "PredatorSenseDeviceCapabilities",
  "type": "object",
  "required": ["product_name", "series", "generation", "fans", "thermal", "lighting", "oc", "misc"],
  "properties": {
    "product_name": { "type": "string", "example": "Predator PHN16-71" },
    "series": { "type": "string", "enum": ["predator", "triton", "nitro"] },
    "generation": { "type": "string", "enum": ["legacy_2022", "v2023", "v2024", "v2025", "v2026"] },
    "ac_dc_mode_set": { "type": "boolean" },
    "fans": {
      "type": "object",
      "properties": {
        "sysinfo_mask": { "type": "integer", "description": "(GetGamingSysInfo(0) >> 24) & 0xFFFF" },
        "cpu": { "type": "integer", "minimum": 0, "maximum": 1 },
        "sys1": { "type": "integer", "minimum": 0, "maximum": 1 },
        "sys2": { "type": "integer", "minimum": 0, "maximum": 1 },
        "gpu1": { "type": "integer", "minimum": 0, "maximum": 1 },
        "gpu2": { "type": "integer", "minimum": 0, "maximum": 1 }
      }
    },
    "thermal": {
      "type": "object",
      "properties": {
        "protocol": { "type": "string", "enum": ["acer_gaming_function", "qa_apge_action", "acer_hid_2025"] },
        "supported_profile_mask": { "type": "integer", "description": "GetGamingMiscSetting(0x0A) >> 8" },
        "profiles": {
          "type": "array",
          "items": { "type": "string", "enum": ["quiet", "balanced", "default", "extreme", "performance", "turbo", "eco"] }
        }
      }
    },
    "lighting": {
      "type": "object",
      "properties": {
        "keyboard_led_type": { "type": "integer", "enum": [0, 1, 3, 4], "description": "0=PERKEY, 1=ONE_AREA, 3=THREE_AREA, 4=FOUR_AREA" },
        "color_control": { "type": "integer", "enum": [0, 1, 2], "description": "0=NONE, 1=SINGLE_COLOR, 2=RGB" },
        "lightbar_type": { "type": "integer", "enum": [1, 2, 255], "description": "1=EC_CONTROL, 2=USB_CONTROL, 255=NON_SUPPORT" },
        "devices": {
          "type": "array",
          "items": {
            "type": "object",
            "properties": {
              "role": { "type": "string", "enum": ["keyboard", "lightbar", "lightbar_rear", "logo", "cover_logo", "magkey", "infinite_ring"] },
              "transport": { "type": "string", "enum": ["ec_wmi", "ec_hid_a4", "usb_04f2", "usb_05af", "usb_0d62"] },
              "usb_vid": { "type": "string" },
              "usb_pid": { "type": "string" },
              "usage_page": { "type": "string" }
            }
          }
        }
      }
    },
    "oc": {
      "type": "object",
      "properties": {
        "gpu_supported": { "type": "boolean" },
        "cpu_supported": { "type": "boolean" },
        "gpu_offsets_mhz": {
          "type": "object",
          "additionalProperties": {
            "type": "object",
            "properties": { "core": { "type": "integer" }, "vram": { "type": "integer" } }
          }
        }
      }
    },
    "misc": {
      "type": "object",
      "properties": {
        "gpu_mux": { "type": "boolean" },
        "lcd_overdrive": { "type": "boolean" },
        "win_key_lock": { "type": "boolean" },
        "kbd_30s_timeout": { "type": "boolean" },
        "boot_sound_logo": { "type": "boolean" },
        "battery_limit_80": { "type": "boolean" },
        "usb_off_charging": { "type": "boolean" },
        "audio_invert": { "type": "boolean" }
      }
    }
  }
}
```

---

## 3. WMI & ACPI Protocols

### 3.1 `AcerGamingFunction` (`7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56`, `ROOT\WMI`)

#### Verified WMI Method IDs (Observed in `kernel/predator_sense.c` + Binary Calls)

| Method ID | WMI Method Name | Input Arg (`gmInput` / `u64` / array) | Output Arg (`gmOutput` / `u32` / `u64`) | Notes |
| :---: | :--- | :--- | :--- | :--- |
| `2` | `SetGamingLED` | `u8[4]` / `u64` | `u32` status | Turbo LED & EC LED control |
| `4` | `GetGamingLED` | `u32` (LED ID, e.g. `1` = TurboKey) | `u8` status + `u8[10]` | Byte `1 & 3` = TurboKey LED state (`OperatingAction`) |
| `5` | `GetGamingSysInfo` | `u32` command | `u64` packed output | Sensors, fan topology mask, battery boost |
| `6` | `SetGamingRgbKb` | `u64` (`zone_mask << 40 \| B \| G<<8 \| R<<16 \| ...`) | `u32` status | 4-zone EC RGB static / Lightbar color |
| `14` | `SetGamingFanBehavior` | `u64` (`mask \| (packed_modes << 16)`) | `u32` status | Mode per fan: `1`=Auto, `2`=Max/Turbo, `3`=Custom |
| `15` | `GetGamingFanBehavior` | `u32` fan mask | `u64` packed output | See bit layout below |
| `16` | `SetGamingFanSpeed` | `u64` (`fan_id \| (percent << 8)`) | `u32` status | `percent` = `0..100` |
| `17` | `GetGamingFanSpeed` | `u32` `fan_id` | `u64` (`(out >> 8) & 0xFF`) | Current custom speed `%` |
| `20` | `SetGamingKBBacklight` | `u8[16]` SafeArray | `u32` status | Dynamic EC keyboard/lightbar effect |
| `21` | `GetGamingKBBacklight` | `u32` | `u8[16]` | Current EC backlight state |
| `22` | `SetGamingMiscSetting` | `u64` (`(val << 8) \| setting_id`) | `u32` status | Operating mode, GPU mode, boot sound |
| `23` | `GetGamingMiscSetting` | `u32` `setting_id` | `u64` | Profile cap, operating mode, GPU mode, etc. |

Additional `AcerGamingFunction` methods verified in `AcerHardwareService.exe` and `AcerECLightbarController.dll` (invoked by name via COM WMI; numeric MOF `MethodId`s are not hardcoded in `v0.1.0` and should be extracted via `bmfdec` on target firmware if needed):
- `GetGamingProfile` / `SetGamingProfile`
- `GetGamingFanTable` / `SetGamingFanTable`
- `SetGamingLEDBehavior` (`12`-byte or `16`-byte SafeArray, or legacy `uint64` `0xFFF5000000000010` for Lightbar off)
- `SetGamingLEDColor` (`uint64`)

#### `GetGamingSysInfo` (`Method 5`) Commands & Decoding (`AcerAgentService.exe::FUN_14003c820..3d060`)

Return code check: `(out & 0xFF) == 0` indicates success; value is in `(out >> 8)`.

| `cmd` (`u32`) | Meaning | Extraction Formula | Notes |
| :---: | :--- | :--- | :--- |
| `0x0000` | **Fan Support Topology Mask** | `mask = (out >> 24) & 0xFFFF` | **CRITICAL:** `>> 24`, NOT `>> 16`!<br>`bit 1 (0x0002)` = CPU<br>`bit 3 (0x0008)` = SYS1<br>`bit 5 (0x0020)` = GPU1<br>`bit 7 (0x0080)` = SYS2<br>`bit 8 (0x0100)` = GPU2 |
| `0x0002` | Battery Boost Status | `((out >> 40) & 0xFF) == 1` | Fallback when `EcHID` is unsupported |
| `0x0101` | CPU Temperature (`°C`) | `(out >> 8) & 0xFFFF` | — |
| `0x0201` | CPU Fan RPM (also `SYS1_FANSPEED` in `AgentService`) | `(out >> 8) & 0xFFFF` | On `PHN16-71`, CPU fan reports here |
| `0x0301` | System (`SYS1`) Temperature (`°C`) | `(out >> 8) & 0xFFFF` | — |
| `0x0601` | GPU1 Fan RPM | `(out >> 8) & 0xFFFF` | — |
| `0x0801` | `SYS2` Fan RPM | `(out >> 8) & 0xFFFF` | Multi-fan systems (`mask & 0x80`) |
| `0x0901` | `GPU2` Fan RPM | `(out >> 8) & 0xFFFF` | Multi-fan systems (`mask & 0x100`, e.g. `PTX17-71`) |
| `0x0A01` | GPU1 Temperature (`°C`) | `(out >> 8) & 0xFFFF` | Returns `0` when dGPU is RTD3-suspended |
| `0x0B01` | `GPU2` Temperature (`°C`) | `(out >> 8) & 0xFFFF` | Dual-dGPU / secondary GPU thermal sensor |

#### Multi-Fan Behavior & Speed Selectors (`Methods 14–17`)

- **Fan Bitmask (`SetGamingFanBehavior` low 16 bits, `GetGamingFanBehavior` input):**
  - `bit 0 (0x01)`: `CPU`
  - `bit 1 (0x02)`: `SYS1`
  - `bit 2 (0x04)`: `SYS2`
  - `bit 3 (0x08)`: `GPU1`
  - `bit 4 (0x10)`: `GPU2`
- **2-bit Mode Values:** `1` = Auto, `2` = Max / Turbo, `3` = Custom / Manual.
  - **`SetGamingFanBehavior` input (`u64`):** `mask | (cpu_mode << 16) | (sys1_mode << 18) | (sys2_mode << 20) | (gpu1_mode << 22) | (gpu2_mode << 24)`.
  - **`GetGamingFanBehavior` output (`u64`):**
    - `CPU  = (out >> 8)  & 0x3`
    - `SYS1 = (out >> 10) & 0x3`
    - `SYS2 = (out >> 12) & 0x3`
    - `GPU1 = (out >> 14) & 0x3`
    - `GPU2 = (out >> 16) & 0x3`
- **Fan IDs (`SetGamingFanSpeed` / `GetGamingFanSpeed`):** `1` = CPU, `2` = SYS1, `3` = SYS2, `4` = GPU1, `5` = GPU2. Speed range `0..100` (`%`).

#### `GetGamingMiscSetting` (`23`) & `SetGamingMiscSetting` (`22`) Indices

| Index (`id`) | Feature | `Get` Output Decoding | `Set` Input (`u64`) Encoding | Source Binary Verified |
| :---: | :--- | :--- | :--- | :--- |
| `0x02` | **GPU_MODE** (Optimus / MSHybrid / Discrete) | `(out >> 8) & 0xFF` (`1..3`; UI `val - 1`) | `((val + 1) << 8) \| 0x02` (or `((gpuMode & 0xFF) << 8) \| 0x02` in `AcerQAAgent::SetGPUMode`) | `AcerAgentService::2b8c0`/`3dd70`, `AcerQAAgent::140320070` |
| `0x04` | USB Power-Off Charging (`AcerQAAgent` `CallBIOS*`) | Byte `1` = state, Byte `2` = battery limit (`10/20/30%`) | `((limit << 8) \| state) << 8 \| 0x04` | `AcerQAAgent::140325260`, `1403254d0` |
| `0x05` | AudioInvert Support (`IsSupportAudioInvert`) | `((out >> 24) & 4) == 0 && (out & 0x7E000000) != 0` | Read-only capability | `AcerAgentService`, `AcerQAAgent::140321090` |
| `0x06` | **Boot Sound / Custom Boot Logo** | `(out >> 8) & 0xFF` | `((val & 3) << 8) \| 0x06` (`BOOT_SOUND` / `CUSTOM_BOOT_LOGO`) | `AcerAgentService::2b8c0` |
| `0x07` | Switch Fan Table Capability / Status (`QA`) | `0x0007`: Cap bits (`out & 0x10000`, `0x80000`); `0x0107`: FanCtrl Cap; `0x0207`: Fan Status; `0x0307`: FanCtrl Status | `0x107`/`0x207` (`SetFanControl`); `(status << 16) \| 7` (`SetFanStatus`) | `AcerQAAgent::140325750`..`140326400` |
| `0x09` | **dGPU Mode Capability** (`dgpu_mode_capability`) | `(out >> 8)` | Read-only capability | `AcerAgentService` |
| `0x0A` | **Operating Mode Capability Bitmask** | `(out >> 8)`: `bit0` Quiet(`0`), `bit1` Default(`1`), `bit4` Extreme(`4`), `bit5` Turbo(`5`), `bit6` Eco(`6`) | Read-only capability | `AcerAgentService`, `predator_sense.c` |
| `0x0B` | **Operating Mode (Current)** | `(out >> 8) & 0xFF` | `((mode & 0xFF) << 8) \| 0x0B` | `AcerAgentService`, `predator_sense.c` |

---

### 3.2 `APGeAction` (`61EF69EA-865C-4BC3-A502-A0DEBA0CB531`, `ROOT\WMI`)

COM WMI methods: `GetFunction(uint32 uiInput) -> uint64` and `SetFunction(uint64 uiInput) -> uint32` (`AcerHardwareService.exe::140023e00`, `140024020`; `AcerQAAgent.exe::140327af0`, `140327310`).

| Selector (`uiInput & 0xFFFFFFFF`) | Feature | `GetFunction` Input / Output | `SetFunction` Input (`u64`) | Target Devices |
| :---: | :--- | :--- | :--- | :--- |
| `0x02` | **WIN_KEY** (Windows / Menu Key Lock) | `0x02` -> `(out >> 8) & 0xFF` | `status ? 0x01000002 : 0x02` | EC 4-zone (`KeyBoardArea != 0`) |
| `0x0A` (`10`) | **AC Adapter Status** | `0x0A` -> `(out >> 8) & 1` (or `(out >> 9) & 1` if `Two_AC_Support == 1`) | Read-only | All models (`OperatingAction::GetACStatusValue`) |
| `0x10` (`16`) | **LCD_OVERDRIVE** | `0x10` -> `(out >> 8) & 1` | **`(status == 1 ? (1ULL << 48) : 0) \| 0x10`** (`0x0001000000000010` / `0x10`) | Predator / Triton / Nitro panels (`FUN_14003dd40`) |
| `0x102` | `GetD2DStatus` (Disk-to-Disk Recovery) | `0x102` -> `(out >> 8) & 1` | Read-only | All (`AcerQAAgent::1403221b0`) |
| `0x1102` / `0x1103` | `GetSIMMode` / `SetSIMMode` | `0x1102` -> `(out >> 8) & 0xFF` | `((mode << 24) \| 0x1103)` | WWAN models (`140321cd0`, `140321f40`) |
| `0x1202` | `HasSIMCard` | `0x1202` -> `(out >> 8) & 1` | Read-only | WWAN models (`140321a50`) |
| `0x20001` | `GetDeviceState` / `SetDeviceState` | `(dev << 8) \| 0x20001` | Variable (`140321560`) | Misc ACPI devices |
| `0x80001` / `0x80002` | **BACKLIGHT_30S** & EC Kbd Backlight | `0x80001 \| (hotkey << 8)` | `0x80002 \| (hotkey << 8) \| (brightness << 24) \| (timeout << 40)` (`timeout=0x1e` for 30s) | EC 4-zone (`KeyBoardArea != 0`) |
| `0x100ffffffff01` | `SetLaunchManager` | — | `((u64)enable << 40) \| 0x100ffffffff01` | Hotkey manager (`1403212f0`) |

---

### 3.3 `APGeEvent` (`676AA15E-6A47-4D9F-A2CC-1E6D18D14026`, `ROOT\WMI`)

Event query: `SELECT EventDetail FROM APGeEvent`. `EventDetail` is a `uint8[]` (`SAFEARRAY`) whose `byte[0]` selects the event handler (`AcerQAAgent.exe::FUN_14032ae10`, `AcerHardwareService.exe::FUN_140017600`):

| `EventDetail[0]` | `EventDetail[1]` / `[2..3]` | Meaning | Verified Consumer |
| :---: | :--- | :--- | :--- |
| `0x01` | `b1` (key ID), `u16(b2,b3)` | Generic Hotkey (`ProcessHotKeyEvent`) | `AcerQAAgent` (`14032a9a0`) |
| `0x05` | `b1 == 0x10 && b2 == 0x07` | Type-C DisplayPort without Function warning | `AcerHardwareService` (`140017600`) |
| `0x06` | `b1`, `b2` | Thermal Event (`ProcessThermalEvent`) | `AcerQAAgent` (`14032a140`) |
| `0x07` | `b1 == 0x04` or `0x05`, `b2` | **Turbo / Mode Gaming Hotkey** (`Turbo_Key Triggered`) | `AcerHardwareService` & `AcerQAAgent` (`14032a570`) |
| `0x08` | `b1` (`0`/`1`) | AC Adapter Status Changed (`WmiEvent::AC_Status`) | `AcerHardwareService` (`140017600`) |
| `0x09` | `b1` (`0`/`1`) | Battery Boost Changed (`WmiEvent::Battery_Boost`) | `AcerHardwareService` (`140017600`) |
| `0x0A` (`10`) | `b1` | SIM Card Insertion Event (`ProcessSIMInsertionEvent`) | `AcerQAAgent` (`140329e00`) |
| `0x0B` (`11`) | `b1` | Battery Calibration Event (`ProcessBatteryCalibrationEvent`) | `AcerQAAgent` (`140329ad0`) |
| `0x10` (`16`) | `b1 != 0`, `b2` | Battery Charging / Adaptive Charging Event | `AcerQAAgent` (`1403296b0`) |

---

### 3.4 `BatteryControl` WMI Class (`AcerQAAgent.exe` & `AcerCCAgent.exe`)

Used for **80% Battery Charge Limit** (`BatteryHealthy` / `OptimizedBatteryCharging`) and Battery Calibration:
- **`SetBatteryHealthControl`** (`FUN_140323af0`): inputs `uBatteryNo`, `uFunctionMask`, `uFunctionStatus`, `uReservedIn[20]` -> returns `uReturn`.
- **`GetBatteryHealthControlStatus`** (`AcerCCAgent.exe`): queries current `BatteryHealthy` / calibration status per `uBatteryNo`.
- **`SetBatteryFunctionData` / `GetBatteryFunctionData`** (`FUN_140322460`, `FUN_140322d20`): `uFunctionMask = 1`, `uBACSwitch` (`Battery Adaptive Charging`).
- Note on Linux: expose standard `charge_control_end_threshold` (`80` vs `100`) under `/sys/class/power_supply/BAT*/` when the kernel/firmware supports `BatteryControl` or `AcerHID2025` (`SetBatteryBoundary` / `GetBatteryBoundary`).

---

### 3.5 Thermal Profile IDs: Predator vs Nitro vs Triton (`dist/main/main.js`)

| Concept | Predator (`OPERATING_MODE`, `Misc 0x0A`/`0x0B`) | Nitro (`SYSTEM_USAGE_MODE`, QA/WMI) | Covert / Shared Nitro (`COVERT_SYSTEM_USAGE_MODE`) | Linux `platform_profile` |
| :--- | :--- | :--- | :--- | :--- |
| Quiet / Silent | `0` (`QUIET`) | `0` (`Silent`) or `5` (`Quiet`) | `5` (`QUIET`) | `quiet` / `low-power` |
| Balanced / Normal / Default | `1` (`DEFAULT`) | `1` (`Normal`) | `1` (`DEFAULT`) | `balanced` |
| Extreme / Performance | `4` (`EXTREME`) | `2` (`Performance`) | `2` (`EXTREME`) | `balanced-performance` |
| Turbo | `5` (`TURBO`) | `3` (`Turbo`) | `3` (`TURBO`) | `performance` |
| Eco | `6` (`ECO`) | `4` (`ECO`) | `6` (`ECO`) | `low-power` (if exposed) |

**Triton** (`PT*`/`PTN*`/`PTX*`) uses `Predator` `OPERATING_MODE` (`0, 1, 4, 5, 6`), checked via `GetGamingMiscSetting(0x0A)` capability bitmask. Note that `Nitro AN515-58`, `AN517-55`, `ANV15-41`, `ANV15-42`, `ANV15-51`, `ANV15-52` do **not** expose `Turbo` (only 3 modes).

---

## 4. EC Lightbar, `KeyboardHID`, `EcHID`, `AcerHID2025` & USB HID RGB

### 4.1 EC Keyboard (`EC\ACPI1`) & EC Lightbar (`EC\ACPI2`) via `AcerGamingFunction`

Verified in `AcerECLightbarController.dll` (`FUN_180006fa0`, `FUN_180007220`, `FUN_180007520`, `FUN_18001fe10`, `FUN_18001ffc0`) and `AcerECKeyboardController.dll`:

1. **Static Zone Color — `SetGamingRgbKb` (Method `6`, `FUN_180007220`):**
   Loops `zone = 1 .. num_zones`, calling `SetGamingRgbKb` with a `uint64` (`VT_UI8 = 0x15`) `gmInput`:
   ```text
   Byte 0: 0x00
   Byte 1: Blue  (c & 0xFF)          [or (c >> 0) & 0xFF]
   Byte 2: Green (c >> 8)  & 0xFF
   Byte 3: Red   (c >> 16) & 0xFF
   Byte 4: brightness / device param (param_2)
   Byte 5: 1 << (zone - 1)           (zone=1 -> 0x01, zone=2 -> 0x02, ..., from 1ULL << (zone + 0x27))
   Byte 6..7: 0x00, 0x00
   ```
   *(Contrast with `EC\ACPI1` 4-zone keyboard in `predator_sense.c`: `byte[5] = zone_mask & 0x0F`, `bytes[1..3] = R,G,B` or `B,G,R`, brightness in `byte[4]` — note `SetGamingKBBacklight` below sets dynamic mode + brightness + color simultaneously).*

2. **Dynamic Effect — `SetGamingKBBacklight` (Method `20`, `FUN_18001ffc0`, 16-byte `VT_ARRAY | VT_UI1` `gmInput`):**
   - **EC Keyboard (`EC\ACPI1`):** 16-byte array containing `[mode, speed, brightness, 0, direction, R, G, B, 0x03, 0x02, ...]` (for `EC\ACPI2` `FUN_180007520`: `[0, 0, mode, 0, 0, 0, 3, 2, 0, 0, ...]`).
   - **Zone Enable / Routing — `SetGamingLEDBehavior` (`FUN_180007520` & `FUN_180006fa0`):**
     - Legacy Lightbar Off: `uint64` `0xFFF5000000000010` (`FUN_180006fa0`).
     - 12-byte or 16-byte `VT_ARRAY | VT_UI1`: Byte `0 = 0x10`; remaining device/zone slots default to `0xFF`, with enabled zones packed 2 bits per zone (`1 << (2 * i)`) for device slot `1`, `2`, `4`, or `8` (Front/Left/Rear/Right/Logo lightbars).
   - **`SetGamingLEDColor` (`FUN_18001fe10`):** `uint64` (`VT_UI8`) `gmInput` for EC LED color updates.

3. **2024+ HID-over-EC Lighting (`LightingHID` in `AcerECLightbarController.dll` / `AcerECKeyboardController.dll`):**
   - Supports `GetLightingDeviceList`, `GetLightingDeviceBaseInfo`, `GetLightingDeviceAttributeReport`, `SetLightingDeviceUpdateReport` over HID `Feature` reports on Acer's internal EC HID collection.

---

### 4.2 Per-Key USB Misc Controls — `acer::KYD100::KeyboardHID` (`AcerHardwareService.exe`)

Active when `KeyBoardArea == 0` (Per-Key USB keyboard). Uses **8-byte HID Feature Reports** (`HidD_SetFeature` / `HidD_GetFeature`) with checksum byte **`buf[7] = (~sum(buf[0..6])) & 0xFF`**:

| Operation | Feature Set Report (`buf[0..7]`) | Follow-up / Response | Function Verified |
| :--- | :--- | :--- | :--- |
| `SetKeyboardBacklightingOff30s(en)` | `[0x30, 0x01, en?1:0, 0x00, 0x00, 0x00, 0x00, (0xCE - en) & 0xFF]` | — | `FUN_140020840` |
| `GetKeyboardBacklightingOff30s()` | `[0xB0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x4F]` | `Sleep(20ms)` -> `GetFeature` -> `buf[2]` | `FUN_140020a10` |
| `SetWinMenuKeyControl(lock)` | `[0x03, lock?0x00:0x03, 0x00, 0x00, 0x00, 0x00, 0x00, (~(3 + val)) & 0xFF]` | Note: `lock=1` sends `0x00`, `unlock=0` sends `0x03` | `FUN_140020c90` |
| `GetWinMenuKeyControl()` | `[0x83, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x7C]` | `Sleep(20ms)` -> `GetFeature` -> `buf[1]` (`0` = locked) | `FUN_140020e60` |

---

### 4.3 `acer::KYD100::EcHID` & `i3d::AcerHID2025` (2024–2025+ EC HID Telemetry & Power)

- **`EcHID` (`AcerHardwareService.exe::14001c940`, `14001d980`, `14001e7d0`):**
  - 64-byte HID Feature Report with `ReportID = 0xA0`:
    `[0x00, 0xA0, len=0x08, 0x00, cmd, subcmd, 0x00...]`
  - Valid response starts with `0xE000` (`GetDataVersion` / `GetSystemHealthInformationV1` / `GetACStatus` (`cmd=3`) / `GetBatteryBoostStatus` (`cmd=2`)).
- **`AcerHID2025` / `AcerHID2025v2` (`AcerQAAgent.exe::1402f9f60`, `1402fe130`, `140301d90`, `1403045d0`):**
  - Firmware success status `0xE000` (`-0x2000` signed `int16`).
  - Exposes `SetTargetSystemUsageMode`, `GetSystemUsageModeCapability`, `SetBatteryBoundary`, `GetBatteryBoundary`, `GetBatteryBoostStatus`.

---

### 4.4 USB HID RGB Devices (`RGBDevice.ini` + Vendor Controllers)

`RGBDevice.ini` lists **53 USB HID RGB devices** across 3 USB Vendor IDs (`0x04F2`, `0x05AF`, `0x0D62`), plus `EC\ACPI1` (`AcerECKeyboardController`) and `EC\ACPI2` (`AcerECLightbarController`):

| USB VID | PIDs (`RGBDevice.ini`) | Count | `UsagePage` | Windows DLL | Device Roles |
| :---: | :--- | :---: | :---: | :--- | :--- |
| **`04F2`** (Chicony) | `0117`, `0119`, `011A` | 3 | `0xFF02` | `AcerUSBController.dll` | Global, Keyboard, LightBar |
| **`05AF`** (Sunrex) | `666A..666E`, `667A..667E`, `668A..668E`, `766A..766E`, `767A..767E`, `866A..866E`, `867A..867E`, `868A..868E` | 40 | `0xFF02` | `SunrexUSBKeyboard.dll` | Per-Key / Zone RGB Keyboard |
| **`0D62`** (Darfon) | `BA51`, `A00A`, `A01A`, `A20A`, `A21A`, `A54A`, `A55A`, `A56A` | 8 | `0xFF01` | `DarfonUSBController.dll` | CoverLogo, LightBar, InfiniteRing |

#### Packet Formats (All 9-byte `hid_send_feature_report` buffers start with Report ID `0x00` + 8-byte payload, `payload[7] = (~sum(payload[0..6])) & 0xFF`)

1. **`AcerUSBController.dll` (`VID 0x04F2`, `UsagePage=FF02`, `FUN_180005fe0`/`65f0`/`6c30`):**
   - **Off (`mode == 0`) on Global (`65f0`):**
     `[0x00, 0x08, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0xF6]`
   - **Off (`mode == 0`) on Keyboard (`5fe0`) / LightBar (`6c30`):**
     1. `[0x00, 0xB1, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x4E]`
     2. `[0x00, 0x08, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0xF5]`
     3. `[0x00, 0x14, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xEB]`
     4. `[0x00, 0x08, <k|lb>, 0x01, 0x01, 0x00, 0x01, 0x00, ~sum]` (`k`: `0x02`, csum `0xF2`; `lb`: `0x03`, csum `0xF1`)
   - **Effect / Color (`mode != 0`):**
     1. (unless `mode == 0x22`) Init `[0x00, 0xB1, 0,0,0,0,0,0, 0x4E]`, then read-sync `[0x00, 0x08, 0x02, 0,0,0,0,0, 0xF5]` (after color on `65f0`).
     2. Color packet `0x14`: `[0x00, 0x14, 0x00, (mode==0x22?1:0), R, G, B, 0x00, ~(0x14 + flag + R + G + B)]`
     3. Effect packet `0x08`:
        - Keyboard (`5fe0`): `[0x00, 0x08, 0x02, mode, (10 - speed), brightness, 0x01, dir+1, ~sum]` (if `mode == 0x22`: `[0x00, 0x08, 0x03, 0x22, 0x05, 0x32, 0x02, 0x01, ~sum]`)
        - Global (`65f0`) / LightBar (`6c30`): `[0x00, 0x08, subtype, mode, (6 - speed), brightness, flag, dir+1, ~sum]` (`subtype=2` or `4` for Global, `3` for LightBar).

2. **`SunrexUSBKeyboard.dll` (`VID 0x05AF`, `UsagePage=FF02`, `FUN_1800017c0` & `FUN_180001510`):**
   - **Effect Mode (`FUN_1800017c0`):**
     1. `[0x00, 0xB1, 0,0,0,0,0,0, 0x4E]`
     2. `[0x00, 0x08, 0x02, 0,0,0,0,0, 0xF5]` (interleaved with `0x0F` reset/read helper)
     3. `[0x00, 0x08, 0x02, mapped_mode, (10 - speed), brightness, custom_flag, dir+1, ~sum]` (where `custom_flag = 0xE0` when `DAT_1800184c4 == 1`, else `0/1`; `mapped_mode` maps `0x49->0x4C`, `0x40..0x4F` per-key interactive modes)
     4. `[0x00, 0x14, 0x00, is_perkey_4x, R, G, B, 0x00, ~(0x14 + is_perkey_4x + R + G + B)]`
   - **Per-Key RGB Frame (`FUN_180001510`):**
     1. Feature header (9 bytes): `[0x00, (mode=='O' ? 0x13 : 0x12), 0x00, 0x00, 0x08, 0x00, 0x00, 0x00, (mode=='O' ? 0xE4 : 0xE5)]` (`HID SetFeature` frame start).
     2. Followed by `hid_write()` Output Reports (`ReportID = 0x00` + up to 64 RGB bytes = `65` bytes max per write): **1 write** if `layout == 'O'`, or **8 sequential chunks** (`512` bytes total per-key LED matrix).

3. **`DarfonUSBController.dll` (`VID 0x0D62`, `UsagePage=FF01`, `FUN_180003060`):**
   - **Off (`mode == 0`):**
     1. `[0x00, 0x14, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0xEA]`
     2. Sleep ~15 ms
     3. `[0x00, 0x08, 0x00, 0x01, 0x01, 0x00, 0x01, 0x00, 0xF4]`
   - **Effect Mode (`mode != 0` and `mode != 0xFF`):**
     1. `[0x00, 0x14, 0x00, mode, R, G, B, 0x00, ~(0x14 + mode + R + G + B)]`
     2. Sleep ~15 ms
     3. `[0x00, 0x08, 0x00, mapped_mode, (11 - 2*speed), brightness, 0x01, dir+1, ~sum]`
        - Notable remaps: `mode=0x04 -> 0x03`, `mode=0x05 -> 0x08`; supports `0x57..0x64` (`InfiniteRing` / `CoverLogo` effects) and `0xEE`.
   - **Per-LED (`mode == 0xFF`):** Builds 2 × 4-byte `[R, G, B, 0]` tuples and streams via `FUN_180002e80` (`hid_write`).

4. **Lighting Device / Effect Enum Constants (`dist/main/main.js`):**
   - `LIGHTING_DEVICE`: `0=GLOBAL`, `1=KEYBOARD`, `2=LIGHTBAR`, `3=LIGHTBAR_REAR`, `4=LOGO`, `5=KEYBOAR_LOGO`, `6=COVER_LOGO`, `7=MAG_KEY`, `8=INFINITERING`, `9=MILKYWAY`, `10=HIDALOGO`, `11=HIDCLOGO`.
   - `SupportedEffect`: `0=STATIC`, `1=BREATHING`, `2=WAVE`, `3=SNAKE`, `4=RIPPLE`, `5=NEON`, `6=RAIN_DROP`, `7=LIGHTNING`, `8=SPOT`, `9=STAR`, `10=FIREBALL`, `11=SNOW`, `12=HEARTBEAT`, `13=SHIFTING`, `14=ZOOM`, `15=METEOR`, `16=TWINKLING`, `17=MUSIC`, `18=SCREEN`, `19=RAINBOW`, `20=SLASH`, `21=BLASTING`, `22=STACK`, `23=MOTION_POINT`, `24=DAZZLING`, `25=MATRIX`, `26=SNAKE_RAINBOW`, `27=ZOOM_IN`, `28=DYNAMIC_LIGHTING`, `29=SWIPING`, `30=RACING`, `31=SPROUTING`, `32=DISCO`, `33=PINGPONG`, `34=LIGHT_SHOW`, `35=PULSAR_DEMO`, `36=ROWWAVE`, `37=COMBO`; MagKey `64=MAG_OFF`..`76=MAG_ROWWAVE`.

---

## 5. Windows Drivers & Background Services -> Linux Mapping

| Windows Component / Binary | INF / Role in PredatorSense 5.2.109 | Linux Equivalent |
| :--- | :--- | :--- |
| **`PredatorService.inf` + `PredatorServiceExtension.inf`** | Software Component (`SWC\VEN_1025&DEV_165F&...`) + ACPI Ext (`ACPI\VEN_1025&DEV_165F&SUBSYS_*1025`). Installs Agent/Hardware/Lighting services. | `predator_sense.ko` (`kernel/predator_sense.c`) + DKMS + `udev` (`99-predator-sense.rules`) + `blacklist facer` |
| **`AcerCentralService.exe`** | Watchdog (`Acer Agent Service Central`) that spawns & monitors `AcerAgentService.exe` and `AcerHardwareService.exe`. | `systemd` service supervision (`predatorsensed.service` with `Restart=always`) |
| **`AcerHardwareService.exe`** | WMI COM client (`AcerGamingFunction`, `APGeAction`, `APGeEvent`), `EcHID`, `KeyboardHID`, NVAPI GPU OC (`nvidiaOC_set_oclevel`), named-pipe server for `AcerAgentService`. | **Kernel (`predator_sense.ko`):** WMI `7A4DDFE7` + `61EF69EA` + `676AA15E` (`platform_profile`, `hwmon`, `leds`, `input`/events). **Userspace (`predatorsensed`):** `hidraw` (`KeyboardHID`/`EcHID`), NVML/sysfs GPU OC & RTD3-safe temp reads. |
| **`AcerAgentService.exe`** | Main MQTT/pipe broker; aggregates `Get_Initialization_data`, `Get_updated_data` (CPU/GPU/SYS/Fan telemetry), model `.ini` OC tables, forwards commands via named pipes. | **`predatorsensed` (Python D-Bus / Unix socket daemon)** with model capability auto-detection & sysfs/`hidraw` backends. |
| **`AcerLightingService.exe` + `OpenRGB.exe` + `{AcerECKeyboard,AcerECLightbar,AcerUSB,DarfonUSB,SunrexUSB}*.dll`** | Lighting orchestrator (`AcerLightingService_NamedPipe`) + OpenRGB SDK + EC WMI / HID / USB HID plugins (`04F2`, `05AF`, `0D62`). | `predator_sense.ko` EC `leds`/sysfs + `predatorsensed` `hidraw` USB RGB drivers (or OpenRGB/hidraw integration) with udev `TAG+="uaccess"`. |
| **`AcerQAAgent.exe` + `AQAUserPS.exe` + `acerqa_ext/sw.inf`** | QuickAccess WebSocket (`:5141`) & WMI (`APGeAction`, `BatteryControl`, `AcerHID2025`, `SetGraphicCpp`/`SGProfileConsole` GPU MUX). | `predator_sense.ko` (`APGeAction` sysfs + `BatteryControl` charge threshold) + `predatorsensed` D-Bus methods + `supergfxctl`/`nvidia-smi`/kernel MUX hooks. |
| **`AcerCCAgent.exe` + `ACCUserPS.exe` + `acercc_ext/sw.inf`** | CareCenter WebSocket (`:4343`) for `BatteryHealthy` (80% limit via `BatteryControl`), `BatteryCalibration`, `BatteryBoost`, disk/RAM checkups. | `predator_sense.ko` / `acpi_call` / `power_supply` (`charge_control_end_threshold` + calibration) + `predatorsensed`. |
| **`AcerDIAgent.exe` + `acerdi_ext/sw.inf`** | DeviceInfo WebSocket (`:4449`) reporting SMBIOS, motherboard, OS, PCI/USB inventory. | Standard Linux `/sys/class/dmi/id/`, `/proc`, `lspci`/`lsusb`, UPower/sysfs in Python backend. |
| **`AcerSystemCentralService` / `AcerSysHardwareService` / `AcerSysMonitorService`** | Alternate SystemMonitor package (shares `AcerGamingFunction` WMI, `EcHID`, WebSocket telemetry). | Unified under `predator_sense.ko` + `predatorsensed`. |
| **`AcerService.exe` / `AcerServiceWrapper.exe` + `AcerEZService.exe`** | Universal Acer telemetry wrapper (`AcerServiceComponent.inf`) & AI Zone / SenseHome updater (`localhost` Go daemon). | Out of scope on Linux (no telemetry bloatware; `SenseHome` overlays unnecessary). |
| **Privilege Model** | Windows Services run as `LocalSystem` (`NT AUTHORITY\SYSTEM`); UWP talks over localhost WebSocket / MQTT. | `predatorsensed` runs as root via `systemd`; GUI/CLI talks over **D-Bus** gated by **PolicyKit** (`org.predatorsense.*`) + `udev` `TAG+="uaccess"` on `/dev/hidraw*`. |
