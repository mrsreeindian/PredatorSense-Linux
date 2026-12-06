# PredatorSense Linux v1.0.2 Release Notes

**PredatorSense Linux v1.0.2** fixes the swapped Red/Blue color channel order on 4-zone EC RGB keyboards so Quick Palette swatches and custom static zone colors display accurately on hardware.

## What's Fixed

- **4-Zone EC RGB Static Color Byte Order (`kernel/predator_sense.c`, `predatorsense/protocol.py`)**:
  - Corrected `SetGamingRgbKb` (WMI Method `6`) packing to `(B << 24) | (G << 16) | (R << 8) | zone_mask` (previously R and B were swapped, causing e.g. Predator Cyan and Electric Amber / Crimson Red and Cyber Violet to display swapped on hardware).

## Quick Install / Upgrade
```bash
tar -xzf predatorsense-linux-1.0.2.tar.gz
cd predatorsense-linux-1.0.2
sudo ./install.sh
```
