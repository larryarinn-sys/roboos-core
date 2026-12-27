"""
RoboOS `.roboskill` Package Manager & Permission Registry
========================================================
Manages versioned `.roboskill` behavior packages under `skills/<skill-id>/`:
- Scans & validates `skill.yaml` + `behavior_tree.json` + optional AST hooks
- Verifies compatibility against active `RobotManifest` (kinematics, capabilities, sensors, actuators)
- Enforces explicit per-skill permission grants (`navigation`, `intake`, `camera`, `gripper`, `audio`, `network`)
- Enforces tighten-only `safety_overrides` (skills can never loosen `RobotManifest` limits)
- Supports `.roboskill` ZIP import/export roundtrips and BT-to-skill packaging
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .behavior_tree import validate_bt_doc
from .hardware_api import RobotManifest
from .safety_kernel import SafetyLimits
from .sandbox import compile_sandboxed_script, validate_ast

SKILL_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ALLOWED_PERMISSIONS = {"navigation", "intake", "camera", "gripper", "audio", "network"}
MAX_FILE_SIZE = 2 * 1024 * 1024     # 2 MB per archive member (VULN-8)
MAX_TOTAL_SIZE = 10 * 1024 * 1024   # 10 MB total uncompressed size (VULN-8)
MAX_FILE_COUNT = 200


@dataclass
class SkillManifest:
    id: str
    name: str
    version: str
    author: str
    description: str
    tags: List[str]
    required_kinematics: List[str]
    required_capabilities: List[str]
    required_sensors: List[str]
    required_actuators: List[str]
    permissions: List[str]
    safety_overrides: Dict[str, float] = field(default_factory=dict)
    behavior_tree_file: str = "behavior_tree.json"
    script_hook_file: Optional[str] = None

    @classmethod
    def from_yaml(cls, path: Path) -> "SkillManifest":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid skill.yaml in {path}: expected mapping")

        req = raw.get("requirements") or {}
        entry = raw.get("entrypoint") or {}
        overrides_raw = raw.get("safety_overrides") or {}
        overrides: Dict[str, float] = {}
        for k, v in overrides_raw.items():
            overrides[str(k)] = float(v)

        skill_id = str(raw.get("id") or Path(path).parent.name)
        return cls(
            id=skill_id,
            name=str(raw.get("name") or skill_id),
            version=str(raw.get("version") or "1.0.0"),
            author=str(raw.get("author") or "roboos-core"),
            description=str(raw.get("description") or ""),
            tags=[str(t) for t in (raw.get("tags") or [])],
            required_kinematics=[str(k) for k in (req.get("kinematics") or [])],
            required_capabilities=[str(c) for c in (req.get("capabilities") or [])],
            required_sensors=[str(s) for s in (req.get("sensors") or [])],
            required_actuators=[str(a) for a in (req.get("actuators") or [])],
            permissions=[str(p) for p in (raw.get("permissions") or [])],
            safety_overrides=overrides,
            behavior_tree_file=str(entry.get("behavior_tree") or "behavior_tree.json"),
            script_hook_file=entry.get("script_hook"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": "2.0",
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "author": self.author,
            "description": self.description,
            "tags": list(self.tags),
            "requirements": {
                "kinematics": list(self.required_kinematics),
                "capabilities": list(self.required_capabilities),
                "sensors": list(self.required_sensors),
                "actuators": list(self.required_actuators),
            },
            "permissions": list(self.permissions),
            "safety_overrides": dict(self.safety_overrides),
            "entrypoint": {
                "behavior_tree": self.behavior_tree_file,
                "script_hook": self.script_hook_file,
            },
        }


@dataclass
class SkillVerificationResult:
    valid: bool
    compatible: bool
    missing_capabilities: List[str] = field(default_factory=list)
    missing_permissions: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def clamp_safety_overrides(
    manifest_limits: SafetyLimits,
    skill_overrides: Optional[Dict[str, float]],
) -> Dict[str, float]:
    """
    Enforce tighten-only semantics on skill safety_overrides:
    - Upper speed/turn/timeout limits can only decrease (min)
    - Minimum obstacle/geofence/battery floors can only increase (max)
    """
    if not skill_overrides:
        return {}

    upper_bounds = {
        "max_linear_speed_mps": manifest_limits.max_linear_speed_mps,
        "max_reverse_speed_mps": manifest_limits.max_reverse_speed_mps,
        "max_angular_speed_deg_s": manifest_limits.max_angular_speed_deg_s,
        "max_turn_per_tick_deg": manifest_limits.max_turn_per_tick_deg,
        "watchdog_timeout_ms": float(manifest_limits.watchdog_timeout_ms),
    }
    lower_floors = {
        "min_obstacle_stop_m": manifest_limits.min_obstacle_stop_m,
        "critical_battery_dock_pct": manifest_limits.critical_battery_dock_pct,
        "geofence_margin_m": manifest_limits.geofence_margin_m,
    }

    clamped: Dict[str, float] = {}
    for key, raw in skill_overrides.items():
        val = float(raw)
        if math.isnan(val) or math.isinf(val):
            continue
        if key in upper_bounds:
            clamped[key] = min(upper_bounds[key], max(0.0, val))
        elif key in lower_floors:
            clamped[key] = max(lower_floors[key], val)
    return clamped


class SkillRegistry:
    """Manages versioned .roboskill packages, compatibility checks, and permission grants."""

    def __init__(self, skills_dir: Path) -> None:
        self.skills_dir = Path(skills_dir)
        self._skills: Dict[str, SkillManifest] = {}
        self._skill_dirs: Dict[str, Path] = {}
        self._granted_permissions: Dict[str, set[str]] = {}
        self.scan()

    def _resolve_id(self, skill_id: str) -> str:
        if skill_id in self._skills:
            return skill_id
        alt = skill_id.replace("_", "-")
        if alt in self._skills:
            return alt
        alt2 = skill_id.replace("-", "_")
        if alt2 in self._skills:
            return alt2
        raise KeyError(f"Unknown skill '{skill_id}'")

    def scan(self) -> List[SkillManifest]:
        """Discover all valid skill directories under `self.skills_dir`."""
        self._skills.clear()
        self._skill_dirs.clear()
        if not self.skills_dir.exists():
            return []

        found: List[SkillManifest] = []
        for entry in sorted(self.skills_dir.iterdir()):
            if not entry.is_dir():
                continue
            yaml_path = entry / "skill.yaml"
            if not yaml_path.exists():
                continue
            skill = SkillManifest.from_yaml(yaml_path)
            self._skills[skill.id] = skill
            self._skill_dirs[skill.id] = entry
            found.append(skill)
        return found

    def list_skills(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for skill in self._skills.values():
            granted = sorted(self._granted_permissions.get(skill.id, set()))
            out.append(
                {
                    **skill.to_dict(),
                    "granted_permissions": granted,
                    "missing_permissions": [p for p in skill.permissions if p not in granted],
                }
            )
        return out

    def get_skill(
        self,
        skill_id: str,
        manifest: Optional[RobotManifest] = None,
        enforce_permissions: bool = False,
    ) -> Tuple[SkillManifest, Dict[str, Any], Optional[str]]:
        canonical = self._resolve_id(skill_id)
        skill = self._skills[canonical]
        skill_dir = self._skill_dirs[canonical]

        if enforce_permissions or manifest is not None:
            granted = self._granted_permissions.get(canonical, set())
            missing = [p for p in skill.permissions if p not in granted]
            if missing:
                raise PermissionError(
                    f"Skill '{canonical}' requires ungranted permissions: {', '.join(missing)}. "
                    f"Grant via grant_permissions() after explicit operator approval."
                )

        if manifest is not None:
            ver = self.verify_skill(canonical, manifest)
            if not ver.compatible:
                raise ValueError(
                    f"Skill '{canonical}' incompatible with manifest '{manifest.robot_id}': {'; '.join(ver.errors)}"
                )
            if not ver.valid:
                raise ValueError(
                    f"Skill '{canonical}' failed verification: {'; '.join(ver.errors)}"
                )

        bt_path = (skill_dir / skill.behavior_tree_file).resolve()
        if not bt_path.is_relative_to(skill_dir.resolve()) or not bt_path.exists():
            raise FileNotFoundError(
                f"Behavior tree file '{skill.behavior_tree_file}' missing for skill '{canonical}'"
            )
        bt_doc = json.loads(bt_path.read_text(encoding="utf-8"))

        script_code: Optional[str] = None
        if skill.script_hook_file:
            hook_path = (skill_dir / skill.script_hook_file).resolve()
            if not hook_path.is_relative_to(skill_dir.resolve()) or not hook_path.exists():
                raise FileNotFoundError(
                    f"Script hook '{skill.script_hook_file}' missing for skill '{canonical}'"
                )
            script_code = hook_path.read_text(encoding="utf-8")

        return skill, bt_doc, script_code

    def get_executable_skill(
        self, skill_id: str, manifest: RobotManifest
    ) -> Tuple[SkillManifest, Dict[str, Any], Optional[str]]:
        """Retrieve a skill only after enforcing permissions, manifest compatibility, and AST/BT validity."""
        return self.get_skill(skill_id, manifest=manifest, enforce_permissions=True)

    def get_granted_permissions(self, skill_id: str) -> set[str]:
        canonical = self._resolve_id(skill_id)
        return set(self._granted_permissions.get(canonical, set()))

    def grant_permissions(self, skill_id: str, permissions: List[str]) -> None:
        canonical = self._resolve_id(skill_id)
        clean_perms = [str(p) for p in permissions]
        unknown = set(clean_perms) - _ALLOWED_PERMISSIONS
        if unknown:
            raise ValueError(f"Unknown permissions: {sorted(unknown)}")
        current = self._granted_permissions.setdefault(canonical, set())
        for perm in clean_perms:
            current.add(perm)

    def revoke_permissions(self, skill_id: str) -> None:
        canonical = self._resolve_id(skill_id)
        self._granted_permissions.pop(canonical, None)

    def resolve_effective_overrides(
        self, skill_id: str, manifest: RobotManifest
    ) -> Dict[str, float]:
        canonical = self._resolve_id(skill_id)
        skill = self._skills[canonical]
        return clamp_safety_overrides(manifest.safety_limits, skill.safety_overrides)

    def verify_skill(
        self,
        skill_id: str,
        manifest: RobotManifest,
        granted_permissions: Optional[set[str]] = None,
    ) -> SkillVerificationResult:
        errors: List[str] = []
        try:
            skill, bt_doc, script_code = self.get_skill(skill_id)
        except Exception as exc:
            return SkillVerificationResult(
                valid=False,
                compatible=False,
                errors=[str(exc)],
            )

        compatible = True
        missing_caps = manifest.missing_capabilities(skill.required_capabilities)
        if missing_caps:
            compatible = False
            errors.append(
                f"Manifest '{manifest.robot_id}' lacks required capabilities: {', '.join(missing_caps)}"
            )

        if (
            skill.required_kinematics
            and manifest.kinematics_type not in skill.required_kinematics
        ):
            compatible = False
            errors.append(
                f"Kinematics '{manifest.kinematics_type}' not in supported {skill.required_kinematics}"
            )

        avail_sensors = {str(s.get("type", "")) for s in manifest.sensors}
        missing_sensors = [s for s in skill.required_sensors if s not in avail_sensors]
        if missing_sensors:
            compatible = False
            errors.append(f"Manifest lacks required sensors: {', '.join(missing_sensors)}")

        avail_actuators = {str(a.get("type", "")) for a in manifest.actuators}
        missing_actuators = [a for a in skill.required_actuators if a not in avail_actuators]
        if missing_actuators:
            compatible = False
            errors.append(f"Manifest lacks required actuators: {', '.join(missing_actuators)}")

        bt_ok, bt_errs = validate_bt_doc(bt_doc)
        if not bt_ok:
            errors.extend(bt_errs)

        if script_code is not None:
            ast_res = validate_ast(script_code)
            if not ast_res.valid and ast_res.error:
                errors.append(ast_res.error)

        # Reject non-finite/negative safety overrides; loosening overrides are strictly clamped on run
        for k, v in skill.safety_overrides.items():
            if math.isnan(v) or math.isinf(v) or v < 0:
                errors.append(f"Invalid safety_override '{k}={v}'")

        unknown_perms = set(skill.permissions) - _ALLOWED_PERMISSIONS
        if unknown_perms:
            errors.append(f"Unknown permission(s) declared in skill.yaml: {sorted(unknown_perms)}")

        effective_granted = (
            granted_permissions
            if granted_permissions is not None
            else self._granted_permissions.get(skill.id, set())
        )
        missing_perms = [p for p in skill.permissions if p not in effective_granted]
        if missing_perms:
            errors.append(f"Missing required permissions: {', '.join(missing_perms)}")

        valid = compatible and bt_ok and (not unknown_perms) and (len(missing_perms) == 0) and (
            script_code is None or validate_ast(script_code).valid
        ) and not any(
            k for k, v in skill.safety_overrides.items() if math.isnan(v) or math.isinf(v) or v < 0
        )

        return SkillVerificationResult(
            valid=valid,
            compatible=compatible,
            missing_capabilities=missing_caps,
            missing_permissions=missing_perms,
            errors=errors,
        )

    def install_package(self, archive_bytes: bytes, overwrite: bool = False) -> SkillManifest:
        """Install a zipped `.roboskill` archive after safety, zip-bomb & schema verification."""
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
            members = [m for m in zf.infolist() if not m.is_dir()]
            if not members:
                raise ValueError("Empty .roboskill archive")
            if len(members) > MAX_FILE_COUNT:
                raise ValueError(
                    f"Too many files in archive ({len(members)} > {MAX_FILE_COUNT})."
                )

            total_declared = 0
            raw_names: List[Tuple[zipfile.ZipInfo, Path]] = []
            for m in members:
                # Reject symlinks inside zip archives
                if (m.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError(f"Symlink entries are blocked in archive: {m.filename}")
                if m.file_size > MAX_FILE_SIZE:
                    raise ValueError(
                        f"Archive member '{m.filename}' exceeds per-file size limit ({m.file_size} > {MAX_FILE_SIZE} bytes)."
                    )
                total_declared += m.file_size
                if total_declared > MAX_TOTAL_SIZE:
                    raise ValueError(
                        f"Archive uncompressed size exceeds total limit ({total_declared} > {MAX_TOTAL_SIZE} bytes)."
                    )
                p = Path(m.filename)
                if p.is_absolute() or ".." in p.parts or (p.drive != ""):
                    raise ValueError(f"Unsafe path in archive: {m.filename}")
                raw_names.append((m, p))

            top_parts = {p.parts[0] for _, p in raw_names}
            strip_prefix = len(top_parts) == 1 and all(len(p.parts) >= 2 for _, p in raw_names)

            files_map: Dict[str, bytes] = {}
            total_actual = 0
            for m, p in raw_names:
                with zf.open(m, "r") as fh:
                    data = fh.read(MAX_FILE_SIZE + 1)
                if len(data) > MAX_FILE_SIZE:
                    raise ValueError(
                        f"Archive member '{m.filename}' exceeded per-file size limit ({MAX_FILE_SIZE} bytes)."
                    )
                total_actual += len(data)
                if total_actual > MAX_TOTAL_SIZE:
                    raise ValueError(
                        f"Archive decompressed size exceeded total limit ({MAX_TOTAL_SIZE} bytes)."
                    )
                rel = Path(*p.parts[1:]) if strip_prefix else p
                files_map[rel.as_posix()] = data

        if "skill.yaml" not in files_map:
            raise ValueError("Archive missing 'skill.yaml'")

        skill_raw = yaml.safe_load(files_map["skill.yaml"].decode("utf-8"))
        if not isinstance(skill_raw, dict):
            raise ValueError("Invalid 'skill.yaml' structure")

        skill_id = str(skill_raw.get("id") or "").strip()
        if not SKILL_ID_PATTERN.match(skill_id):
            raise ValueError(f"Invalid skill id '{skill_id}'")

        declared_perms = [str(p) for p in (skill_raw.get("permissions") or [])]
        unknown_perms = set(declared_perms) - _ALLOWED_PERMISSIONS
        if unknown_perms:
            raise ValueError(f"Unknown permission(s) in skill.yaml: {sorted(unknown_perms)}")

        entry = skill_raw.get("entrypoint") or {}
        bt_rel = str(entry.get("behavior_tree") or "behavior_tree.json")
        if bt_rel not in files_map:
            raise ValueError(f"Archive missing behavior tree '{bt_rel}'")

        bt_doc = json.loads(files_map[bt_rel].decode("utf-8"))
        bt_ok, bt_errs = validate_bt_doc(bt_doc)
        if not bt_ok:
            raise ValueError(f"Invalid Behavior Tree in package: {'; '.join(bt_errs)}")

        hook_rel = entry.get("script_hook")
        if hook_rel:
            if hook_rel not in files_map:
                raise ValueError(f"Archive missing script hook '{hook_rel}'")
            hook_code = files_map[hook_rel].decode("utf-8")
            ast_res = validate_ast(hook_code)
            if not ast_res.valid:
                raise ValueError(f"Unsafe script hook: {ast_res.error}")
            fn, val = compile_sandboxed_script(hook_code)
            if fn is None or not val.valid:
                raise ValueError(f"Unsafe script hook failed sandbox compile: {val.error}")

        dest_dir = self.skills_dir / skill_id
        if dest_dir.exists() and not overwrite:
            raise FileExistsError(f"Skill '{skill_id}' is already installed")

        dest_dir.mkdir(parents=True, exist_ok=True)
        for rel_posix, data in files_map.items():
            out_path = (dest_dir / rel_posix).resolve()
            if not out_path.is_relative_to(dest_dir.resolve()):
                raise ValueError(f"Unsafe relative output path '{rel_posix}'")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(data)

        self.scan()
        return self._skills[skill_id]

    def export_package(self, skill_id: str) -> bytes:
        """Package a skill directory into a `.roboskill` ZIP archive."""
        canonical = self._resolve_id(skill_id)
        skill_dir = self._skill_dirs[canonical]

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for file_path in sorted(skill_dir.rglob("*")):
                if file_path.is_file():
                    rel = file_path.relative_to(skill_dir).as_posix()
                    zf.write(file_path, arcname=rel)
        buf.seek(0)
        return buf.read()

    def create_skill_from_bt(
        self,
        skill_id: str,
        name: str,
        description: str,
        bt_doc: Dict[str, Any],
        permissions: List[str],
        version: str = "1.0.0",
        author: str = "roboos-user",
        tags: Optional[List[str]] = None,
        safety_overrides: Optional[Dict[str, float]] = None,
    ) -> SkillManifest:
        """Create and register a new unpacked `.roboskill` package from a BT document."""
        clean_id = skill_id.strip().lower().replace("_", "-")
        if not SKILL_ID_PATTERN.match(clean_id):
            raise ValueError(f"Invalid skill_id '{skill_id}'")

        bt_ok, bt_errs = validate_bt_doc(bt_doc)
        if not bt_ok:
            raise ValueError(f"Invalid Behavior Tree: {'; '.join(bt_errs)}")

        skill_dir = self.skills_dir / clean_id
        (skill_dir / "tests").mkdir(parents=True, exist_ok=True)

        req_caps = list(bt_doc.get("required_capabilities") or ["planar_navigation"])
        manifest = SkillManifest(
            id=clean_id,
            name=name.strip() or clean_id,
            version=version,
            author=author,
            description=description.strip(),
            tags=list(tags or ["custom"]),
            required_kinematics=["differential_drive", "mecanum"],
            required_capabilities=req_caps,
            required_sensors=["lidar_2d"],
            required_actuators=["drive_base"],
            permissions=[str(p) for p in permissions],
            safety_overrides=dict(safety_overrides or {}),
            behavior_tree_file="behavior_tree.json",
            script_hook_file=None,
        )

        (skill_dir / "skill.yaml").write_text(
            yaml.safe_dump(manifest.to_dict(), sort_keys=False), encoding="utf-8"
        )
        (skill_dir / "behavior_tree.json").write_text(
            json.dumps(bt_doc, indent=2) + "\n", encoding="utf-8"
        )
        (skill_dir / "tests" / "test_skill.json").write_text(
            json.dumps(
                {
                    "skill_id": clean_id,
                    "map_id": "studio_lab",
                    "ticks": 80,
                    "assert_no_error": True,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        self.scan()
        return self._skills[clean_id]
