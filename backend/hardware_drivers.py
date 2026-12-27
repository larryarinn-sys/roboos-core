"""
RoboOS Real & Simulated Hardware Driver Adapters
================================================
Implements the unified `HardwareDriver` contract behind Layer 0 `SafetyKernel`:
1. `SimDriver`         — Wraps `RoomSimulator` with manifest-synced safety limits
2. `ROS2BridgeDriver`  — ROS 2 (`/cmd_vel`, `/scan` angle-decoded, `/odom` pose)
3. `EdgeGPIODriver`    — Arduino/ESP32 Serial JSON heartbeat protocol & Raspberry Pi GPIO

Factory:
    `create_driver(driver_type, manifest, **kwargs) -> HardwareDriver`

Legacy HAL adapters (`ArduinoSerial*`, `RaspberryPi*`, `ROS2*`, `create_hal_pair`)
are preserved and upgraded (**BUG-04**) for backward compatibility.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional, Tuple

from .hardware_api import HardwareDriver, RobotHAL, RobotManifest, SensorHAL
from .safety_kernel import ActuatorCommand, SafetyDecision, SafetyKernel


# =============================================================================
# Duck-typed ROS 2 message stand-ins when rclpy/std messages are not installed
# =============================================================================

class _FallbackVector3:
    def __init__(self) -> None:
        self.x = 0.0
        self.y = 0.0
        self.z = 0.0


class _FallbackTwist:
    def __init__(self) -> None:
        self.linear = _FallbackVector3()
        self.angular = _FallbackVector3()


class _FallbackLaserScan:
    pass


class _FallbackOdometry:
    pass


def _decode_ros2_laserscan(msg: Any, default_max: float = 5.5) -> Tuple[List[Dict[str, float]], float, float, float, float]:
    """Decode sensor_msgs/LaserScan using `angle_min` and `angle_increment` (BUG-04)."""
    ranges = getattr(msg, "ranges", None) or []
    n = len(ranges)
    if n == 0:
        return [], default_max, default_max, default_max, default_max

    angle_min = float(getattr(msg, "angle_min", 0.0))
    angle_inc = float(getattr(msg, "angle_increment", 0.0))
    if angle_inc == 0.0 and n > 1:
        angle_inc = (2.0 * math.pi) / float(n)

    range_min = float(getattr(msg, "range_min", 0.02))
    range_max = float(getattr(msg, "range_max", default_max))
    if math.isnan(range_max) or math.isinf(range_max) or range_max <= 0.0:
        range_max = default_max

    scan: List[Dict[str, float]] = []
    front = range_max
    left = range_max
    right = range_max
    rear = range_max

    for idx, raw_r in enumerate(ranges):
        angle_rad = angle_min + idx * angle_inc
        # Normalize to [-180, 180) deg relative to robot heading (0 deg = ahead)
        angle_deg = (math.degrees(angle_rad) + 180.0) % 360.0 - 180.0
        r = float(raw_r)
        valid_r = (
            r
            if (not math.isnan(r) and not math.isinf(r) and range_min < r < range_max)
            else range_max
        )
        scan.append({"angle": round(angle_deg, 2), "distance": round(valid_r, 3)})

        if -22.5 <= angle_deg <= 22.5:
            front = min(front, valid_r)
        elif 22.5 < angle_deg <= 67.5:
            left = min(left, valid_r)
        elif -67.5 <= angle_deg < -22.5:
            right = min(right, valid_r)
        elif abs(angle_deg) >= 157.5:
            rear = min(rear, valid_r)

    return scan, round(front, 3), round(left, 3), round(right, 3), round(rear, 3)


def _decode_ros2_odom(msg: Any) -> Dict[str, float]:
    """Decode nav_msgs/Odometry pose (x, y, yaw_deg)."""
    pose_container = getattr(msg, "pose", None)
    pose = getattr(pose_container, "pose", pose_container)
    pos = getattr(pose, "position", None)
    ori = getattr(pose, "orientation", None)

    px = float(getattr(pos, "x", 0.0)) if pos is not None else 0.0
    py = float(getattr(pos, "y", 0.0)) if pos is not None else 0.0

    if ori is not None:
        ox = float(getattr(ori, "x", 0.0))
        oy = float(getattr(ori, "y", 0.0))
        oz = float(getattr(ori, "z", 0.0))
        ow = float(getattr(ori, "w", 1.0))
        siny_cosp = 2.0 * (ow * oz + ox * oy)
        cosy_cosp = 1.0 - 2.0 * (oy * oy + oz * oz)
        yaw_deg = math.degrees(math.atan2(siny_cosp, cosy_cosp)) % 360.0
    else:
        yaw_deg = 0.0

    return {"x": round(px, 3), "y": round(py, 3), "heading": round(yaw_deg, 2)}


# =============================================================================
# UNIFIED HARDWARE DRIVERS (Phase 2)
# =============================================================================

class SimDriver(HardwareDriver):
    """Simulated driver backed by `RoomSimulator` and Layer 0 `SafetyKernel`."""

    def __init__(
        self,
        manifest: RobotManifest,
        sim: Optional[Any] = None,
        map_id: str = "studio_lab",
    ) -> None:
        from .simulator import RoomSimulator

        self.manifest = manifest
        self.sim = sim if sim is not None else RoomSimulator(
            map_id=map_id, safety_limits=manifest.safety_limits
        )
        self.sim.apply_manifest(manifest)
        self._connected = False

    @property
    def driver_name(self) -> str:
        return "sim"

    def connect(self) -> None:
        self._connected = True
        self.sim.safety_kernel.heartbeat()

    def disconnect(self) -> None:
        self._connected = False

    def read_sensor_frame(self) -> Dict[str, Any]:
        return self.sim.get_sensor_frame()

    def apply_safe_command(self, cmd: ActuatorCommand) -> Dict[str, Any]:
        if not self._connected:
            self.connect()
        if self.sim.auto_heartbeat and not self.sim.safety_kernel.estop_active:
            self.sim.safety_kernel.heartbeat()

        sensor_frame = self.sim.get_sensor_frame()
        decision: SafetyDecision = self.sim.safety_kernel.filter_command(cmd, sensor_frame)
        safe_cmd = decision.safe_command

        dt = 1.0 / self.sim.BASE_HZ
        self.sim.tick_count += 1

        if decision.allowed and not self.sim.safety_kernel.estop_active:
            self.sim.robot_heading = (self.sim.robot_heading + safe_cmd.turn_deg) % 360.0
            spd = safe_cmd.linear_speed_norm
            if abs(spd) > 1e-4:
                rad = math.radians(self.sim.robot_heading)
                nx = self.sim.robot_x + math.cos(rad) * spd * self.sim.MAX_LINEAR_SPEED * dt
                ny = self.sim.robot_y + math.sin(rad) * spd * self.sim.MAX_LINEAR_SPEED * dt
                nx, ny, _ = self.sim._resolve_collisions(nx, ny)
                self.sim.robot_x = nx
                self.sim.robot_y = ny
                self.sim.linear_vel_mps = round(spd * self.sim.MAX_LINEAR_SPEED, 2)
                if not self.sim.is_docked:
                    self.sim.battery = max(0.0, self.sim.battery - 0.028 * abs(spd))
            else:
                self.sim.linear_vel_mps = 0.0
                if not self.sim.is_docked:
                    self.sim.battery = max(0.0, self.sim.battery - 0.004)

            if safe_cmd.collect_item:
                self.sim.try_collect_nearest_trash()
            if safe_cmd.led_color:
                self.sim.led_color = safe_cmd.led_color
            if safe_cmd.speech:
                self.sim.set_speech(safe_cmd.speech)
            self.sim._update_dock_charging()
            self.sim._update_sensors()
        else:
            self.sim.linear_vel_mps = 0.0
            self.sim.led_color = "red"
            self.sim._update_sensors()

        return {
            "allowed": decision.allowed,
            "safe_command": safe_cmd,
            "interventions": [i.code for i in decision.interventions],
            "tick": self.sim.tick_count,
        }

    def emergency_stop(self) -> None:
        self.sim.emergency_stop("SimDriver E-STOP")

    def ping_heartbeat(self) -> float:
        t0 = time.perf_counter()
        self.sim.safety_kernel.heartbeat()
        return round((time.perf_counter() - t0) * 1000.0, 3)


class ROS2BridgeDriver(HardwareDriver):
    """
    ROS 2 (`rclpy`) bridge driver with proper `angle_min`/`angle_increment`
    `LaserScan` decoding, `/odom` pose tracking, and `/cmd_vel` Twist publishing.
    """

    def __init__(
        self,
        manifest: RobotManifest,
        node: Any = None,
        safety_kernel: Optional[SafetyKernel] = None,
        control_hz: float = 20.0,
    ) -> None:
        self.manifest = manifest
        self.node = node
        self.safety_kernel = safety_kernel or SafetyKernel(
            limits=manifest.safety_limits, control_hz=control_hz
        )
        self.control_hz = max(1.0, float(control_hz))
        self._connected = False

        self._Twist: Any = _FallbackTwist
        self._cmd_pub: Any = None
        self._scan_sub: Any = None
        self._odom_sub: Any = None

        self._tick = 0
        self._front = 5.5
        self._left = 5.5
        self._right = 5.5
        self._rear = 5.5
        self._scan: List[Dict[str, float]] = []
        self._position: Dict[str, float] = {"x": 0.0, "y": 0.0, "heading": 0.0}
        self._battery = 100.0

        if self.node is not None:
            self.connect()

    @property
    def driver_name(self) -> str:
        return "ros2"

    def connect(self) -> None:
        if self._connected:
            return
        try:
            from geometry_msgs.msg import Twist  # type: ignore
            from nav_msgs.msg import Odometry  # type: ignore
            from sensor_msgs.msg import LaserScan  # type: ignore
        except ImportError:
            Twist = _FallbackTwist
            LaserScan = _FallbackLaserScan
            Odometry = _FallbackOdometry

        self._Twist = Twist
        if self.node is None:
            import rclpy  # type: ignore
            if not rclpy.ok():
                rclpy.init()
            self.node = rclpy.create_node("roboos_bridge")

        self._cmd_pub = self.node.create_publisher(Twist, "/cmd_vel", 10)
        self._scan_sub = self.node.create_subscription(LaserScan, "/scan", self._on_scan, 10)
        self._odom_sub = self.node.create_subscription(Odometry, "/odom", self._on_odom, 10)
        self._connected = True
        self.safety_kernel.heartbeat()

    def disconnect(self) -> None:
        if self._connected and self._cmd_pub is not None:
            self._publish_twist(0.0, 0.0)
        self._connected = False

    def _on_scan(self, msg: Any) -> None:
        scan, front, left, right, rear = _decode_ros2_laserscan(msg)
        if scan:
            self._scan = scan
            self._front = front
            self._left = left
            self._right = right
            self._rear = rear

    def _on_odom(self, msg: Any) -> None:
        self._position = _decode_ros2_odom(msg)

    def _publish_twist(self, linear_x: float, angular_z: float) -> None:
        if self._cmd_pub is None:
            return
        msg = self._Twist()
        msg.linear.x = float(linear_x)
        msg.angular.z = float(angular_z)
        self._cmd_pub.publish(msg)

    def read_sensor_frame(self) -> Dict[str, Any]:
        self._tick += 1
        return {
            "tick": self._tick,
            "elapsed": round(self._tick / self.control_hz, 2),
            "distance_front": self._front,
            "distance_left": self._left,
            "distance_right": self._right,
            "distance_rear": self._rear,
            "lidar_scan": list(self._scan),
            "position": dict(self._position),
            "battery": self._battery,
            "bin_capacity": 0.0,
            "charging_dock": {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False},
            "room_bounds": {"width": 10.0, "height": 7.0},
            "user_in_restricted": False,
        }

    def apply_safe_command(self, cmd: ActuatorCommand) -> Dict[str, Any]:
        if not self._connected:
            self.connect()
        frame = self.read_sensor_frame()
        decision = self.safety_kernel.filter_command(cmd, frame)
        safe_cmd = decision.safe_command

        if not decision.allowed or self.safety_kernel.estop_active:
            self._publish_twist(0.0, 0.0)
            return {
                "allowed": False,
                "linear_x": 0.0,
                "angular_z": 0.0,
                "interventions": [i.code for i in decision.interventions],
            }

        lin_mps = safe_cmd.linear_speed_norm * self.manifest.safety_limits.max_linear_speed_mps
        # Positive RoboOS turn_deg is CW; ROS REP-103 angular.z positive is CCW
        ang_rad_s = -math.radians(safe_cmd.turn_deg) * self.control_hz
        self._publish_twist(lin_mps, ang_rad_s)
        return {
            "allowed": True,
            "linear_x": round(lin_mps, 3),
            "angular_z": round(ang_rad_s, 3),
            "interventions": [i.code for i in decision.interventions],
        }

    def emergency_stop(self) -> None:
        self.safety_kernel.trigger_estop("ROS2BridgeDriver E-STOP")
        self._publish_twist(0.0, 0.0)

    def ping_heartbeat(self) -> float:
        t0 = time.perf_counter()
        self.safety_kernel.heartbeat()
        return round((time.perf_counter() - t0) * 1000.0, 3)


class EdgeGPIODriver(HardwareDriver):
    """
    Edge microcontroller & Raspberry Pi driver supporting:
    - Serial JSON packet protocol over USB/UART (`Arduino` / `ESP32`)
      with explicit heartbeat pings & automatic E-STOP on timeout
    - Optional `gpiozero` motor/ultrasonic backend on Raspberry Pi
    """

    def __init__(
        self,
        manifest: RobotManifest,
        port: str = "/dev/ttyUSB0",
        baudrate: int = 115200,
        serial_conn: Any = None,
        mode: str = "serial",
        safety_kernel: Optional[SafetyKernel] = None,
        heartbeat_timeout_ms: Optional[int] = None,
        left_pins: Tuple[int, int] = (17, 18),
        right_pins: Tuple[int, int] = (22, 23),
        intake_pin: int = 24,
    ) -> None:
        self.manifest = manifest
        self.port = port
        self.baudrate = baudrate
        self.ser = serial_conn
        self.mode = mode.lower().strip()
        self.safety_kernel = safety_kernel or SafetyKernel(limits=manifest.safety_limits)
        self._heartbeat_timeout_ms = int(
            heartbeat_timeout_ms or manifest.safety_limits.watchdog_timeout_ms
        )
        self._left_pins = left_pins
        self._right_pins = right_pins
        self._intake_pin = intake_pin

        self._connected = False
        self._chassis: Any = None
        self._intake: Any = None
        self._hb_seq = 0
        self._last_ack_ns = time.monotonic_ns()
        self._estop_triggered = False

        self._tick = 0
        self._front = 5.0
        self._left = 5.0
        self._right = 5.0
        self._rear = 5.0
        self._battery = 100.0
        self._position = {"x": 0.0, "y": 0.0, "heading": 0.0}
        self._lidar_scan: List[Dict[str, float]] = []

    @property
    def driver_name(self) -> str:
        return "edge_gpio"

    @property
    def estop_triggered(self) -> bool:
        return self._estop_triggered or self.safety_kernel.estop_active

    def connect(self) -> None:
        if self.mode == "rpi" and self.ser is None:
            from gpiozero import OutputDevice, Robot  # type: ignore
            self._chassis = Robot(left=self._left_pins, right=self._right_pins)
            self._intake = OutputDevice(self._intake_pin)
        elif self.ser is None:
            import serial  # type: ignore
            self.ser = serial.Serial(self.port, self.baudrate, timeout=0.05)

        self._connected = True
        self._estop_triggered = False
        self._last_ack_ns = time.monotonic_ns()
        self.safety_kernel.heartbeat()

    def disconnect(self) -> None:
        if self._connected:
            try:
                if self.ser is not None:
                    self._write_json({"type": "cmd", "linear": 0.0, "turn_deg": 0.0, "collect": False, "ts_ns": time.monotonic_ns()})
                if self._chassis is not None:
                    self._chassis.stop()
            except Exception:
                pass
        if self.ser is not None and hasattr(self.ser, "close"):
            try:
                self.ser.close()
            except Exception:
                pass
        self._connected = False

    def _write_json(self, payload: Dict[str, Any]) -> None:
        if self.ser is None:
            return
        raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.ser.write(raw)

    def _read_json_line(self) -> Optional[Dict[str, Any]]:
        if self.ser is None:
            return None
        raw = self.ser.readline()
        if not raw:
            return None
        text = raw.decode("utf-8", errors="ignore").strip() if isinstance(raw, (bytes, bytearray)) else str(raw).strip()
        if not text:
            return None
        if text.startswith("{"):
            try:
                obj = json.loads(text)
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
        if text.startswith("SENS:"):
            parts = text[5:].split(",")
            if len(parts) >= 5:
                try:
                    return {
                        "type": "telemetry",
                        "front": float(parts[0]),
                        "left": float(parts[1]),
                        "right": float(parts[2]),
                        "rear": float(parts[3]),
                        "battery": float(parts[4]),
                    }
                except ValueError:
                    return None
        return None

    def _ingest_telemetry(self, msg: Dict[str, Any]) -> None:
        if "front" in msg:
            self._front = float(msg["front"])
        if "left" in msg:
            self._left = float(msg["left"])
        if "right" in msg:
            self._right = float(msg["right"])
        if "rear" in msg:
            self._rear = float(msg["rear"])
        if "battery" in msg:
            self._battery = float(msg["battery"])
        if isinstance(msg.get("position"), dict):
            self._position = {
                "x": float(msg["position"].get("x", 0.0)),
                "y": float(msg["position"].get("y", 0.0)),
                "heading": float(msg["position"].get("heading", 0.0)),
            }
        if isinstance(msg.get("lidar_scan"), list):
            self._lidar_scan = list(msg["lidar_scan"])

    def read_sensor_frame(self) -> Dict[str, Any]:
        if not self._connected and self.ser is not None:
            self.connect()
        msg = self._read_json_line()
        if msg is not None:
            self._ingest_telemetry(msg)
        self._tick += 1
        scan = self._lidar_scan or [
            {"angle": -45.0, "distance": self._left},
            {"angle": 0.0, "distance": self._front},
            {"angle": 45.0, "distance": self._right},
        ]
        return {
            "tick": self._tick,
            "elapsed": round(self._tick / 20.0, 2),
            "distance_front": self._front,
            "distance_left": self._left,
            "distance_right": self._right,
            "distance_rear": self._rear,
            "lidar_scan": scan,
            "position": dict(self._position),
            "battery": self._battery,
            "bin_capacity": 0.0,
            "charging_dock": {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False},
            "room_bounds": {"width": 10.0, "height": 7.0},
            "user_in_restricted": False,
        }

    def apply_safe_command(self, cmd: ActuatorCommand) -> Dict[str, Any]:
        if not self._connected:
            self.connect()
        if self.ser is not None:
            ack_age_ms = (time.monotonic_ns() - self._last_ack_ns) / 1_000_000.0
            if ack_age_ms > float(self._heartbeat_timeout_ms):
                self.emergency_stop(
                    f"Hardware deadman heartbeat expired ({ack_age_ms:.1f}ms > {self._heartbeat_timeout_ms}ms)"
                )
        frame = self.read_sensor_frame()
        decision = self.safety_kernel.filter_command(cmd, frame)
        safe_cmd = decision.safe_command

        if not decision.allowed or self.safety_kernel.estop_active:
            if self.safety_kernel.estop_active and not self._estop_triggered:
                self.emergency_stop("SafetyKernel E-STOP active")
            return {
                "allowed": False,
                "interventions": [i.code for i in decision.interventions],
            }

        if self.ser is not None:
            self._write_json(
                {
                    "type": "cmd",
                    "linear": round(safe_cmd.linear_speed_norm, 4),
                    "turn_deg": round(safe_cmd.turn_deg, 2),
                    "collect": bool(safe_cmd.collect_item),
                    "led": safe_cmd.led_color,
                    "ts_ns": safe_cmd.timestamp_ns or time.monotonic_ns(),
                }
            )
        elif self._chassis is not None:
            spd = safe_cmd.linear_speed_norm
            if abs(safe_cmd.turn_deg) > 1.0 and abs(spd) < 0.05:
                if safe_cmd.turn_deg > 0:
                    self._chassis.right(min(1.0, abs(safe_cmd.turn_deg) / 90.0))
                else:
                    self._chassis.left(min(1.0, abs(safe_cmd.turn_deg) / 90.0))
            elif spd >= 0:
                self._chassis.forward(min(1.0, spd))
            else:
                self._chassis.backward(min(1.0, -spd))
            if self._intake is not None:
                if safe_cmd.collect_item:
                    self._intake.on()
                else:
                    self._intake.off()

        return {
            "allowed": True,
            "linear": safe_cmd.linear_speed_norm,
            "turn_deg": safe_cmd.turn_deg,
            "interventions": [i.code for i in decision.interventions],
        }

    def emergency_stop(self, reason: str = "EdgeGPIODriver E-STOP") -> None:
        self._estop_triggered = True
        self.safety_kernel.trigger_estop(reason)
        if self.ser is not None:
            try:
                self._write_json(
                    {"type": "estop", "reason": reason, "ts_ns": time.monotonic_ns()}
                )
            except Exception:
                pass
        if self._chassis is not None:
            try:
                self._chassis.stop()
            except Exception:
                pass
        if self._intake is not None:
            try:
                self._intake.off()
            except Exception:
                pass

    def ping_heartbeat(self) -> float:
        """Send JSON heartbeat packet, measure RTT, and trigger E-STOP on timeout."""
        if not self._connected and self.ser is not None:
            self.connect()

        self._hb_seq += 1
        t_start = time.perf_counter()
        t_ns = time.monotonic_ns()

        if self.ser is None:
            self.safety_kernel.heartbeat()
            return round((time.perf_counter() - t_start) * 1000.0, 3)

        self._write_json({"type": "heartbeat", "seq": self._hb_seq, "ts_ns": t_ns})
        reply = self._read_json_line()
        rtt_ms = (time.perf_counter() - t_start) * 1000.0
        age_ms = (time.monotonic_ns() - self._last_ack_ns) / 1_000_000.0

        is_ack = (
            isinstance(reply, dict)
            and (
                reply.get("type") in ("heartbeat_ack", "pong", "ack")
                or reply.get("ack") is True
                or reply.get("ok") is True
            )
        )

        if is_ack and rtt_ms <= float(self._heartbeat_timeout_ms):
            self._last_ack_ns = time.monotonic_ns()
            self.safety_kernel.heartbeat()
            return round(rtt_ms, 3)

        # Timed out waiting for MCU ack or RTT exceeded watchdog threshold
        observed_ms = max(rtt_ms, age_ms)
        if observed_ms > float(self._heartbeat_timeout_ms) or reply is None:
            if observed_ms > float(self._heartbeat_timeout_ms) or (
                isinstance(reply, dict) and reply.get("type") == "timeout"
            ):
                self.emergency_stop(
                    f"Serial heartbeat timeout ({observed_ms:.1f}ms > {self._heartbeat_timeout_ms}ms)"
                )
        return round(observed_ms, 3)


def create_driver(
    driver_type: str,
    manifest: RobotManifest,
    **kwargs: Any,
) -> HardwareDriver:
    """Factory creating `SimDriver`, `ROS2BridgeDriver`, or `EdgeGPIODriver`."""
    key = driver_type.lower().strip()
    if key in ("sim", "simulator"):
        return SimDriver(manifest=manifest, **kwargs)
    if key in ("ros2", "ros2_bridge", "ros"):
        return ROS2BridgeDriver(manifest=manifest, **kwargs)
    if key in ("edge", "edge_gpio", "serial", "arduino", "esp32", "rpi", "raspberry_pi"):
        if key in ("rpi", "raspberry_pi"):
            kwargs.setdefault("mode", "rpi")
        return EdgeGPIODriver(manifest=manifest, **kwargs)
    raise ValueError(
        f"Unknown driver_type '{driver_type}'. Expected 'sim', 'ros2', or 'edge'."
    )


# =============================================================================
# LEGACY HAL ADAPTERS (Backward Compatibility + BUG-04 Fixes)
# =============================================================================

class ArduinoSerialRobotHAL(RobotHAL):
    """Sends lightweight actuator packets over USB serial (115200 baud)."""

    def __init__(self, port: str = "/dev/ttyUSB0", baudrate: int = 115200) -> None:
        import serial  # type: ignore
        self.ser = serial.Serial(port, baudrate, timeout=0.05)

    def _send(self, cmd: str) -> None:
        self.ser.write(f"{cmd}\n".encode("utf-8"))

    def move_forward(self, speed: float = 0.6) -> None:
        self._send(f"VEL:{max(-1.0, min(1.0, speed)):.3f}")

    def turn(self, degrees: float) -> None:
        self._send(f"TURN:{max(-180.0, min(180.0, degrees)):.1f}")

    def stop(self) -> None:
        self._send("STOP")

    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        self._send(f"GOTO:{x:.2f},{y:.2f},{speed:.2f}")

    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        self.move_toward(x, y, speed)

    def collect_item(self) -> bool:
        self._send("COLLECT")
        line = self.ser.readline().decode("utf-8", errors="ignore").strip()
        return line == "COLLECT_OK"

    def set_led(self, color: str) -> None:
        self._send(f"LED:{color.upper()}")

    def say(self, text: str) -> None:
        print(f"[ARDUINO ROBOT] {text}")

    def log(self, message: str) -> None:
        print(f"[ARDUINO LOG] {message}")


class ArduinoSerialSensorHAL(SensorHAL):
    """Reads JSON or CSV telemetry frames streamed by the microcontroller."""

    def __init__(self, ser: Any) -> None:
        self.ser = ser
        self._tick = 0
        self._front = 5.0
        self._left = 5.0
        self._right = 5.0
        self._rear = 5.0
        self._battery = 100.0

    def poll_frame(self) -> None:
        line = self.ser.readline().decode("utf-8", errors="ignore").strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                self._front = float(data.get("front", self._front))
                self._left = float(data.get("left", self._left))
                self._right = float(data.get("right", self._right))
                self._rear = float(data.get("rear", self._rear))
                self._battery = float(data.get("battery", self._battery))
            except Exception:
                pass
        elif line.startswith("SENS:"):
            parts = line[5:].split(",")
            if len(parts) >= 5:
                self._front, self._left, self._right, self._rear, self._battery = [
                    float(p) for p in parts[:5]
                ]
        self._tick += 1

    def get_distance_front(self) -> float: return self._front
    def get_distance_left(self) -> float: return self._left
    def get_distance_right(self) -> float: return self._right
    def get_distance_rear(self) -> float: return self._rear
    def get_lidar_scan(self) -> List[Dict[str, float]]:
        return [
            {"angle": -45.0, "distance": self._left},
            {"angle": 0.0, "distance": self._front},
            {"angle": 45.0, "distance": self._right},
        ]
    def get_nearest_user(self) -> Optional[Dict[str, float]]: return None
    def get_nearest_trash(self) -> Optional[Dict[str, Any]]: return None
    def get_all_trash(self) -> List[Dict[str, Any]]: return []
    def get_charging_dock(self) -> Dict[str, Any]:
        return {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False}
    def get_battery(self) -> float: return self._battery
    def get_bin_capacity(self) -> float: return 0.0
    def get_position(self) -> Dict[str, float]: return {"x": 0.0, "y": 0.0, "heading": 0.0}
    def get_room_bounds(self) -> Dict[str, float]: return {"width": 10.0, "height": 7.0}
    def get_restricted_zone(self) -> Dict[str, float]: return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}
    def is_user_in_restricted_zone(self) -> bool: return False
    def get_tick(self) -> int: return self._tick
    def get_elapsed_time(self) -> float: return self._tick / 20.0


class RaspberryPiRobotHAL(RobotHAL):
    """Controls a differential-drive chassis via `gpiozero.Robot`."""

    def __init__(self, left_pins: Tuple[int, int] = (17, 18), right_pins: Tuple[int, int] = (22, 23), intake_pin: int = 24) -> None:
        from gpiozero import OutputDevice, Robot  # type: ignore
        self.chassis = Robot(left=left_pins, right=right_pins)
        self.intake = OutputDevice(intake_pin)

    def move_forward(self, speed: float = 0.6) -> None:
        s = max(-1.0, min(1.0, speed))
        if s >= 0:
            self.chassis.forward(s)
        else:
            self.chassis.backward(-s)

    def turn(self, degrees: float) -> None:
        if degrees >= 0:
            self.chassis.right(min(1.0, abs(degrees) / 90.0))
        else:
            self.chassis.left(min(1.0, abs(degrees) / 90.0))

    def stop(self) -> None:
        self.chassis.stop()

    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        self.move_forward(speed)

    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        self.move_toward(x, y, speed)

    def collect_item(self) -> bool:
        self.intake.on()
        return True

    def set_led(self, color: str) -> None:
        pass

    def say(self, text: str) -> None:
        print(f"[RPI SAY] {text}")

    def log(self, message: str) -> None:
        print(f"[RPI LOG] {message}")


class RaspberryPiSensorHAL(SensorHAL):
    """Reads HC-SR04 ultrasonic sensors via `gpiozero.DistanceSensor`."""

    def __init__(self, front_echo: int = 5, front_trig: int = 6) -> None:
        from gpiozero import DistanceSensor  # type: ignore
        self.front_sonar = DistanceSensor(echo=front_echo, trigger=front_trig, max_distance=4.0)
        self._tick = 0

    def get_distance_front(self) -> float: return round(self.front_sonar.distance, 3)
    def get_distance_left(self) -> float: return 2.5
    def get_distance_right(self) -> float: return 2.5
    def get_distance_rear(self) -> float: return 2.5
    def get_lidar_scan(self) -> List[Dict[str, float]]:
        return [{"angle": 0.0, "distance": self.get_distance_front()}]
    def get_nearest_user(self) -> Optional[Dict[str, float]]: return None
    def get_nearest_trash(self) -> Optional[Dict[str, Any]]: return None
    def get_all_trash(self) -> List[Dict[str, Any]]: return []
    def get_charging_dock(self) -> Dict[str, Any]:
        return {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False}
    def get_battery(self) -> float: return 100.0
    def get_bin_capacity(self) -> float: return 0.0
    def get_position(self) -> Dict[str, float]: return {"x": 0.0, "y": 0.0, "heading": 0.0}
    def get_room_bounds(self) -> Dict[str, float]: return {"width": 10.0, "height": 7.0}
    def get_restricted_zone(self) -> Dict[str, float]: return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}
    def is_user_in_restricted_zone(self) -> bool: return False
    def get_tick(self) -> int:
        self._tick += 1
        return self._tick
    def get_elapsed_time(self) -> float: return self._tick / 20.0


class ROS2RobotHAL(RobotHAL):
    """Publishes `geometry_msgs/Twist` messages to `/cmd_vel` inside ROS 2."""

    def __init__(self, node: Any) -> None:
        try:
            from geometry_msgs.msg import Twist  # type: ignore
        except ImportError:
            Twist = _FallbackTwist
        self.node = node
        self.Twist = Twist
        self.cmd_pub = node.create_publisher(Twist, "/cmd_vel", 10)

    def _publish_twist(self, linear_x: float, angular_z: float) -> None:
        msg = self.Twist()
        msg.linear.x = float(linear_x)
        msg.angular.z = float(angular_z)
        self.cmd_pub.publish(msg)

    def move_forward(self, speed: float = 0.6) -> None:
        self._publish_twist(linear_x=max(-1.0, min(1.0, speed)) * 0.8, angular_z=0.0)

    def turn(self, degrees: float) -> None:
        rad_per_sec = math.radians(degrees) * 2.0
        self._publish_twist(linear_x=0.0, angular_z=-rad_per_sec)

    def stop(self) -> None:
        self._publish_twist(0.0, 0.0)

    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        self.move_forward(speed)

    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        self.move_toward(x, y, speed)

    def collect_item(self) -> bool:
        return True

    def set_led(self, color: str) -> None:
        pass

    def say(self, text: str) -> None:
        self.node.get_logger().info(f"[RoboOS SAY] {text}")

    def log(self, message: str) -> None:
        self.node.get_logger().info(message)


class ROS2SensorHAL(SensorHAL):
    """Subscribes to `/scan` (`LaserScan`) and `/odom` (`Odometry`) (BUG-04 fixed)."""

    def __init__(self, node: Any) -> None:
        try:
            from nav_msgs.msg import Odometry  # type: ignore
            from sensor_msgs.msg import LaserScan  # type: ignore
        except ImportError:
            LaserScan = _FallbackLaserScan
            Odometry = _FallbackOdometry

        self.node = node
        self._front = 5.0
        self._left = 5.0
        self._right = 5.0
        self._rear = 5.0
        self._scan: List[Dict[str, float]] = []
        self._position: Dict[str, float] = {"x": 0.0, "y": 0.0, "heading": 0.0}
        self._tick = 0
        node.create_subscription(LaserScan, "/scan", self._on_scan, 10)
        node.create_subscription(Odometry, "/odom", self._on_odom, 10)

    def _on_scan(self, msg: Any) -> None:
        scan, front, left, right, rear = _decode_ros2_laserscan(msg)
        if scan:
            self._scan = scan
            self._front = front
            self._left = left
            self._right = right
            self._rear = rear

    def _on_odom(self, msg: Any) -> None:
        self._position = _decode_ros2_odom(msg)

    def get_distance_front(self) -> float: return self._front
    def get_distance_left(self) -> float: return self._left
    def get_distance_right(self) -> float: return self._right
    def get_distance_rear(self) -> float: return self._rear
    def get_lidar_scan(self) -> List[Dict[str, float]]: return list(self._scan)
    def get_nearest_user(self) -> Optional[Dict[str, float]]: return None
    def get_nearest_trash(self) -> Optional[Dict[str, Any]]: return None
    def get_all_trash(self) -> List[Dict[str, Any]]: return []
    def get_charging_dock(self) -> Dict[str, Any]:
        return {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False}
    def get_battery(self) -> float: return 100.0
    def get_bin_capacity(self) -> float: return 0.0
    def get_position(self) -> Dict[str, float]: return dict(self._position)
    def get_room_bounds(self) -> Dict[str, float]: return {"width": 10.0, "height": 7.0}
    def get_restricted_zone(self) -> Dict[str, float]: return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}
    def is_user_in_restricted_zone(self) -> bool: return False
    def get_tick(self) -> int:
        self._tick += 1
        return self._tick
    def get_elapsed_time(self) -> float: return self._tick / 20.0


def create_hal_pair(driver: str = "arduino", **kwargs: Any) -> Tuple[RobotHAL, SensorHAL]:
    """Legacy HAL pair factory preserved for backward compatibility (BUG-04)."""
    key = driver.lower().strip()
    if key in ("arduino", "serial"):
        robot = ArduinoSerialRobotHAL(**kwargs)
        return robot, ArduinoSerialSensorHAL(robot.ser)
    if key in ("rpi", "raspberry_pi"):
        return RaspberryPiRobotHAL(**kwargs), RaspberryPiSensorHAL()
    if key in ("ros2", "ros"):
        node = kwargs["node"]
        return ROS2RobotHAL(node), ROS2SensorHAL(node)
    raise ValueError(f"Unknown legacy driver '{driver}'")
