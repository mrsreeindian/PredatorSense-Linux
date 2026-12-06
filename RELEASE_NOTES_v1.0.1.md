# PredatorSense Linux V1.0.1 Release Notes

**PredatorSense Linux V1.0.1** fixes reinstalling/upgrading over an existing installation in `install.sh` and improves `uninstall.sh` cleanup on systems without `pip`.

## What's Fixed

- **`install.sh` (`FileExistsError` on reinstall/upgrade)**:
  - `python3 -m installer` previously failed with `FileExistsError: File already exists: /usr/bin/predatorsense` when re-running `sudo ./install.sh` over an existing install.
  - `install.sh` now removes previous `predatorsense*` entrypoints and `predatorsense` / `predatorsense_linux-*` package metadata before installing the new wheel, and passes `--overwrite-existing` when supported by the installed `python-installer` version.
- **`uninstall.sh`**:
  - Added direct cleanup of `predatorsense*` entrypoints and `site-packages`/`dist-packages` files when `pip` is not installed.

## Quick Install / Upgrade
```bash
tar -xzf predatorsense-linux-1.0.1.tar.gz
cd predatorsense-linux-1.0.1
sudo ./install.sh
```
