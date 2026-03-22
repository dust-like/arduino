#!/usr/bin/env python3
"""Desktop monitor for the Arduino concrete curing box controller."""

from __future__ import annotations

import csv
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

import serial
import serial.tools.list_ports
import tkinter as tk
from tkinter import messagebox, ttk

STATUS_BOOL_FIELDS = ("tec", "heater", "fan", "humidifier", "sensorOk")
STATUS_FLOAT_FIELDS = ("temp", "rh", "targetTemp", "targetRh")
CSV_HEADERS = (
    "timestamp_utc",
    "mode",
    "temp",
    "rh",
    "targetTemp",
    "targetRh",
    "tec",
    "heater",
    "fan",
    "humidifier",
    "sensorOk",
    "fault",
)


@dataclass
class Telemetry:
    mode: str = "UNKNOWN"
    temp: Optional[float] = None
    rh: Optional[float] = None
    target_temp: Optional[float] = None
    target_rh: Optional[float] = None
    tec: bool = False
    heater: bool = False
    fan: bool = False
    humidifier: bool = False
    sensor_ok: bool = False
    fault: str = "NO_DATA"


class CsvLogger:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.file = None
        self.writer = None
        self.path: Optional[Path] = None

    def start_session(self) -> Optional[Path]:
        self.close()
        self.directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        self.path = self.directory / f"curing_box_{timestamp}.csv"
        self.file = self.path.open("w", newline="", encoding="utf-8")
        self.writer = csv.writer(self.file)
        self.writer.writerow(CSV_HEADERS)
        self.file.flush()
        return self.path

    def write(self, telemetry: Telemetry) -> None:
        if self.writer is None or self.file is None:
            self.start_session()
        assert self.writer is not None
        assert self.file is not None
        self.writer.writerow(
            [
                datetime.utcnow().isoformat(timespec="seconds") + "Z",
                telemetry.mode,
                "" if telemetry.temp is None else f"{telemetry.temp:.2f}",
                "" if telemetry.rh is None else f"{telemetry.rh:.2f}",
                "" if telemetry.target_temp is None else f"{telemetry.target_temp:.2f}",
                "" if telemetry.target_rh is None else f"{telemetry.target_rh:.2f}",
                int(telemetry.tec),
                int(telemetry.heater),
                int(telemetry.fan),
                int(telemetry.humidifier),
                int(telemetry.sensor_ok),
                telemetry.fault,
            ]
        )
        self.file.flush()

    def close(self) -> None:
        if self.file is not None:
            self.file.close()
        self.file = None
        self.writer = None
        self.path = None


class SerialWorker(threading.Thread):
    def __init__(self, event_queue: "queue.Queue[tuple[str, object]]") -> None:
        super().__init__(daemon=True)
        self.event_queue = event_queue
        self.command_queue: "queue.Queue[str]" = queue.Queue()
        self.stop_event = threading.Event()
        self.serial_port: Optional[serial.Serial] = None
        self.last_status_time = 0.0
        self.connected = False

    def connect(self, port: str, baudrate: int = 115200) -> None:
        self.command_queue.put(f"__CONNECT__:{port}:{baudrate}")

    def disconnect(self) -> None:
        self.command_queue.put("__DISCONNECT__")

    def send_line(self, line: str) -> None:
        self.command_queue.put(line)

    def close(self) -> None:
        self.stop_event.set()
        self.command_queue.put("__QUIT__")

    def _set_connection_state(self, connected: bool, message: Optional[str] = None) -> None:
        if self.connected == connected and message is None:
            return
        self.connected = connected
        self.event_queue.put(("connection", connected))
        if message:
            self.event_queue.put(("log", message))

    def _open_port(self, port: str, baudrate: int) -> None:
        if self.serial_port is not None:
            self._close_port()
        self.serial_port = serial.Serial(port=port, baudrate=baudrate, timeout=0.2)
        self.last_status_time = 0.0
        self._set_connection_state(True, f"Connected to {port} @ {baudrate}")
        self.send_line("PING")
        self.send_line("GET")

    def _close_port(self) -> None:
        if self.serial_port is None:
            return
        port_name = self.serial_port.port
        self.serial_port.close()
        self.serial_port = None
        self._set_connection_state(False, f"Disconnected from {port_name}")

    def _handle_meta_command(self, cmd: str) -> bool:
        if cmd == "__QUIT__":
            self._close_port()
            return True
        if cmd == "__DISCONNECT__":
            self._close_port()
            return False
        if cmd.startswith("__CONNECT__:"):
            _, port, baudrate = cmd.split(":", 2)
            try:
                self._open_port(port, int(baudrate))
            except Exception as exc:  # GUI surface for serial failures.
                self.event_queue.put(("error", f"Failed to connect: {exc}"))
                self._close_port()
            return False
        return False

    def _drain_commands(self) -> bool:
        while True:
            try:
                cmd = self.command_queue.get_nowait()
            except queue.Empty:
                break

            if cmd.startswith("__"):
                if self._handle_meta_command(cmd):
                    return True
                continue

            if self.serial_port is None:
                self.event_queue.put(("error", "Serial port is not connected."))
                continue

            try:
                self.serial_port.write((cmd + "\n").encode("utf-8"))
                self.event_queue.put(("log", f"> {cmd}"))
            except Exception as exc:
                self.event_queue.put(("error", f"Write failed: {exc}"))
                self._close_port()
        return False

    def _read_serial(self) -> None:
        if self.serial_port is None:
            return

        try:
            while self.serial_port.in_waiting:
                raw = self.serial_port.readline().decode("utf-8", errors="replace").strip()
                if raw:
                    self.event_queue.put(("line", raw))
        except Exception as exc:
            self.event_queue.put(("error", f"Read failed: {exc}"))
            self._close_port()

    def run(self) -> None:
        while not self.stop_event.is_set():
            if self._drain_commands():
                return
            self._read_serial()
            if self.serial_port and time.time() - self.last_status_time > 5.0:
                try:
                    self.serial_port.write(b"GET\n")
                    self.last_status_time = time.time()
                except Exception as exc:
                    self.event_queue.put(("error", f"Heartbeat failed: {exc}"))
                    self._close_port()
            time.sleep(0.05)


def parse_status_line(line: str) -> Optional[Telemetry]:
    if not line.startswith("STATUS;"):
        return None

    fields: Dict[str, str] = {}
    for item in line.split(";")[1:]:
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        fields[key] = value.strip()

    def parse_float(key: str) -> Optional[float]:
        value = fields.get(key)
        if value is None:
            return None
        lowered = value.lower()
        if lowered in ("nan", "", "none"):
            return None
        try:
            return float(value)
        except ValueError:
            return None

    def parse_bool(key: str) -> bool:
        return fields.get(key, "0") == "1"

    return Telemetry(
        mode=fields.get("mode", "UNKNOWN"),
        temp=parse_float("temp"),
        rh=parse_float("rh"),
        target_temp=parse_float("targetTemp"),
        target_rh=parse_float("targetRh"),
        tec=parse_bool("tec"),
        heater=parse_bool("heater"),
        fan=parse_bool("fan"),
        humidifier=parse_bool("humidifier"),
        sensor_ok=parse_bool("sensorOk"),
        fault=fields.get("fault", "UNKNOWN"),
    )


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Concrete Curing Box Monitor")
        self.root.geometry("960x680")
        self.event_queue: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.worker = SerialWorker(self.event_queue)
        self.worker.start()
        self.telemetry = Telemetry()
        self.csv_logger = CsvLogger(Path.cwd() / "monitor_logs")
        self.csv_session_started = False

        self.port_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="AUTO")
        self.target_temp_var = tk.StringVar(value="20.0")
        self.target_rh_var = tk.StringVar(value="95.0")

        self.status_vars = {
            "temp": tk.StringVar(value="--.- °C"),
            "rh": tk.StringVar(value="--.- %RH"),
            "mode": tk.StringVar(value="UNKNOWN"),
            "fault": tk.StringVar(value="NO_DATA"),
            "sensor": tk.StringVar(value="No"),
            "tec": tk.StringVar(value="OFF"),
            "heater": tk.StringVar(value="OFF"),
            "fan": tk.StringVar(value="OFF"),
            "humidifier": tk.StringVar(value="OFF"),
            "csv": tk.StringVar(value="CSV: idle"),
        }

        self._build_ui()
        self.refresh_ports()
        self.root.after(150, self.process_events)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        conn = ttk.LabelFrame(main, text="Connection")
        conn.pack(fill=tk.X, pady=6)
        ttk.Button(conn, text="Refresh Ports", command=self.refresh_ports).grid(row=0, column=0, padx=4, pady=4)
        self.port_combo = ttk.Combobox(conn, textvariable=self.port_var, width=24, state="readonly")
        self.port_combo.grid(row=0, column=1, padx=4, pady=4)
        ttk.Button(conn, text="Connect", command=self.connect).grid(row=0, column=2, padx=4, pady=4)
        ttk.Button(conn, text="Disconnect", command=self.worker.disconnect).grid(row=0, column=3, padx=4, pady=4)
        ttk.Label(conn, textvariable=self.status_vars["csv"]).grid(row=0, column=4, padx=8, pady=4, sticky="w")

        status = ttk.LabelFrame(main, text="Live Status")
        status.pack(fill=tk.X, pady=6)
        labels = [
            ("Temperature", "temp"),
            ("Humidity", "rh"),
            ("Mode", "mode"),
            ("Sensor OK", "sensor"),
            ("Fault", "fault"),
            ("TEC", "tec"),
            ("Heater", "heater"),
            ("Fan", "fan"),
            ("Humidifier", "humidifier"),
        ]
        for idx, (caption, key) in enumerate(labels):
            ttk.Label(status, text=caption + ":").grid(row=idx // 3, column=(idx % 3) * 2, sticky="e", padx=4, pady=4)
            ttk.Label(status, textvariable=self.status_vars[key], width=18).grid(row=idx // 3, column=(idx % 3) * 2 + 1, sticky="w", padx=4, pady=4)

        control = ttk.LabelFrame(main, text="Controller")
        control.pack(fill=tk.X, pady=6)
        ttk.Label(control, text="Mode").grid(row=0, column=0, padx=4, pady=4)
        ttk.Combobox(control, textvariable=self.mode_var, values=["AUTO", "MANUAL"], state="readonly", width=10).grid(row=0, column=1, padx=4, pady=4)
        ttk.Button(control, text="Apply Mode", command=self.apply_mode).grid(row=0, column=2, padx=4, pady=4)
        ttk.Label(control, text="Target Temp (°C)").grid(row=1, column=0, padx=4, pady=4)
        ttk.Entry(control, textvariable=self.target_temp_var, width=10).grid(row=1, column=1, padx=4, pady=4)
        ttk.Button(control, text="Set Temp", command=self.apply_target_temp).grid(row=1, column=2, padx=4, pady=4)
        ttk.Label(control, text="Target RH (%)").grid(row=2, column=0, padx=4, pady=4)
        ttk.Entry(control, textvariable=self.target_rh_var, width=10).grid(row=2, column=1, padx=4, pady=4)
        ttk.Button(control, text="Set RH", command=self.apply_target_rh).grid(row=2, column=2, padx=4, pady=4)
        ttk.Button(control, text="Request Status", command=lambda: self.worker.send_line("GET")).grid(row=3, column=0, padx=4, pady=4)
        ttk.Button(control, text="Safe Stop", command=lambda: self.worker.send_line("SAFE")).grid(row=3, column=1, padx=4, pady=4)

        manual = ttk.LabelFrame(main, text="Manual Outputs (only valid in MANUAL mode)")
        manual.pack(fill=tk.X, pady=6)
        outputs = ["TEC", "HEATER", "FAN", "HUMIDIFIER"]
        for idx, output in enumerate(outputs):
            ttk.Button(manual, text=f"{output} ON", command=lambda o=output: self.worker.send_line(f"OUTPUT;{o}=ON")).grid(row=0, column=idx, padx=4, pady=4)
            ttk.Button(manual, text=f"{output} OFF", command=lambda o=output: self.worker.send_line(f"OUTPUT;{o}=OFF")).grid(row=1, column=idx, padx=4, pady=4)

        log_frame = ttk.LabelFrame(main, text="Event Log")
        log_frame.pack(fill=tk.BOTH, expand=True, pady=6)
        self.log_text = tk.Text(log_frame, wrap="word", height=20)
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.log_text.configure(state=tk.DISABLED)

    def log(self, message: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, f"[{time.strftime('%H:%M:%S')}] {message}\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def refresh_ports(self) -> None:
        ports = [port.device for port in serial.tools.list_ports.comports()]
        self.port_combo["values"] = ports
        if ports and self.port_var.get() not in ports:
            self.port_var.set(ports[0])
        self.log(f"Detected ports: {ports or 'none'}")

    def connect(self) -> None:
        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Please select a serial port first.")
            return
        self.worker.connect(port)

    def apply_mode(self) -> None:
        self.worker.send_line(f"SET;MODE={self.mode_var.get()}")

    def apply_target_temp(self) -> None:
        self.worker.send_line(f"SET;TARGET_TEMP={self.target_temp_var.get()}")

    def apply_target_rh(self) -> None:
        self.worker.send_line(f"SET;TARGET_RH={self.target_rh_var.get()}")

    def update_status(self, telemetry: Telemetry) -> None:
        self.telemetry = telemetry
        self.status_vars["temp"].set("--.- °C" if telemetry.temp is None else f"{telemetry.temp:.2f} °C")
        self.status_vars["rh"].set("--.- %RH" if telemetry.rh is None else f"{telemetry.rh:.2f} %RH")
        self.status_vars["mode"].set(telemetry.mode)
        self.status_vars["fault"].set(telemetry.fault)
        self.status_vars["sensor"].set("Yes" if telemetry.sensor_ok else "No")
        self.status_vars["tec"].set("ON" if telemetry.tec else "OFF")
        self.status_vars["heater"].set("ON" if telemetry.heater else "OFF")
        self.status_vars["fan"].set("ON" if telemetry.fan else "OFF")
        self.status_vars["humidifier"].set("ON" if telemetry.humidifier else "OFF")
        if telemetry.target_temp is not None:
            self.target_temp_var.set(f"{telemetry.target_temp:.2f}")
        if telemetry.target_rh is not None:
            self.target_rh_var.set(f"{telemetry.target_rh:.2f}")
        self.mode_var.set(telemetry.mode)

    def start_csv_session(self) -> None:
        if self.csv_session_started:
            return
        path = self.csv_logger.start_session()
        self.csv_session_started = True
        if path is not None:
            self.status_vars["csv"].set(f"CSV: {path}")
            self.log(f"CSV logging started: {path}")

    def stop_csv_session(self) -> None:
        if self.csv_session_started:
            self.log("CSV logging stopped")
        self.csv_logger.close()
        self.csv_session_started = False
        self.status_vars["csv"].set("CSV: idle")

    def process_events(self) -> None:
        while True:
            try:
                kind, payload = self.event_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "line":
                self.log(str(payload))
                status = parse_status_line(str(payload))
                if status is not None:
                    self.update_status(status)
                    try:
                        self.start_csv_session()
                        self.csv_logger.write(status)
                    except OSError as exc:
                        self.log("ERROR: CSV write failed: " + str(exc))
                        self.stop_csv_session()
            elif kind == "log":
                self.log(str(payload))
            elif kind == "error":
                self.log("ERROR: " + str(payload))
            elif kind == "connection":
                if payload:
                    self.stop_csv_session()
                else:
                    self.stop_csv_session()

        self.root.after(150, self.process_events)

    def on_close(self) -> None:
        self.stop_csv_session()
        self.worker.close()
        self.root.after(100, self.root.destroy)


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
