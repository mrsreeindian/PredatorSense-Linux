# PredatorSense Linux V1.1.1 Release Notes

**PredatorSense Linux V1.1.1** adds an intelligent **Smart Fan Curve** controller with cross-checked CPU temperature sensors, major resource-efficiency improvements, full keyboard navigation, a `Ctrl+K` typo-tolerant fuzzy search command palette, a true `#000000` **OLED Pure Black** theme, and unified flowy synced animations.

## Highlights

- **Intelligent Smart Fan Curve**: New `SMART` fan mode alongside `AUTO`, `MAX / TURBO`, and `CUSTOM` with an interactive curve editor (draggable nodes, double-click to add/remove, separate CPU & GPU curves, `Silent` / `Balanced` / `Performance` / `Custom` presets, live crosshair marker, and `MAX 95°` / `88°` safety zone). Uses EMA smoothing, cold-glitch drop rejection, asymmetric ramp limits (`+12%` up / `-6%` down), hysteresis (`3°C`) + hold-down (`6s`), deadband (`3%`), and emergency `100%` override.
- **Verified CPU Temperature Readings**: Cross-checks Acer EC/WMI CPU temperatures against `coretemp` / `k10temp` / `zenpower` / `thermal_zone` (with chassis fallback), rejecting momentary EC cold-read glitches (e.g. `25°C` while die/chassis is `62–92°C`) and displaying the active sensor source across Overview, Performance & Fans, and Diagnostics.
- **Major Resource-Efficiency Gains**:
  - **74× faster** pure GUI 5-page updates (`24.33 ms → 0.327 ms/tick`) by eliminating redundant `setStyleSheet()` calls (`280 → 0` per 10 ticks), caching SVG pixmaps, and stat-caching `ui_prefs.json`.
  - **28× faster** CPU die sensor reads (`0.254 ms → 0.009 ms/call`) via cached sysfs sensor paths.
  - **−40% faster** backend `get_status()` (`60.87 ms → 36.58 ms/call`) via live-`/sys` TTL caches for DMI, sysfs paths, GPUs, and slow static EC/WMI settings (invalidated immediately on writes).
- **Keyboard Navigation**: Jump directly to pages (`Ctrl+1`..`Ctrl+5` / `Alt+1`..`Alt+5`), cycle tabs (`Ctrl+Tab` / `Ctrl+Shift+Tab`), refresh (`Ctrl+R` / `F5`), quit (`Ctrl+Q`), navigate the left icon rail with arrow/`Home`/`End`/`Enter` keys, and see crisp `:focus` rings across interactive controls.
- **`Ctrl+K` Fuzzy Search Command Palette**: Accessible via the centered top search bar pill or `Ctrl+K` / `Ctrl+P`. Find any page, setting, lighting effect, theme, or quick action even with spelling mistakes (e.g., `"chagr limtr"` → *80% Battery Charge Limit*, `"brathng"` → *Breathing*, `"gup mod"` → *GPU MUX*, `"oled blck"` → *OLED Pure Black*, `"fan curv"` → *Smart Auto Curve*), complete with auto-correction hints and pulsing target highlights.
- **Expandable Auto-Responsive Sidebar**: Click the PredatorSense logo to smoothly toggle between the compact icon rail (`64px`) and the expanded labeled sidebar (`216px`, showing page labels, shortcut numbers, brand header, and live model/status footer). Automatically expands when window width `>= 1220px` and collapses on smaller screens.
- **OLED Pure Black Theme**: True `#000000` zero-emission canvas and rail with `#050606` elevated cards and `#D7FEFA` ice-mint accents under **Settings → Appearance → Surface Style**.
- **Flowy Synced Animations**: Unified `OutQuart` / `InOutCubic` motion tokens across page slides/fades, gliding nav indicator, hover/check states, toggles, radial gauges, swatches, and Command Palette open transitions (all honoring *Smooth UI Animations*).

## Install / Upgrade

```bash
tar -xzf predatorsense-linux-1.1.1.tar.gz
cd predatorsense-linux-1.1.1
sudo ./install.sh --skip-deps
```
