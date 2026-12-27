"""Phase 2 Tests: RobotManifest Standard, SafeRobotProxy, Capability Rejection, and 3 Drivers."""

from __future__ import annotations

import io
import json
import math
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.hardware_api import RobotManifest, SafeRobotProxy, discover_manifests
from backend.hardware_drivers import (
    EdgeGPIODriver,
    ROS2BridgeDriver,
    SimDriver,
    create_driver,
)
from backend.main import app
from backend.planner import Planner
from backend.safety_kernel import ActuatorCommand, SafetyKernel
from backend.simulator import RoomSimulator

MANIFESTS_DIR = Path(__file__).resolve().parent.parent / "manifests"


class _MockSerialStream:
    """In-memory mock serial stream supporting JSON heartbeat & telemetry lines."""

    def __init__(self, respond_to_heartbeat: bool = True, telemetry_line: Optional[bytes] = None) -> None:
        self.respond_to_heartbeat = respond_to_heartbeat
        self.written: list[dict] = []
        self._rx_queue: list[bytes] = []
        if telemetry_line:
            self._rx_queue.append(telemetry_line)

    def write(self, data: bytes) -> int:
        text = data.decode("utf-8").strip()
        if text:
            pkt = json.loads(text)
            self.written.append(pkt)
            if pkt.get("type") == "heartbeat" and self.respond_to_heartbeat:
                ack = json.dumps({"type": "heartbeat_ack", "seq": pkt["seq"], "ok": True}) + "\n"
                self._rx_queue.append(ack.encode("utf-8"))
        return len(data)

    def readline(self) -> bytes:
        if self._rx_queue:
            return self._rx_queue.pop(0)
        return b""

    def close(self) -> None:
        pass


class _MockROS2Publisher:
    def __init__(self, topic: str) -> None:
        self.topic = topic
        self.messages: list = []

    def publish(self, msg) -> None:
        self.messages.append(msg)


class _MockROS2Node:
    def __init__(self) -> None:
        self.publishers: dict[str, _MockROS2Publisher] = {}
        self.subscriptions: dict[str, callable] = {}

    def create_publisher(self, msg_type, topic: str, qos: int):
        pub = _MockROS2Publisher(topic)
        self.publishers[topic] = pub
        return pub

    def create_subscription(self, msg_type, topic: str, callback, qos: int):
        self.subscriptions[topic] = callback
        return callback


def test_manifest_loading_and_safety_sync():
    catalog = discover_manifests(MANIFESTS_DIR)
    assert set(catalog.keys()) >= {"dustbin_bot", "security_rover", "warehouse_amr"}

    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")
    rover = RobotManifest.from_yaml(MANIFESTS_DIR / "security_rover.yaml")
    amr = RobotManifest.from_yaml(MANIFESTS_DIR / "warehouse_amr.yaml")

    assert dustbin.kinematics_type == "differential_drive"
    assert "item_collection" in dustbin.capabilities
    assert "item_collection" not in rover.capabilities
    assert amr.kinematics_type == "mecanum"
    assert amr.safety_limits.max_linear_speed_mps == 1.60
    assert amr.safety_limits.min_obstacle_stop_m == 0.35

    # Swapping manifest on RoomSimulator updates SafetyKernel limits and radius
    sim = RoomSimulator(manifest=dustbin)
    assert sim.safety_kernel.limits.max_linear_speed_mps == 2.25
    assert sim.ROBOT_RADIUS == 0.28

    sim.apply_manifest(amr)
    assert sim.safety_kernel.limits.max_linear_speed_mps == 1.60
    assert sim.safety_kernel.limits.min_obstacle_stop_m == 0.35
    assert sim.ROBOT_RADIUS == 0.45

    # HTTP REST manifest listing & selection + upgraded export bundle (BUG-08)
    with TestClient(app) as client:
        r_list = client.get("/api/manifests")
        assert r_list.status_code == 200
        ids = {m["id"] for m in r_list.json()["manifests"]}
        assert {"dustbin_bot", "security_rover", "warehouse_amr"}.issubset(ids)

        r_sel = client.post("/api/manifests/select", json={"manifest_id": "warehouse_amr"})
        assert r_sel.status_code == 200
        assert r_sel.json()["manifest"]["robot_id"] == "warehouse-amr-v1"
        assert r_sel.json()["safety_status"]["limits"]["max_linear_speed_mps"] == 1.60

        r_bundle = client.get("/api/export-bundle")
        assert r_bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_bundle.content)) as zf:
            names = set(zf.namelist())
            assert {
                "control_loop.py",
                "deploy_runner.py",
                "hardware_api.py",
                "hardware_drivers.py",
                "safety_kernel.py",
                "robot_manifest.yaml",
            }.issubset(names)
            exported_manifest = zf.read("robot_manifest.yaml").decode("utf-8")
            assert "warehouse-amr-v1" in exported_manifest

        # Restore dustbin_bot for subsequent tests
        client.post("/api/manifests/select", json={"manifest_id": "dustbin_bot"})

        # HTTP /api/generate capability rejection against active dustbin_bot
        r_rej = client.post("/api/generate", json={"prompt": "Climb the stairs to the second floor", "provider": "local"})
        assert r_rej.status_code == 200
        assert r_rej.json()["accepted"] is False
        assert "stair_climbing" in r_rej.json()["missing_capabilities"]

        # WebSocket select_manifest action
        with client.websocket_connect("/ws") as ws:
            _ = json.loads(ws.receive_text())
            ws.send_text(json.dumps({"action": "select_manifest", "req_id": "m1", "manifest_id": "security_rover"}))
            rpc = json.loads(ws.receive_text())
            assert rpc["type"] == "rpc_result"
            assert rpc["data"]["ok"] is True
            assert rpc["data"]["manifest"]["robot_id"] == "security-rover-v1"
        client.post("/api/manifests/select", json={"manifest_id": "dustbin_bot"})


def test_planner_rejects_unsupported_capabilities():
    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")
    rover = RobotManifest.from_yaml(MANIFESTS_DIR / "security_rover.yaml")
    planner = Planner()

    res_stairs = planner.plan(
        "Climb the stairs to the second floor",
        provider="local",
        manifest=dustbin,
    )
    assert res_stairs["accepted"] is False
    assert "stair_climbing" in res_stairs["missing_capabilities"]

    res_fly = planner.plan(
        "Fly over the obstacles",
        provider="local",
        manifest=dustbin,
    )
    assert res_fly["accepted"] is False
    assert "aerial_flight" in res_fly["missing_capabilities"]

    # Security rover lacks item_collection
    res_sweep = planner.plan(
        "Sweep all trash",
        provider="local",
        manifest=rover,
    )
    assert res_sweep["accepted"] is False
    assert "item_collection" in res_sweep["missing_capabilities"]

    # Valid goal passes on dustbin_bot
    res_ok = planner.plan(
        "Sweep all trash then return to dock",
        provider="local",
        manifest=dustbin,
    )
    assert res_ok["accepted"] is True
    assert res_ok["missing_capabilities"] == []


def test_safe_robot_proxy_hides_internals():
    proxy = SafeRobotProxy()
    assert hasattr(proxy, "_sim") is False
    assert hasattr(proxy, "__dict__") is False

    proxy.move_forward(5.0)
    cmd = proxy.flush_command()
    assert cmd.linear_speed_norm == 5.0

    kernel = SafetyKernel()
    decision = kernel.filter_command(cmd, {"distance_front": 4.0, "battery": 90.0})
    assert decision.allowed is True
    assert decision.safe_command.linear_speed_norm <= 1.0
    assert any(i.code == "VEL_CLAMPED" for i in decision.interventions)

    # NaN coordinate passed to navigate_to is safely flagged for Layer 0 rejection
    proxy.navigate_to(float("nan"), 1.0)
    nan_cmd = proxy.flush_command()
    nan_decision = kernel.filter_command(nan_cmd, {"distance_front": 4.0, "battery": 90.0})
    assert nan_decision.allowed is False
    assert any(i.code == "NAN_REJECTED" for i in nan_decision.interventions)


def test_drivers_factory_and_mock_serial_heartbeat():
    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")

    # 1. SimDriver runs 50 ticks cleanly
    sim_driver = create_driver("sim", dustbin)
    assert isinstance(sim_driver, SimDriver)
    sim_driver.connect()
    start_x = sim_driver.read_sensor_frame()["position"]["x"]
    for _ in range(50):
        frame = sim_driver.read_sensor_frame()
        assert "distance_front" in frame
        out = sim_driver.apply_safe_command(ActuatorCommand(linear_speed_norm=0.4, turn_deg=0.0))
        assert out["allowed"] is True
    end_x = sim_driver.read_sensor_frame()["position"]["x"]
    assert end_x > start_x
    assert sim_driver.ping_heartbeat() < 100.0
    sim_driver.disconnect()

    # 2. EdgeGPIODriver JSON heartbeat + timeout E-STOP
    ok_serial = _MockSerialStream(
        respond_to_heartbeat=True,
        telemetry_line=(json.dumps({"front": 1.8, "left": 2.4, "right": 2.1, "rear": 3.0, "battery": 88.0}) + "\n").encode("utf-8"),
    )
    edge_driver = create_driver(
        "edge",
        dustbin,
        serial_conn=ok_serial,
        heartbeat_timeout_ms=40,
    )
    assert isinstance(edge_driver, EdgeGPIODriver)
    edge_driver.connect()
    frame = edge_driver.read_sensor_frame()
    assert frame["distance_front"] == 1.8
    assert frame["battery"] == 88.0

    latency_ms = edge_driver.ping_heartbeat()
    assert latency_ms < 100.0
    assert any(pkt.get("type") == "heartbeat" for pkt in ok_serial.written)
    assert edge_driver.estop_triggered is False

    edge_driver.apply_safe_command(ActuatorCommand(linear_speed_norm=0.6, turn_deg=5.0, led_color="green"))
    assert any(pkt.get("type") == "cmd" for pkt in ok_serial.written)

    # Simulate silent / timed-out MCU
    silent_serial = _MockSerialStream(respond_to_heartbeat=False)
    timeout_driver = create_driver(
        "serial",
        dustbin,
        serial_conn=silent_serial,
        heartbeat_timeout_ms=25,
    )
    timeout_driver.connect()
    time.sleep(0.04)
    timeout_driver.ping_heartbeat()
    assert timeout_driver.estop_triggered is True
    assert any(pkt.get("type") == "estop" for pkt in silent_serial.written)

    # 3. ROS2BridgeDriver decodes 0..2pi LaserScan & Odometry
    mock_node = _MockROS2Node()
    ros_driver = create_driver("ros2", dustbin, node=mock_node)
    assert isinstance(ros_driver, ROS2BridgeDriver)
    assert "/scan" in mock_node.subscriptions
    assert "/odom" in mock_node.subscriptions
    assert "/cmd_vel" in mock_node.publishers

    # Build 360-ray 0..2pi LaserScan where front=1.25m, left(+90/45)=2.5m, rear=0.9m, right(-45)=3.1m
    num_rays = 360
    ranges = [4.5] * num_rays
    ranges[0] = 1.25       # 0 deg (front)
    ranges[45] = 2.10      # +45 deg (left)
    ranges[180] = 0.90     # 180 deg (rear)
    ranges[315] = 3.10     # 315 deg -> -45 deg (right)
    scan_msg = SimpleNamespace(
        angle_min=0.0,
        angle_increment=(2.0 * math.pi) / num_rays,
        range_min=0.05,
        range_max=6.0,
        ranges=ranges,
    )
    mock_node.subscriptions["/scan"](scan_msg)

    # Yaw = 90 deg -> quaternion z = sin(45 deg), w = cos(45 deg)
    odom_msg = SimpleNamespace(
        pose=SimpleNamespace(
            pose=SimpleNamespace(
                position=SimpleNamespace(x=2.5, y=4.0, z=0.0),
                orientation=SimpleNamespace(x=0.0, y=0.0, z=math.sin(math.pi / 4.0), w=math.cos(math.pi / 4.0)),
            )
        )
    )
    mock_node.subscriptions["/odom"](odom_msg)

    ros_frame = ros_driver.read_sensor_frame()
    assert len(ros_frame["lidar_scan"]) == 360
    assert ros_frame["distance_front"] == 1.25
    assert ros_frame["distance_left"] == 2.10
    assert ros_frame["distance_right"] == 3.10
    assert ros_frame["distance_rear"] == 0.90
    assert ros_frame["position"]["x"] == 2.5
    assert ros_frame["position"]["y"] == 4.0
    assert abs(ros_frame["position"]["heading"] - 90.0) < 0.2

    res_cmd = ros_driver.apply_safe_command(ActuatorCommand(linear_speed_norm=0.5, turn_deg=10.0))
    assert res_cmd["allowed"] is True
    assert len(mock_node.publishers["/cmd_vel"].messages) >= 1
