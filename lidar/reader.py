"""
RPLIDAR reader — S2 defaults (1 Mbps serial over USB adapter).

Usage:
    python -m lidar.reader --list-ports
    python -m lidar.reader --port COM3
    python -m lidar.reader --gpio          # Use Jetson UART pins instead of USB
"""

# Jetson hardware UART for GPIO pin connection (TX/RX on 40-pin header)
JETSON_UART = "/dev/ttyTHS1"

import argparse
import math
import os
import sys
import threading
import time

try:
    import serial.tools.list_ports
except ImportError:
    serial = None  # type: ignore


def _patch_pyrplidar():
    """Fix pyrplidar dense capsule bugs:
    1. DenseCabin byte order is big-endian but protocol is little-endian.
    2. _parse_capsule applies << 2 to dense distances (already in mm).
    """
    try:
        import pyrplidar as _mod

        def _cabin_init(self, raw_bytes):
            self.distance = raw_bytes[0] + (raw_bytes[1] << 8)

        _mod.PyRPlidarDenseCabin.__init__ = _cabin_init

        @classmethod
        def _fixed_parse(cls, capsule_prev, capsule_current):
            nodes = []
            currentStartAngle_q8 = capsule_current.start_angle_q6 << 2
            prevStartAngle_q8 = capsule_prev.start_angle_q6 << 2
            diffAngle_q8 = currentStartAngle_q8 - prevStartAngle_q8
            if prevStartAngle_q8 > currentStartAngle_q8:
                diffAngle_q8 += (360 << 8)
            angleInc_q16 = (diffAngle_q8 << 8) // 40
            currentAngle_raw_q16 = prevStartAngle_q8 << 8
            for pos in range(len(capsule_prev.cabins)):
                syncBit = 1 if (((currentAngle_raw_q16 + angleInc_q16) % (360 << 16)) < angleInc_q16) else 0
                angle_q6 = currentAngle_raw_q16 >> 10
                if angle_q6 < 0:
                    angle_q6 += (360 << 6)
                if angle_q6 >= (360 << 6):
                    angle_q6 -= (360 << 6)
                currentAngle_raw_q16 += angleInc_q16
                dist_q2 = capsule_prev.cabins[pos].distance * 4
                node = _mod.PyRPlidarMeasurementHQ(syncBit, angle_q6, dist_q2)
                nodes.append(node)
            return nodes

        _mod.PyRPlidarScanDenseCapsule._parse_capsule = _fixed_parse
    except ImportError:
        pass


_patch_pyrplidar()

MODEL_BAUD = {
    "s2": 1_000_000,
    "s1": 256_000,
    "a3": 256_000,
    "a1": 115_200,
    "a2": 115_200,
}

MODEL_SCAN_TYPE = {
    "s2": "express",
    "s1": "express",
    "a3": "express",
    "a1": "normal",
    "a2": "normal",
}


def list_serial_ports():
    """Return available serial port device names."""
    if serial is None:
        return []
    return [p.device for p in serial.tools.list_ports.comports()]


NUM_SLOTS = 4500


class LidarReader:
    """Background scan reader for RPLIDAR devices."""

    def __init__(self, port, *, baudrate=1_000_000, scan_type='express', demo=False, motor_pwm=660, use_normal_scan=False, express_mode=None):
        self.port = port
        self.baudrate = baudrate
        self.scan_type = scan_type
        self.demo = demo
        self.motor_pwm = motor_pwm
        self.use_normal_scan = use_normal_scan
        self.express_mode = express_mode
        self._lidar = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._connected = False
        self._error = None
        self._scan = []
        self._scan_hz = 0.0

    @property
    def connected(self):
        return self._connected

    @property
    def error(self):
        return self._error

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        self._disconnect()

    def get_scan(self):
        """Return a snapshot of the latest scan and metadata."""
        with self._lock:
            points = list(self._scan)
            return {
                "points": points,
                "count": len(points),
                "scan_hz": round(self._scan_hz, 1),
                "connected": self._connected,
                "port": self.port,
                "error": self._error,
            }

    def _flush_serial(self, lidar):
        ser = getattr(lidar, '_serial', None)
        if not ser:
            return
        try:
            ser.reset_input_buffer()
            ser.reset_output_buffer()
        except Exception:
            pass

    def _disconnect(self):
        lidar = self._lidar
        self._lidar = None
        if lidar is None:
            return
        try:
            lidar.stop()
        except Exception:
            pass
        try:
            lidar.set_motor_pwm(0)
        except Exception:
            pass
        try:
            lidar.disconnect()
        except Exception:
            pass
        ser = getattr(lidar, '_serial', None)
        if ser:
            try:
                if ser.is_open:
                    ser.close()
            except Exception:
                pass

    def _reset_usb(self):
        """Software-reset the USB device on Linux to recover from hub errors."""
        if sys.platform != 'linux':
            return
        try:
            import subprocess
            result = subprocess.run(
                ['readlink', '-f', f'/sys/class/tty/{self.port.split("/")[-1]}/device/../..'],
                capture_output=True, text=True, timeout=5,
            )
            usb_path = result.stdout.strip()
            auth_file = f"{usb_path}/authorized"
            if os.path.exists(auth_file):
                subprocess.run(['sh', '-c', f'echo 0 > {auth_file}'], timeout=5)
                time.sleep(0.5)
                subprocess.run(['sh', '-c', f'echo 1 > {auth_file}'], timeout=5)
                time.sleep(1.0)
                print("  USB device reset")
        except Exception:
            pass

    def _reconnect(self, lidar):
        """Stop scan, flush, disconnect, reconnect, restart motor."""
        try:
            lidar.stop()
        except Exception:
            pass
        self._flush_serial(lidar)
        ser = getattr(lidar, '_serial', None)
        if ser:
            try:
                ser.timeout = 0.1
                while ser.read(4096):
                    pass
                ser.timeout = 3
            except Exception:
                pass
        try:
            lidar.disconnect()
        except Exception:
            pass
        self._reset_usb()
        time.sleep(1.0)
        lidar.connect(port=self.port, baudrate=self.baudrate, timeout=3)
        self._flush_serial(lidar)
        time.sleep(0.5)
        self._lidar = lidar
        lidar.set_motor_pwm(self.motor_pwm)
        time.sleep(1.0)

    def _run(self):
        if self.demo:
            self._run_demo()
            return
        try:
            from pyrplidar import PyRPlidar
        except ImportError as exc:
            with self._lock:
                self._error = f"Missing pyrplidar package: {exc}"
            return

        lidar = PyRPlidar()
        try:
            lidar.connect(port=self.port, baudrate=self.baudrate, timeout=3)
            self._flush_serial(lidar)
            time.sleep(0.2)
            self._lidar = lidar

            for _ in range(3):
                try:
                    info = lidar.get_info()
                    break
                except Exception:
                    self._flush_serial(lidar)
                    time.sleep(0.3)
            else:
                raise RuntimeError("Failed to sync with lidar after 3 attempts")
            health = lidar.get_health()
            with self._lock:
                self._connected = True
                self._error = None
            print(f"RPLIDAR connected on {self.port} @ {self.baudrate}")
            print(f"  info={info}  health={health}")

            lidar.set_motor_pwm(self.motor_pwm)
            print(f"  motor PWM: {self.motor_pwm}")
            time.sleep(1.0)

            express = not self.use_normal_scan
            scan_mode = None
            if express:
                if self.express_mode is not None:
                    scan_mode = self.express_mode
                else:
                    try:
                        scan_mode = lidar.get_scan_mode_typical()
                    except Exception:
                        scan_mode = 1
                mode_names = {0: "Standard", 1: "DenseBoost", 2: "UltraDense"}
                print(f"  scan mode: {scan_mode} ({mode_names.get(scan_mode, '?')})")
            else:
                print("  using NORMAL scan (fewer points, lower bandwidth)")

            while not self._stop.is_set():
                try:
                    self._scan_loop(lidar, express, scan_mode)
                except Exception as e:
                    if self._stop.is_set():
                        break
                    print(f"  {e}, reconnecting...")
                    try:
                        self._reconnect(lidar)
                        print("  reconnected, resuming scan...")
                    except Exception as e2:
                        print(f"  reconnect failed ({e2}), retrying in 3s...")
                        time.sleep(3.0)
        except Exception as exc:
            with self._lock:
                self._connected = False
                self._error = str(exc)
            print(f"RPLIDAR error: {exc}", file=sys.stderr)
            import traceback; traceback.print_exc()
        finally:
            self._disconnect()
            with self._lock:
                self._connected = False

    def _scan_loop(self, lidar, express, scan_mode):
        """Unified scan loop for both normal and express modes."""
        if express:
            scan_gen = lidar.start_scan_express(scan_mode)
        else:
            scan_gen = lidar.start_scan()

        buf = [None] * NUM_SLOTS
        scan_times = []
        prev_angle = -1.0
        update_count = 0
        false_revs = 0
        last_rev_time = 0.0

        for measurement in scan_gen():
            if self._stop.is_set():
                return

            angle = measurement.angle
            dist = measurement.distance
            quality = measurement.quality
            now = time.perf_counter()

            if 0 < dist < 30000:
                slot = int(angle * NUM_SLOTS / 360.0) % NUM_SLOTS
                buf[slot] = (round(angle, 2), int(dist), int(quality), now)
                update_count += 1

            # Detect revolution boundary
            is_new_rev = False
            if not express:
                is_new_rev = getattr(measurement, 'start_flag', False)
            elif prev_angle > 300 and angle < 60:
                is_new_rev = True

            if is_new_rev and last_rev_time > 0:
                rev_dt = now - last_rev_time
                rev_hz = 1.0 / rev_dt if rev_dt > 0 else 999

                if express and rev_hz > 60:
                    false_revs += 1
                    if false_revs >= 5:
                        raise RuntimeError(f"corrupt data ({rev_hz:.0f}Hz)")
                else:
                    false_revs = 0
                    scan_times.append(rev_dt)
                    if len(scan_times) > 20:
                        scan_times.pop(0)
                    self._scan_hz = 1.0 / (sum(scan_times) / len(scan_times))

            if is_new_rev:
                last_rev_time = now

            prev_angle = angle

            if update_count >= 360:
                update_count = 0
                cutoff = now - 0.5
                snapshot = [
                    {"angle": b[0], "dist_mm": b[1], "quality": b[2]}
                    for b in buf if b is not None and b[3] > cutoff
                ]
                with self._lock:
                    self._scan = snapshot

    def _run_demo(self):
        """Synthetic scan for GUI testing without hardware."""
        with self._lock:
            self._connected = True
            self._error = None
        t0 = time.perf_counter()
        phase = 0.0
        while not self._stop.is_set():
            phase += 0.08
            points = []
            for i in range(360):
                angle = float(i)
                base = 1200 + 400 * math.sin(math.radians(angle * 3 + phase * 40))
                wobble = 180 * math.sin(math.radians(angle * 8 + phase * 90))
                dist = max(200, int(base + wobble))
                quality = 40 + int(20 * abs(math.sin(math.radians(angle + phase * 30))))
                points.append({"angle": angle, "dist_mm": dist, "quality": quality})
            with self._lock:
                self._scan = points
                self._scan_hz = 10.0
            elapsed = time.perf_counter() - t0
            if elapsed < 0.1:
                time.sleep(0.1 - elapsed)
            t0 = time.perf_counter()


def main():
    parser = argparse.ArgumentParser(description="RPLIDAR S2 serial reader")
    parser.add_argument("--port", default=None, help="Serial port (e.g. COM3, /dev/ttyUSB0)")
    parser.add_argument("--model", default="s2", choices=sorted(MODEL_BAUD),
                        help="Lidar model for default baud rate")
    parser.add_argument("--baudrate", type=int, default=None,
                        help="Override serial baud rate")
    parser.add_argument("--list-ports", action="store_true",
                        help="List available serial ports and exit")
    parser.add_argument("--gpio", action="store_true",
                        help=f"Use Jetson UART GPIO pins ({JETSON_UART}) instead of USB")
    parser.add_argument("--motor-pwm", type=int, default=660,
                        help="Motor PWM (lower = slower spin, default 660)")
    parser.add_argument("--normal", action="store_true",
                        help="Use normal scan mode (fewer points, lower bandwidth)")
    parser.add_argument("--scan-mode", type=int, default=None, choices=[0, 1, 2],
                        help="Express scan mode: 0=Standard, 1=DenseBoost, 2=UltraDense")
    parser.add_argument("--demo", action="store_true",
                        help="Run without hardware (synthetic scan)")
    args = parser.parse_args()

    if args.list_ports:
        ports = list_serial_ports()
        if not ports:
            print("No serial ports found.")
        else:
            print("Available serial ports:")
            for p in ports:
                print(f"  {p}")
        return

    baud = args.baudrate or MODEL_BAUD[args.model]
    scan_type = MODEL_SCAN_TYPE[args.model]
    port = args.port
    if args.gpio:
        port = port or JETSON_UART
        print(f"GPIO mode: using UART {port}")
    elif not args.demo and not port:
        ports = list_serial_ports()
        if len(ports) == 1:
            port = ports[0]
            print(f"Auto-selected port: {port}")
        else:
            parser.error("Specify --port, --gpio, or use --demo. Run with --list-ports to see devices.")

    reader = LidarReader(port or "demo", baudrate=baud, scan_type=scan_type, demo=args.demo, motor_pwm=args.motor_pwm, use_normal_scan=args.normal, express_mode=args.scan_mode)
    reader.start()
    print("Streaming scans (Ctrl+C to stop)...")
    try:
        while True:
            snap = reader.get_scan()
            if snap["error"] and not snap["connected"]:
                print(f"Error: {snap['error']}")
                break
            dists = [p["dist_mm"] for p in snap["points"]]
            if dists:
                print(f"{snap['count']:4d} pts  {snap['scan_hz']:4.1f} Hz  "
                      f"range {min(dists)/1000:.2f}-{max(dists)/1000:.2f} m")
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        reader.stop()


if __name__ == "__main__":
    main()
