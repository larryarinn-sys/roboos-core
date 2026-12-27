"""
RoboOS 2.0 Edge Hardware Serial/USB & SafetyKernel Verification CLI
===================================================================
Tests `EdgeGPIODriver` over USB/Serial (falling back automatically to a mock
virtual serial port when no physical MCU is connected) and verifies that:
- Telemetry packets decode into valid SensorFrames
- Deadman heartbeat RTT is strictly under the threshold (default 100 ms)
- Layer 0 SafetyKernel clamps unsafe velocities prior to serial TX
- Emergency E-STOP dispatch + latch completes strictly under 100 ms
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.hardware_api import RobotManifest
from backend.hardware_drivers import EdgeGPIODriver, create_driver
from backend.safety_kernel import ActuatorCommand


class MockVirtualSerialPort:
    """In-memory virtual serial stream emulating an Arduino/ESP32 RoboOS firmware."""

    def __init__(self) -> None:
        self._rx_queue: List[bytes] = [
            (
                json.dumps(
                    {
                        "type": "telemetry",
                        "front": 2.45,
                        "left": 3.10,
                        "right": 2.80,
                        "rear": 4.00,
                        "battery": 96.0,
                        "position": {"x": 1.2, "y": 1.5, "heading": 0.0},
                    }
                )
                + "\n"
            ).encode("utf-8")
        ]
        self.tx_packets: List[Dict[str, Any]] = []
        self.closed: bool = False
        self.estop_latched_hw: bool = False

    def write(self, data: bytes) -> int:
        line = data.decode("utf-8", errors="ignore").strip()
        if line.startswith("{"):
            try:
                pkt = json.loads(line)
                self.tx_packets.append(pkt)
                ptype = pkt.get("type")
                if ptype == "heartbeat":
                    ack = json.dumps(
                        {"type": "heartbeat_ack", "seq": pkt.get("seq", 0), "ok": True}
                    )
                    self._rx_queue.append((ack + "\n").encode("utf-8"))
                elif ptype == "estop":
                    self.estop_latched_hw = True
                    ack = json.dumps(
                        {"type": "estop_ack", "ok": True, "ts_ns": time.monotonic_ns()}
                    )
                    self._rx_queue.append((ack + "\n").encode("utf-8"))
            except json.JSONDecodeError:
                pass
        return len(data)

    def readline(self) -> bytes:
        if self._rx_queue:
            return self._rx_queue.pop(0)
        return b""

    def close(self) -> None:
        self.closed = True


def run_hardware_test(
    port: str = "/dev/ttyUSB0",
    baudrate: int = 115200,
    manifest_path: Optional[Path] = None,
    max_latency_ms: float = 100.0,
    pings: int = 5,
    use_mock: bool = False,
) -> Dict[str, Any]:
    """Execute Serial/USB driver verification and return latency/safety diagnostics."""
    m_path = manifest_path or (ROOT_DIR / "manifests" / "dustbin_bot.yaml")
    manifest = RobotManifest.from_yaml(m_path)

    mode_used = "hardware_serial"
    serial_conn: Any = None
    fallback_reason: Optional[str] = None

    if use_mock:
        mode_used = "mock_virtual_serial"
        serial_conn = MockVirtualSerialPort()
    else:
        probe_driver = create_driver(
            "edge",
            manifest,
            port=port,
            baudrate=baudrate,
            heartbeat_timeout_ms=int(max(100.0, max_latency_ms)),
        )
        try:
            probe_driver.connect()
            driver = probe_driver
        except Exception as exc:
            try:
                probe_driver.safety_kernel.shutdown()
            except Exception:
                pass
            mode_used = "mock_virtual_serial"
            fallback_reason = f"{type(exc).__name__}: {exc}"
            serial_conn = MockVirtualSerialPort()

    if serial_conn is not None:
        driver = create_driver(
            "edge",
            manifest,
            port=port,
            baudrate=baudrate,
            serial_conn=serial_conn,
            heartbeat_timeout_ms=int(max(100.0, max_latency_ms)),
        )
        driver.connect()

    assert isinstance(driver, EdgeGPIODriver)

    try:
        sensor_frame = driver.read_sensor_frame()

        hb_latencies: List[float] = []
        for _ in range(max(1, int(pings))):
            hb_latencies.append(driver.ping_heartbeat())
        max_hb_ms = round(max(hb_latencies), 3)
        avg_hb_ms = round(sum(hb_latencies) / len(hb_latencies), 3)

        # Verify nominal command & Layer 0 overspeed clamping before serial TX
        safe_res = driver.apply_safe_command(
            ActuatorCommand(linear_speed_norm=0.4, turn_deg=5.0, led_color="green")
        )
        clamp_res = driver.apply_safe_command(
            ActuatorCommand(linear_speed_norm=99.0, turn_deg=0.0, led_color="cyan")
        )
        vel_clamped = clamp_res["allowed"] and (clamp_res["linear"] <= 1.0) and (
            "VEL_CLAMPED" in clamp_res["interventions"]
        )

        # Measure E-STOP latch + serial dispatch latency
        t0 = time.perf_counter()
        driver.emergency_stop("hardware_test E-STOP latency verification")
        estop_latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        post_estop = driver.apply_safe_command(
            ActuatorCommand(linear_speed_norm=0.5, turn_deg=0.0)
        )
        blocked_after_estop = (not post_estop["allowed"]) and driver.estop_triggered

        tx_types: List[str] = []
        if isinstance(driver.ser, MockVirtualSerialPort):
            tx_types = [str(p.get("type")) for p in driver.ser.tx_packets]

        passed = (
            max_hb_ms < max_latency_ms
            and estop_latency_ms < max_latency_ms
            and (avg_hb_ms + estop_latency_ms) < max_latency_ms
            and safe_res["allowed"]
            and vel_clamped
            and blocked_after_estop
            and ("estop" in tx_types if mode_used == "mock_virtual_serial" else True)
        )

        return {
            "passed": passed,
            "mode": mode_used,
            "port": port,
            "baudrate": baudrate,
            "fallback_reason": fallback_reason,
            "manifest_id": manifest.robot_id,
            "sensor_front_m": sensor_frame.get("distance_front"),
            "heartbeat_latencies_ms": hb_latencies,
            "heartbeat_avg_ms": avg_hb_ms,
            "heartbeat_max_ms": max_hb_ms,
            "estop_latency_ms": estop_latency_ms,
            "combined_latency_ms": round(avg_hb_ms + estop_latency_ms, 3),
            "max_allowed_ms": max_latency_ms,
            "safety_clamp_ok": vel_clamped,
            "estop_blocked_ok": blocked_after_estop,
            "tx_packet_count": len(tx_types) if tx_types else None,
        }
    finally:
        try:
            driver.disconnect()
        except Exception:
            pass
        try:
            driver.safety_kernel.shutdown()
        except Exception:
            pass


def _default_serial_port() -> str:
    env_port = os.getenv("ROBOOS_SERIAL_PORT", "").strip()
    if env_port:
        return env_port
    return "COM3" if os.name == "nt" else "/dev/ttyUSB0"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="RoboOS 2.0 EdgeGPIODriver Serial/USB & E-STOP Latency Verification"
    )
    parser.add_argument("--port", default=_default_serial_port(), help="Serial port path (e.g. COM3 or /dev/ttyUSB0)")
    parser.add_argument("--baudrate", type=int, default=int(os.getenv("ROBOOS_SERIAL_BAUD", "115200")), help="Serial baudrate")
    parser.add_argument("--manifest", type=Path, default=ROOT_DIR / "manifests" / "dustbin_bot.yaml", help="Path to robot manifest YAML")
    parser.add_argument("--max-latency-ms", type=float, default=100.0, help="Latency ceiling in ms for heartbeat and E-STOP")
    parser.add_argument("--pings", type=int, default=5, help="Number of heartbeat RTT probes")
    parser.add_argument("--mock", action="store_true", help="Force virtual mock serial port")
    args = parser.parse_args(argv)

    result = run_hardware_test(
        port=args.port,
        baudrate=args.baudrate,
        manifest_path=args.manifest,
        max_latency_ms=args.max_latency_ms,
        pings=args.pings,
        use_mock=args.mock,
    )

    print("============================================================")
    print("  RoboOS 2.0 — EdgeGPIODriver Hardware Verification")
    print("============================================================")
    print(f"Transport Mode     : {result['mode']} (port={result['port']}, baud={result['baudrate']})")
    if result["fallback_reason"]:
        print(f"Auto-Fallback Note : No board detected ({result['fallback_reason']}); using virtual mock serial port")
    print(f"Manifest           : {result['manifest_id']}")
    print(f"Front Sensor Read  : {result['sensor_front_m']} m")
    print(f"Heartbeat Avg/Max  : {result['heartbeat_avg_ms']} ms / {result['heartbeat_max_ms']} ms (limit < {result['max_allowed_ms']} ms)")
    print(f"E-STOP Latency     : {result['estop_latency_ms']} ms (limit < {result['max_allowed_ms']} ms)")
    print(f"Combined Latency   : {result['combined_latency_ms']} ms")
    print(f"SafetyKernel Clamp : {'PASS' if result['safety_clamp_ok'] else 'FAIL'}")
    print(f"Post E-STOP Block  : {'PASS' if result['estop_blocked_ok'] else 'FAIL'}")
    print(f"Overall Status     : {'PASS' if result['passed'] else 'FAIL'}")
    print("============================================================")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
