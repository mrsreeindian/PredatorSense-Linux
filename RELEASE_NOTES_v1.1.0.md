# PredatorSense Linux V1.1.0 Release Notes

**PredatorSense Linux V1.1.0** delivers a major UI redesign, an accurate live Predator PHN16-71 keyboard preview, smooth animations, a critical kernel driver fix for RGB effect colors, and comprehensive backend and GUI reliability fixes.

## Highlights

- **Matte Ice UI Redesign**: Clean `#1A1D1D` / `#2B2E2E` rounded card system with `#D7FEFA` ice-mint accents, Poppins font stack, slim left icon rail with gliding active indicator, and full-height borderless pages (removed redundant topbar).
- **Accurate Live Keyboard Preview**: Large (`830×250`, locked `3.32:1` aspect ratio) Predator PHN16-71 keyboard preview with half-height F-row, `⏻` power key, dedicated `PS` key, highlighted `WASD`/arrow rims, 2-row tall `+` and `ENT` numpad keys, 60 FPS animated effects, RGB crossfades, and intuitive `Whole Keyboard` / `By Zone` editing.
- **Smooth Animations & Responsive Scaling**: `OutCubic` page/nav/toggle/gauge transitions (respecting `Smooth UI Animations`), dynamic WCAG luminance contrast, unified `pt` typography, and working `Comfortable`/`Compact` density modes.
- **Fixed Dynamic RGB Effect Colors**: Corrected the shifted `SetGamingKBBacklight` (Method `20`) byte order in `kernel/predator_sense.c` and `predatorsense/protocol.py` (`[mode, speed, brightness, 0x08(wave)/0x00, direction, R, G, B, 0x03, 0x01]`).
- **Full QA Bugfix Pass**: Fixed `BackendClient` custom-target D-Bus routing, `battery_charge_limit` `0`/`1`/`80`/`100` normalization, `gpu_mode` validation & reboot notice, strict boolean parsing, `usb_charging` validation, `set_lightbar()` dynamic/static gating, `CUSTOM` fan pill writing `0%`, polling resets of unsaved dropdowns, `PerKeyKeyboardWidget` key overlaps, mono backlight scaling, and more (64/64 tests passing).

## Install / Upgrade

```bash
tar -xzf predatorsense-linux-1.1.0.tar.gz
cd predatorsense-linux-1.1.0
sudo ./install.sh --skip-deps
```
