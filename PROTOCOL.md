# PredatorSense 5.2.109 WMI & Hardware Protocol Specification

Reverse-engineered via Ghidra 12.2 from `PredatorSense_Acer_5.2.109_W11x64`:
- `AcerHardwareService.exe`
- `AcerAgentService.exe`
- `AcerLightingService.exe`
- `AcerECKeyboardController.dll`
- `Predator PHN16-71.ini`

## 1. ACPI WMI Interfaces (`ROOT\WMI`)

| WMI Class | GUID | Purpose |
| :--- | :--- | :--- |
| `AcerGamingFunction` (`WMID_GUID4`) | `7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56` | Power profiles, fan behavior/speed, sensors, RGB keyboard |
| `APGeAction` (`WMID_GUID3`) | `61EF69EA-865C-4BC3-A502-A0DEBA0CB531` | `GetFunction` / `SetFunction` (AC status, 30s backlight timer) |
| `APGeEvent` (`ACERWMID_EVENT_GUID`) | `676AA15E-6A47-4D9F-A2CC-1E6D18D14026` | Turbo key, AC change, battery boost WMI events |

## 2. `AcerGamingFunction` Method IDs & Payloads

| Method ID | Name | Input Type | Output Type | Notes |
| :---: | :--- | :--- | :--- | :--- |
| `2` | `SetGamingLED` | `u8[8/12/16]` or `u64` | `u32` | Zone enable (`[8,0,0,0,0,0x0F,...]`), Turbo LED (`0x10001` on, `0x00001` off) |
| `4` | `GetGamingLED` | `u32` | `u64` | Turbo LED status: `(out >> 8) & 3` when `(out & 0xFF) == 0` |
| `5` | `GetGamingSysInfo` | `u32` | `u64` | Capabilities & telemetry (temps, fan RPMs, battery boost) |
| `6` | `SetGamingRgbKb` | `u64` | `u32` | Per-zone static RGB: `((B << 16 \| G << 8 \| R) << 8) \| (1 << zone)` |
| `14` | `SetGamingFanBehavior` | `u64` | `u32` | Fan mode bitmask (Auto=1, Turbo=2, Manual=3) |
| `15` | `GetGamingFanBehavior` | `u32` | `u64` | Current fan mode bitmask |
| `16` | `SetGamingFanSpeed` | `u64` | `u32` | `(pct << 8) \| fan_id` |
| `17` | `GetGamingFanSpeed` | `u32` | `u64` | Input `fan_id`; output `pct = (out >> 8) & 0xFF` |
| `20` | `SetGamingKBBacklight` | `u8[16]` | `u32` | Dynamic RGB effect / global brightness |
| `21` | `GetGamingKBBacklight` | `u32` | `u8[16]` | Query current keyboard backlight state |
| `22` | `SetGamingMiscSetting` | `u64` | `u32` | `setting_id \| (value << 8)` |
| `23` | `GetGamingMiscSetting` | `u32` | `u64` | `setting_id` -> `(out >> 8)` |

## 3. Power / Operating Modes (`Get/SetGamingMiscSetting`)

- **Query supported profiles:** `GetGamingMiscSetting(0x0A)` -> bitmask in `out >> 8`:
  - Bit `0` (`0x01`): `QUIET` -> mode `0`
  - Bit `1` (`0x02`): `DEFAULT` (Balanced) -> mode `1`
  - Bit `4` (`0x10`): `EXTREME` (Performance) -> mode `4`
  - Bit `5` (`0x20`): `TURBO` -> mode `5`
  - Bit `6` (`0x40`): `ECO` -> mode `6`
- **Get current mode:** `GetGamingMiscSetting(0x0B)` -> `(out >> 8) & 0xFF`
- **Set mode:** `SetGamingMiscSetting(0x0B | (mode << 8))`

## 4. Fan Control & Sensors

### `GetGamingSysInfo` Commands (`method 5`)
- `0x000`: Fan support bitmask in `(out >> 16) & 0xFFFF`:
  - Bit `1` (`0x02`): CPU fan
  - Bit `3` (`0x08`): SYS1 fan
  - Bit `5` (`0x20`): GPU1 fan
  - Bit `7` (`0x80`): SYS2 fan
  - Bit `8` (`0x100`): GPU2 fan
- `0x101`: CPU temperature (°C) in `(out >> 8) & 0xFFFF`
- `0x301`: System temperature (°C) in `(out >> 8) & 0xFFFF`
- `0xA01`: GPU1 temperature (°C) in `(out >> 8) & 0xFFFF`
- `0xB01`: GPU2 temperature (°C) in `(out >> 8) & 0xFFFF`
- `0x201`: CPU fan RPM in `(out >> 8) & 0x1FFF`
- `0x601`: GPU1 fan RPM in `(out >> 8) & 0x1FFF`
- `0x901`: GPU2 fan RPM in `(out >> 8) & 0x1FFF`

### Fan Behavior Bit Layout (`methods 14 & 15`)
- `fan_mask` (low 16 bits): bit `0`=CPU, bit `1`=SYS1, bit `2`=SYS2, bit `3`=GPU1, bit `4`=GPU2
- `behavior` (`1`=Auto, `2`=Turbo, `3`=Custom/Manual):
  - Set input (`u64`): `fan_mask | (cpu_mode << 16) | (sys1_mode << 18) | (sys2_mode << 20) | (gpu1_mode << 22) | (gpu2_mode << 24)`
  - Get output (`u64`): status in byte 0 (`0`=OK), CPU=`(out>>8)&3`, SYS1=`(out>>10)&3`, SYS2=`(out>>12)&3`, GPU1=`(out>>14)&3`, GPU2=`(out>>16)&3`

### Fan Speed IDs (`methods 16 & 17`)
- `fan_id`: `1`=CPU, `2`=SYS1, `3`=SYS2, `4`=GPU1, `5`=GPU2
- Set input (`u64`): `(speed_pct << 8) | fan_id` (`speed_pct` in `0..100`)

## 5. EC Keyboard RGB (`AcerECKeyboardController.dll`)

- **Dynamic Mode (`SetGamingKBBacklight`, method 20, 16 bytes):**
  - `[0]`: `mode` (`0`=Static, `1`=Breathing, `2`=Neon, `3`=Wave, `4`=Shifting, `5`=Zoom, `6`=Meteor, `7`=Twinkling)
  - `[1]`: `speed` (`0..9`)
  - `[2]`: `brightness` (`0..100`)
  - `[3]`: `direction` (`0`, `1`=Right->Left, `2`=Left->Right)
  - `[4]`: `R`, `[5]`: `G`, `[6]`: `B`, `[7]`: `0`
  - `[8]`: `0x03`, `[9]`: `0x01`, `[10..15]`: `0x00`
- **Static Per-Zone RGB (`SetGamingRgbKb`, method 6, `u64`):**
  - First call `SetGamingLED` (method `2`) to turn zones on (`byte[0]=8`, `byte[5]=0x0F`, length 8/12/16 per SMBIOS Type 172)
  - Then call `SetGamingKBBacklight` (method `20`) with `mode=0`, `brightness`, `[8]=0x03`, `[9]=0x01`
  - Then for each zone `z` (`0..3`): `SetGamingRgbKb(((B << 24) | (G << 16) | (R << 8) | (1 << z)))`
