#!/usr/bin/env python3
"""PySide6 desktop GUI for PredatorSense Linux."""

from __future__ import annotations

import sys
from typing import List, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .protocol import POWER_MODES, RGB_MODES, PredatorSenseBackend

STYLESHEET = """
QMainWindow, QWidget {
    background-color: #0b0e14;
    color: #e6edf3;
    font-family: "Inter", "Noto Sans", sans-serif;
    font-size: 13px;
}
QFrame#Card {
    background-color: #131924;
    border: 1px solid #222c3d;
    border-radius: 10px;
}
QLabel#Title {
    font-size: 20px;
    font-weight: 700;
    color: #00d4ff;
    letter-spacing: 1px;
}
QLabel#SectionTitle {
    font-size: 14px;
    font-weight: 700;
    color: #93c5fd;
}
QLabel#MetricValue {
    font-size: 22px;
    font-weight: 700;
    color: #ffffff;
}
QPushButton {
    background-color: #1c2434;
    border: 1px solid #2e3b52;
    border-radius: 6px;
    padding: 8px 14px;
    font-weight: 600;
}
QPushButton:hover {
    border-color: #00d4ff;
    background-color: #232e42;
}
QPushButton:checked {
    background-color: #006c8a;
    border-color: #00d4ff;
    color: #ffffff;
}
QPushButton#TurboBtn:checked {
    background-color: #8f1d35;
    border-color: #ff3b5c;
}
QPushButton#PrimaryBtn {
    background-color: #008bb0;
    border-color: #00d4ff;
    color: #ffffff;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #1f2937;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #00d4ff;
    width: 16px;
    height: 16px;
    margin: -5px 0;
    border-radius: 8px;
}
QComboBox {
    background-color: #1c2434;
    border: 1px solid #2e3b52;
    border-radius: 6px;
    padding: 6px 10px;
}
"""


class PredatorSenseWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.backend = PredatorSenseBackend()
        self.zone_colors: List[Tuple[int, int, int]] = [(0, 200, 255)] * 4

        self.setWindowTitle("PredatorSense Linux — Predator PHN16-71")
        self.resize(860, 660)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(14)
        root.setContentsMargins(18, 18, 18, 18)

        # Header
        header = QHBoxLayout()
        title = QLabel("PREDATORSENSE")
        title.setObjectName("Title")
        self.status_badge = QLabel("Checking driver...")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.status_badge)
        root.addLayout(header)

        # Telemetry Strip
        telem_card = self._make_card()
        telem_layout = QGridLayout(telem_card)
        self.lbl_cpu_temp = self._metric_box(telem_layout, 0, "CPU TEMP")
        self.lbl_gpu_temp = self._metric_box(telem_layout, 1, "GPU TEMP")
        self.lbl_cpu_rpm = self._metric_box(telem_layout, 2, "CPU FAN")
        self.lbl_gpu_rpm = self._metric_box(telem_layout, 3, "GPU FAN")
        root.addWidget(telem_card)

        # Power Mode Card
        power_card = self._make_card()
        power_layout = QVBoxLayout(power_card)
        p_hdr = QLabel("OPERATING & POWER MODE")
        p_hdr.setObjectName("SectionTitle")
        power_layout.addWidget(p_hdr)

        p_row = QHBoxLayout()
        self.power_group = QButtonGroup(self)
        self.power_buttons = {}
        for mode in POWER_MODES:
            btn = QPushButton(mode.upper())
            btn.setCheckable(True)
            if mode == "turbo":
                btn.setObjectName("TurboBtn")
            btn.clicked.connect(lambda checked, m=mode: self._on_power_clicked(m))
            self.power_group.addButton(btn)
            self.power_buttons[mode] = btn
            p_row.addWidget(btn)
        power_layout.addLayout(p_row)
        root.addWidget(power_card)

        # Fan Control Card
        fan_card = self._make_card()
        fan_layout = QVBoxLayout(fan_card)
        f_hdr = QLabel("FAN CONTROL")
        f_hdr.setObjectName("SectionTitle")
        fan_layout.addWidget(f_hdr)

        f_mode_row = QHBoxLayout()
        self.fan_group = QButtonGroup(self)
        self.fan_buttons = {}
        for fmode, label in (("auto", "AUTO"), ("turbo", "MAX / TURBO"), ("custom", "CUSTOM")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, fm=fmode: self._on_fan_mode_clicked(fm))
            self.fan_group.addButton(btn)
            self.fan_buttons[fmode] = btn
            f_mode_row.addWidget(btn)
        fan_layout.addLayout(f_mode_row)

        sliders_grid = QGridLayout()
        self.sld_cpu, self.lbl_cpu_pct = self._speed_slider(sliders_grid, 0, "CPU Fan Speed")
        self.sld_gpu, self.lbl_gpu_pct = self._speed_slider(sliders_grid, 1, "GPU Fan Speed")
        fan_layout.addLayout(sliders_grid)

        apply_fan = QPushButton("Apply Custom Fan Speeds")
        apply_fan.setObjectName("PrimaryBtn")
        apply_fan.clicked.connect(self._apply_custom_fans)
        fan_layout.addWidget(apply_fan, alignment=Qt.AlignRight)
        root.addWidget(fan_card)

        # Keyboard RGB Card
        rgb_card = self._make_card()
        rgb_layout = QVBoxLayout(rgb_card)
        r_hdr = QLabel("KEYBOARD RGB LIGHTING (4-ZONE EC)")
        r_hdr.setObjectName("SectionTitle")
        rgb_layout.addWidget(r_hdr)

        rgb_top = QHBoxLayout()
        rgb_top.addWidget(QLabel("Effect:"))
        self.cmb_rgb_mode = QComboBox()
        for m in RGB_MODES:
            self.cmb_rgb_mode.addItem(m.capitalize(), m)
        self.cmb_rgb_mode.currentIndexChanged.connect(self._update_rgb_controls)
        rgb_top.addWidget(self.cmb_rgb_mode)

        rgb_top.addWidget(QLabel("Direction:"))
        self.cmb_rgb_dir = QComboBox()
        self.cmb_rgb_dir.addItem("Right → Left", "rtl")
        self.cmb_rgb_dir.addItem("Left → Right", "ltr")
        rgb_top.addWidget(self.cmb_rgb_dir)

        self.chk_sync_zones = QCheckBox("Sync All 4 Zones")
        self.chk_sync_zones.setChecked(True)
        rgb_top.addWidget(self.chk_sync_zones)
        rgb_top.addStretch()
        rgb_layout.addLayout(rgb_top)

        zones_row = QHBoxLayout()
        self.zone_btns: List[QPushButton] = []
        for idx in range(4):
            zb = QPushButton(f"Zone {idx + 1}")
            zb.clicked.connect(lambda checked, i=idx: self._pick_zone_color(i))
            self.zone_btns.append(zb)
            zones_row.addWidget(zb)
        self._refresh_zone_swatches()
        rgb_layout.addLayout(zones_row)

        rgb_sliders = QGridLayout()
        self.sld_rgb_bright, self.lbl_rgb_bright = self._range_slider(
            rgb_sliders, 0, "Brightness", 0, 100, 100, "%"
        )
        self.sld_rgb_speed, self.lbl_rgb_speed = self._range_slider(
            rgb_sliders, 1, "Speed", 0, 9, 5, ""
        )
        rgb_layout.addLayout(rgb_sliders)

        apply_rgb = QPushButton("Apply Keyboard Lighting")
        apply_rgb.setObjectName("PrimaryBtn")
        apply_rgb.clicked.connect(self._apply_rgb)
        rgb_layout.addWidget(apply_rgb, alignment=Qt.AlignRight)
        root.addWidget(rgb_card)

        self._update_rgb_controls()
        self.refresh_status()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(1500)

    def _make_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        return card

    def _metric_box(self, grid: QGridLayout, col: int, title: str) -> QLabel:
        box = QVBoxLayout()
        t = QLabel(title)
        t.setStyleSheet("color: #7d8590; font-size: 11px; font-weight: 700;")
        v = QLabel("--")
        v.setObjectName("MetricValue")
        box.addWidget(t)
        box.addWidget(v)
        grid.addLayout(box, 0, col)
        return v

    def _range_slider(
        self, grid: QGridLayout, row: int, label: str, lo: int, hi: int, val: int, suffix: str
    ) -> Tuple[QSlider, QLabel]:
        grid.addWidget(QLabel(label), row, 0)
        sld = QSlider(Qt.Horizontal)
        sld.setRange(lo, hi)
        sld.setValue(val)
        lbl = QLabel(f"{val}{suffix}")
        lbl.setMinimumWidth(48)
        sld.valueChanged.connect(lambda v, l=lbl, s=suffix: l.setText(f"{v}{s}"))
        grid.addWidget(sld, row, 1)
        grid.addWidget(lbl, row, 2)
        return sld, lbl

    def _speed_slider(self, grid: QGridLayout, row: int, label: str) -> Tuple[QSlider, QLabel]:
        return self._range_slider(grid, row, label, 0, 100, 50, "%")

    def _refresh_zone_swatches(self) -> None:
        for idx, btn in enumerate(self.zone_btns):
            r, g, b = self.zone_colors[idx]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            fg = "#000000" if lum > 140 else "#ffffff"
            btn.setStyleSheet(
                f"background-color: rgb({r},{g},{b}); color: {fg}; border: 1px solid #3c4a63;"
            )

    def _update_rgb_controls(self) -> None:
        mode = self.cmb_rgb_mode.currentData()
        is_static = mode == "static"
        self.sld_rgb_speed.setEnabled(not is_static)
        self.cmb_rgb_dir.setEnabled(not is_static)
        self.chk_sync_zones.setEnabled(is_static)
        for i, btn in enumerate(self.zone_btns):
            btn.setEnabled(is_static or i == 0)

    def _pick_zone_color(self, idx: int) -> None:
        r, g, b = self.zone_colors[idx]
        c = QColorDialog.getColor(QColor(r, g, b), self, f"Select Zone {idx + 1} Color")
        if not c.isValid():
            return
        rgb = (c.red(), c.green(), c.blue())
        if self.chk_sync_zones.isChecked() or self.cmb_rgb_mode.currentData() != "static":
            self.zone_colors = [rgb] * 4
        else:
            self.zone_colors[idx] = rgb
        self._refresh_zone_swatches()

    def _show_error(self, exc: Exception) -> None:
        QMessageBox.warning(self, "PredatorSense Error", str(exc))

    def _on_power_clicked(self, mode: str) -> None:
        try:
            self.backend.set_power_mode(mode)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)

    def _on_fan_mode_clicked(self, mode: str) -> None:
        try:
            if mode == "custom":
                self.backend.set_fan_mode(
                    "custom", cpu_pct=self.sld_cpu.value(), gpu_pct=self.sld_gpu.value()
                )
            else:
                self.backend.set_fan_mode(mode)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)

    def _apply_custom_fans(self) -> None:
        try:
            self.backend.set_fan_mode(
                "custom", cpu_pct=self.sld_cpu.value(), gpu_pct=self.sld_gpu.value()
            )
            self.fan_buttons["custom"].setChecked(True)
            self.refresh_status()
        except Exception as exc:
            self._show_error(exc)

    def _apply_rgb(self) -> None:
        try:
            mode = self.cmb_rgb_mode.currentData()
            br = self.sld_rgb_bright.value()
            if mode == "static":
                self.backend.set_rgb_zones(self.zone_colors, brightness=br)
            else:
                self.backend.set_rgb_effect(
                    mode,
                    speed=self.sld_rgb_speed.value(),
                    brightness=br,
                    direction=self.cmb_rgb_dir.currentData(),
                    rgb=self.zone_colors[0],
                )
        except Exception as exc:
            self._show_error(exc)

    def refresh_status(self) -> None:
        st = self.backend.get_status()
        if not st.driver_loaded:
            self.status_badge.setText("Driver NOT loaded (run sudo make install)")
            self.status_badge.setStyleSheet("color: #f87171; font-weight: 700;")
            return

        self.status_badge.setText("Connected to predator_sense WMI")
        self.status_badge.setStyleSheet("color: #34d399; font-weight: 700;")
        self.lbl_cpu_temp.setText(f"{st.cpu_temp_c}°C" if st.cpu_temp_c is not None else "--")
        self.lbl_gpu_temp.setText(f"{st.gpu_temp_c}°C" if st.gpu_temp_c is not None else "--")
        self.lbl_cpu_rpm.setText(f"{st.cpu_fan_rpm} RPM" if st.cpu_fan_rpm is not None else "--")
        self.lbl_gpu_rpm.setText(f"{st.gpu_fan_rpm} RPM" if st.gpu_fan_rpm is not None else "--")

        if st.power_mode in self.power_buttons:
            self.power_buttons[st.power_mode].setChecked(True)

        if st.cpu_fan_mode == st.gpu_fan_mode and st.cpu_fan_mode in self.fan_buttons:
            self.fan_buttons[st.cpu_fan_mode].setChecked(True)


def launch_gui() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLESHEET)
    win = PredatorSenseWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(launch_gui())
