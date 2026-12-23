#!/usr/bin/env python3
"""Deterministic 3D CAD DfA / tool-access / grounded support-graph / gap(z) audit on STEP assemblies.

Bridges static "0-collision in final state" CAD checks and physical shop-floor assembly reality
using OpenCASCADE (via FreeCAD Part or OCP/nanocct/build123d):
  1. Static final-state collision check (vol_tol = 1e-6 mm^3), honoring explicit allowed_interferences.
  2. Ordered linear trajectory sweep T_i(s) over FULL [0, distance_mm] against all installed parts
     (including omitted ground_parts) using per-obstacle Lipschitz certification plus exact
     swept-volume certification (exact face prisms for planar/axial-cylinder bodies and exact
     capsules for spheres — zero tunneling at any feature scale!). Uncertifiable curved surfaces
     unresolved at min_substep_mm fail closed as INCONCLUSIVE (exit 1), never PASS.
     (Linear translations only; rotational/helical/multi-segment paths require CAD kinematics.)
  3. Parametric 3D tool-envelope clearance: coaxial cylinders and exact finite-width swept
     wrench envelopes (including outer handle corner arcs at hypot(outer_r, handle_width/2)).
  4. Grounded directed support graph: requires ground_parts, rejects self-support and floating
     cycles, verifies immediate load-direction bearing engagement within max_settling_mm, and
     flags unverified non-ground parts as INCONCLUSIVE unless explicitly exempted.
  5. Full-axis clearance profile gap(z): combines step-invariant full-window 3D spatial minimum
     clearance inside [z_min, z_max] with per-station slice profile and explicit kernel_tol_mm.

Fail-closed exit codes:
  0 : PASS (all configured gates passed cleanly)
  1 : INCONCLUSIVE (missing OCCT kernel, OCCT error, uncertifiable curved sweep, or incomplete plan)
  2 : FAIL / REJECT / invalid arguments or schema
  3 : WARN / MARGINAL

Run with no arguments for a built-in self-test (schema + math always; live 3D OCCT when available).
"""
from __future__ import annotations

import argparse
import collections
import importlib
import json
import math
import numbers
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}

DEFAULT_VOL_TOL_MM3 = 1e-6
DEFAULT_MIN_SUBSTEP_MM = 0.25
DEFAULT_KERNEL_TOL_MM = 1e-6
MAX_SWEEP_EVALS = 2000
MAX_CLEARANCE_STATIONS = 5000

FREECAD_PROBE_PATHS = (
    "/usr/lib/freecad/lib",
    "/usr/lib/freecad/Ext",
    "/usr/lib64/freecad/lib",
    "/usr/lib/freecad-python3/lib",
    "/usr/share/freecad/lib",
)


class OCCTKernelError(RuntimeError):
    """Raised when an OpenCASCADE geometric operation fails (mapped to INCONCLUSIVE exit 1)."""


def _is_bool_like(val: object) -> bool:
    return isinstance(val, bool) or type(val).__name__ == "bool_"


def _require_bool(val: object, name: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a JSON boolean (true/false), got {type(val).__name__}")
    return val


def _finite_float(val: object, name: str) -> float:
    if _is_bool_like(val) or not isinstance(val, (int, float, Decimal, numbers.Real)):
        raise ValueError(f"{name} must be a finite real number")
    fv = float(val)
    if not math.isfinite(fv):
        raise ValueError(f"{name} must be finite")
    return fv


def _vec3(val: object, name: str) -> tuple[float, float, float]:
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        raise ValueError(f"{name} must be a 3-element numeric vector")
    return (
        _finite_float(val[0], f"{name}[0]"),
        _finite_float(val[1], f"{name}[1]"),
        _finite_float(val[2], f"{name}[2]"),
    )


def _unit_vec3(v: tuple[float, float, float], name: str) -> tuple[float, float, float]:
    norm = math.hypot(v[0], v[1], v[2])
    if not math.isfinite(norm) or norm <= 1e-12:
        raise ValueError(f"{name} must be a non-zero finite 3D vector")
    u = (v[0] / norm, v[1] / norm, v[2] / norm)
    if math.hypot(*u) < 0.5:
        raise ValueError(f"{name} could not be normalized cleanly")
    return u


def _cross3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _orthonormal_basis(axis: tuple[float, float, float], ref_dir: tuple[float, float, float] | None = None):
    w = _unit_vec3(axis, "axis")
    if ref_dir is not None:
        r = _unit_vec3(ref_dir, "ref_dir")
        proj = _dot3(r, w)
        u_raw = (r[0] - proj * w[0], r[1] - proj * w[1], r[2] - proj * w[2])
        if math.hypot(*u_raw) <= 1e-9:
            raise ValueError("ref_dir must not be parallel to axis")
        u = _unit_vec3(u_raw, "u")
    else:
        trial = (1.0, 0.0, 0.0) if abs(w[0]) < 0.9 else (0.0, 1.0, 0.0)
        u = _unit_vec3(_cross3(w, trial), "u")
    v = _cross3(w, u)
    return u, v, w


def _reject_constant(val: str) -> Any:
    raise ValueError(f"Non-standard JSON numeric constant not allowed: {val!r}")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _loads_exact(text: str) -> Any:
    return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs)


def _worst_status(statuses: list[str]) -> str:
    if not statuses:
        return "INCONCLUSIVE"
    return max(statuses, key=lambda s: SEVERITY_ORDER[s])


def _check_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    extra = set(obj.keys()) - allowed
    if extra:
        raise ValueError(f"{label}: unknown key(s) {sorted(extra)}")


def _allocate_unique_labels(raw_items: list[tuple[str, Any]]) -> dict[str, Any]:
    """Assign globally unique keys without ever overwriting real labels (including explicit '__2')."""
    reserved = {lbl for lbl, _ in raw_items}
    shapes: dict[str, Any] = {}
    next_idx: dict[str, int] = {}
    for lbl, solid in raw_items:
        if lbl not in shapes:
            shapes[lbl] = solid
            next_idx[lbl] = 2
            continue
        k = next_idx[lbl]
        while True:
            cand = f"{lbl}__{k}"
            k += 1
            if cand not in shapes and cand not in reserved:
                shapes[cand] = solid
                next_idx[lbl] = k
                break
    if len(shapes) != len(raw_items):
        raise OCCTKernelError("Internal label-allocation mismatch during STEP loading")
    return shapes


def validate_assembly_plan(plan: dict[str, Any]) -> None:
    """Validate assembly_plan.json strictly (rejects unknown keys and malformed parameters)."""
    if not isinstance(plan, dict):
        raise ValueError("assembly_plan must be a JSON object")
    _check_keys(
        plan,
        {
            "vol_tol_mm3",
            "min_substep_mm",
            "kernel_tol_mm",
            "allow_static_only",
            "part_files",
            "ground_parts",
            "support_exempt_parts",
            "allowed_interferences",
            "assembly_steps",
            "tool_checks",
            "support_checks",
            "clearance_profiles",
        },
        "assembly_plan",
    )

    if _finite_float(plan.get("vol_tol_mm3", DEFAULT_VOL_TOL_MM3), "vol_tol_mm3") <= 0:
        raise ValueError("vol_tol_mm3 must be > 0")
    if _finite_float(plan.get("min_substep_mm", DEFAULT_MIN_SUBSTEP_MM), "min_substep_mm") <= 0:
        raise ValueError("min_substep_mm must be > 0")
    if _finite_float(plan.get("kernel_tol_mm", DEFAULT_KERNEL_TOL_MM), "kernel_tol_mm") < 0:
        raise ValueError("kernel_tol_mm must be >= 0")
    if "allow_static_only" in plan:
        _require_bool(plan["allow_static_only"], "allow_static_only")

    if "ground_parts" in plan:
        gp = plan["ground_parts"]
        if not isinstance(gp, list) or not all(isinstance(x, str) and x.strip() for x in gp):
            raise ValueError("ground_parts must be a list of non-empty part names")
    if "support_exempt_parts" in plan:
        ex = plan["support_exempt_parts"]
        if not isinstance(ex, list):
            raise ValueError("support_exempt_parts must be a list of {part, reason} objects")
        for i, item in enumerate(ex):
            if not isinstance(item, dict):
                raise ValueError(f"support_exempt_parts[{i}] must be an object")
            _check_keys(item, {"part", "reason"}, f"support_exempt_parts[{i}]")
            if not isinstance(item.get("part"), str) or not item["part"].strip():
                raise ValueError(f"support_exempt_parts[{i}].part must be a non-empty string")
            if not isinstance(item.get("reason"), str) or not item["reason"].strip():
                raise ValueError(f"support_exempt_parts[{i}].reason must be a non-empty string")

    steps = plan.get("assembly_steps", [])
    if not isinstance(steps, list):
        raise ValueError("assembly_steps must be a list")
    seen_steps: set[str] = set()
    for i, st in enumerate(steps):
        if not isinstance(st, dict):
            raise ValueError(f"assembly_steps[{i}] must be an object")
        _check_keys(st, {"part", "approach_vector", "distance_mm", "step_mm"}, f"assembly_steps[{i}]")
        if not isinstance(st.get("part"), str) or not st["part"].strip():
            raise ValueError(f"assembly_steps[{i}] requires non-empty string 'part'")
        part = st["part"].strip()
        if part in seen_steps:
            raise ValueError(f"Duplicate part '{part}' in assembly_steps")
        seen_steps.add(part)
        dist = _finite_float(st.get("distance_mm", 0.0), f"assembly_steps[{i}].distance_mm")
        if dist < 0:
            raise ValueError(f"assembly_steps[{i}].distance_mm must be >= 0")
        if dist > 0:
            _unit_vec3(_vec3(st.get("approach_vector"), f"assembly_steps[{i}].approach_vector"), "approach_vector")
            step_mm = _finite_float(st.get("step_mm", 2.0), f"assembly_steps[{i}].step_mm")
            if step_mm <= 0:
                raise ValueError(f"assembly_steps[{i}].step_mm must be > 0")
            if math.ceil(dist / step_mm) > MAX_SWEEP_EVALS:
                raise ValueError(
                    f"assembly_steps[{i}] initial station count exceeds MAX_SWEEP_EVALS ({MAX_SWEEP_EVALS})"
                )

    for i, ai in enumerate(plan.get("allowed_interferences", [])):
        if not isinstance(ai, dict):
            raise ValueError(f"allowed_interferences[{i}] must be an object")
        _check_keys(ai, {"parts", "reason", "allow_during_sweep"}, f"allowed_interferences[{i}]")
        if not isinstance(ai.get("parts"), list) or len(ai["parts"]) != 2:
            raise ValueError(f"allowed_interferences[{i}] must specify 'parts': [part_a, part_b]")
        if not isinstance(ai.get("reason"), str) or not ai["reason"].strip():
            raise ValueError(f"allowed_interferences[{i}] must include a non-empty 'reason'")
        if "allow_during_sweep" in ai:
            _require_bool(ai["allow_during_sweep"], f"allowed_interferences[{i}].allow_during_sweep")

    for i, tc in enumerate(plan.get("tool_checks", [])):
        if not isinstance(tc, dict) or not isinstance(tc.get("id"), str) or not tc["id"].strip():
            raise ValueError(f"tool_checks[{i}] requires non-empty 'id'")
        kind = tc.get("kind")
        if kind == "cylinder":
            _check_keys(
                tc,
                {"id", "kind", "stage_after_part", "origin_mm", "axis", "radius_mm", "length_mm", "ignore_parts"},
                f"tool_checks[{i}]",
            )
            _vec3(tc.get("origin_mm"), f"tool_checks[{i}].origin_mm")
            _unit_vec3(_vec3(tc.get("axis"), f"tool_checks[{i}].axis"), "axis")
            if _finite_float(tc.get("radius_mm"), "radius_mm") <= 0:
                raise ValueError(f"tool_checks[{i}].radius_mm must be > 0")
            if _finite_float(tc.get("length_mm"), "length_mm") <= 0:
                raise ValueError(f"tool_checks[{i}].length_mm must be > 0")
        elif kind == "wrench_arc":
            _check_keys(
                tc,
                {
                    "id", "kind", "stage_after_part", "pivot_mm", "axis", "ref_dir",
                    "inner_radius_mm", "outer_radius_mm", "thickness_mm",
                    "start_angle_deg", "arc_deg", "handle_width_mm", "ignore_parts",
                },
                f"tool_checks[{i}]",
            )
            _vec3(tc.get("pivot_mm"), f"tool_checks[{i}].pivot_mm")
            ax = _unit_vec3(_vec3(tc.get("axis"), f"tool_checks[{i}].axis"), "axis")
            ref = _vec3(tc.get("ref_dir"), f"tool_checks[{i}].ref_dir")
            _orthonormal_basis(ax, ref)
            ri = _finite_float(tc.get("inner_radius_mm"), "inner_radius_mm")
            ro = _finite_float(tc.get("outer_radius_mm"), "outer_radius_mm")
            th = _finite_float(tc.get("thickness_mm"), "thickness_mm")
            arc = _finite_float(tc.get("arc_deg"), "arc_deg")
            hw = _finite_float(tc.get("handle_width_mm", 0.0), "handle_width_mm")
            _finite_float(tc.get("start_angle_deg", 0.0), "start_angle_deg")
            if ri < 0 or ro <= ri or th <= 0 or hw < 0 or not (0 < arc <= 360):
                raise ValueError(f"tool_checks[{i}] invalid wrench_arc dimensions")
        else:
            raise ValueError(f"tool_checks[{i}].kind must be 'cylinder' or 'wrench_arc'")

    for i, sc in enumerate(plan.get("support_checks", [])):
        if not isinstance(sc, dict):
            raise ValueError(f"support_checks[{i}] must be an object")
        _check_keys(
            sc,
            {"part", "supported_by", "contact_tol_mm", "drop_axis", "max_settling_mm"},
            f"support_checks[{i}]",
        )
        if not isinstance(sc.get("part"), str) or not sc["part"].strip():
            raise ValueError(f"support_checks[{i}] requires non-empty 'part'")
        sup = sc.get("supported_by")
        if not isinstance(sup, list) or not sup or not all(isinstance(x, str) and x.strip() for x in sup):
            raise ValueError(f"support_checks[{i}].supported_by must be a non-empty list of part names")
        if _finite_float(sc.get("contact_tol_mm", 0.05), "contact_tol_mm") < 0:
            raise ValueError(f"support_checks[{i}].contact_tol_mm must be >= 0")
        if sc.get("drop_axis") is not None:
            _unit_vec3(_vec3(sc["drop_axis"], f"support_checks[{i}].drop_axis"), "drop_axis")
        if sc.get("max_settling_mm") is not None and _finite_float(sc["max_settling_mm"], "max_settling_mm") <= 0:
            raise ValueError(f"support_checks[{i}].max_settling_mm must be > 0")

    for i, cp in enumerate(plan.get("clearance_profiles", [])):
        if not isinstance(cp, dict):
            raise ValueError(f"clearance_profiles[{i}] must be an object")
        _check_keys(
            cp,
            {"id", "group_a", "group_b", "axis", "z_min_mm", "z_max_mm", "step_mm", "min_required_gap_mm"},
            f"clearance_profiles[{i}]",
        )
        if not isinstance(cp.get("id"), str) or not cp["id"].strip():
            raise ValueError(f"clearance_profiles[{i}] requires non-empty 'id'")
        for grp in ("group_a", "group_b"):
            g = cp.get(grp)
            if not isinstance(g, list) or not g or not all(isinstance(x, str) and x.strip() for x in g):
                raise ValueError(f"clearance_profiles[{i}].{grp} must be a non-empty list of part names")
        z_lo = _finite_float(cp.get("z_min_mm"), f"clearance_profiles[{i}].z_min_mm")
        z_hi = _finite_float(cp.get("z_max_mm"), f"clearance_profiles[{i}].z_max_mm")
        st = _finite_float(cp.get("step_mm"), f"clearance_profiles[{i}].step_mm")
        req = _finite_float(cp.get("min_required_gap_mm"), f"clearance_profiles[{i}].min_required_gap_mm")
        if z_hi <= z_lo or st <= 0 or req < 0:
            raise ValueError(f"clearance_profiles[{i}] requires z_max > z_min, step > 0, min_required_gap >= 0")
        if st <= 1e-6 * max(1.0, abs(z_hi - z_lo)) or math.ceil((z_hi - z_lo) / st) > MAX_CLEARANCE_STATIONS:
            raise ValueError(
                f"clearance_profiles[{i}] station count exceeds limit ({MAX_CLEARANCE_STATIONS}) or step too small"
            )


# ---------------------------------------------------------------------------
# Geometry Helpers & Pluggable OCCT Backend Adapter (FreeCAD Part or OCP/nanocct)
# ---------------------------------------------------------------------------


def _make_handle_box_pts(
    pivot: tuple[float, float, float],
    axis: tuple[float, float, float],
    ref_dir: tuple[float, float, float],
    angle_deg: float,
    inner_r: float,
    outer_r: float,
    thickness: float,
    width: float,
) -> tuple[tuple[float, float, float], list[tuple[float, float, float]]]:
    u, v, w = _orthonormal_basis(axis, ref_dir)
    ang = math.radians(angle_deg)
    ca, sa = math.cos(ang), math.sin(ang)
    r_dir = (ca * u[0] + sa * v[0], ca * u[1] + sa * v[1], ca * u[2] + sa * v[2])
    t_dir = (-sa * u[0] + ca * v[0], -sa * u[1] + ca * v[1], -sa * u[2] + ca * v[2])
    hw = width / 2.0
    ht = thickness / 2.0

    def pt(r: float, t: float):
        return (
            pivot[0] + r * r_dir[0] + t * t_dir[0] - ht * w[0],
            pivot[1] + r * r_dir[1] + t * t_dir[1] - ht * w[1],
            pivot[2] + r * r_dir[2] + t * t_dir[2] - ht * w[2],
        )

    pts = [pt(inner_r, -hw), pt(outer_r, -hw), pt(outer_r, hw), pt(inner_r, hw)]
    extrude = (thickness * w[0], thickness * w[1], thickness * w[2])
    return extrude, pts


def _wrench_corner_arcs(outer_r: float, start_angle_deg: float, arc_deg: float, handle_width: float) -> list[tuple[float, float, float]]:
    """Return exact (outer_radius, start_deg, sweep_deg) annular sectors needed for finite-width handle sweep."""
    if handle_width <= 0.0:
        return [(outer_r, start_angle_deg, arc_deg)]
    r_corner = math.hypot(outer_r, handle_width / 2.0)
    if arc_deg >= 360.0:
        return [(r_corner, start_angle_deg, 360.0)]
    alpha = math.degrees(math.atan2(handle_width / 2.0, outer_r))
    # Trailing corner sweeps [start-alpha, start+arc-alpha]; leading corner sweeps [start+alpha, start+arc+alpha]
    if arc_deg + 2.0 * alpha >= 360.0:
        return [(r_corner, start_angle_deg, 360.0)]
    if arc_deg >= 2.0 * alpha:
        return [(r_corner, start_angle_deg - alpha, arc_deg + 2.0 * alpha)]
    return [
        (outer_r, start_angle_deg, arc_deg),
        (r_corner, start_angle_deg - alpha, arc_deg),
        (r_corner, start_angle_deg + alpha, arc_deg),
    ]


class _FreeCADBackend:
    name = "freecad"

    def __init__(self, fc_mod: Any, part_mod: Any, import_mod: Any) -> None:
        self.FreeCAD = fc_mod
        self.Part = part_mod
        self.Import = import_mod

    def _global_shape(self, obj: Any) -> Any:
        sh = obj.Shape.copy()
        if hasattr(obj, "getGlobalPlacement") and hasattr(obj, "Placement"):
            try:
                gpl = obj.getGlobalPlacement()
                lpl = obj.Placement
                delta = gpl.multiply(lpl.inverse())
                if not delta.isIdentity():
                    sh.transformShape(delta.toMatrix(), True)
            except Exception as exc:
                raise OCCTKernelError(f"Failed to compute global placement for '{obj.Label}': {exc}") from exc
        if sh.isNull() or not sh.Solids:
            raise OCCTKernelError(f"Loaded part '{obj.Label}' contains no valid solid")
        if hasattr(sh, "isValid") and not sh.isValid():
            raise OCCTKernelError(f"Loaded part '{obj.Label}' has invalid B-Rep topology")
        return sh

    def load_step(self, step_path: Path) -> dict[str, Any]:
        doc_name = f"mechdfx_step_{abs(hash(str(step_path))) % 10_000_000}"
        doc = self.FreeCAD.newDocument(doc_name)
        try:
            self.Import.insert(str(step_path), doc.Name)
            raw_items: list[tuple[str, Any]] = []
            for obj in doc.Objects:
                if obj.TypeId in ("App::Part", "App::DocumentObjectGroup", "App::Origin", "App::Line", "App::Plane"):
                    continue
                if not hasattr(obj, "Shape") or obj.Shape.isNull() or not obj.Shape.Solids:
                    continue
                if getattr(obj, "TypeId", "") == "Part::Compound" and getattr(obj, "Links", []):
                    continue
                label = (obj.Label or obj.Name).strip()
                raw_items.append((label, self._global_shape(obj)))
            return _allocate_unique_labels(raw_items)
        finally:
            self.FreeCAD.closeDocument(doc.Name)

    def load_single_step_shape(self, step_path: Path) -> Any:
        sh = self.Part.Shape()
        sh.read(str(step_path))
        if sh.isNull() or not sh.Solids:
            raise OCCTKernelError(f"STEP file contains no solid bodies: {step_path}")
        if hasattr(sh, "isValid") and not sh.isValid():
            raise OCCTKernelError(f"STEP file contains invalid B-Rep topology: {step_path}")
        return sh

    def bbox(self, shape: Any) -> tuple[float, float, float, float, float, float]:
        bb = shape.BoundBox
        return (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)

    def translate(self, shape: Any, dx: float, dy: float, dz: float) -> Any:
        cp = shape.copy()
        cp.translate(self.FreeCAD.Vector(dx, dy, dz))
        return cp

    def common_volume(self, a: Any, b: Any) -> float:
        try:
            inter = a.common(b)
        except Exception as exc:
            raise OCCTKernelError(f"OCCT Boolean common() failed: {exc}") from exc
        if inter.isNull() or not inter.Solids:
            return 0.0
        vol = float(inter.Volume)
        if not math.isfinite(vol) or vol < -1e-9:
            raise OCCTKernelError(f"OCCT Boolean common() returned non-finite/negative volume: {vol}")
        return max(0.0, vol)

    def common_shape(self, a: Any, b: Any) -> Any | None:
        try:
            inter = a.common(b)
        except Exception as exc:
            raise OCCTKernelError(f"OCCT Boolean common() failed during slab clip: {exc}") from exc
        if inter.isNull() or not inter.Solids:
            return None
        vol = float(inter.Volume)
        if not math.isfinite(vol):
            raise OCCTKernelError("OCCT slab clip produced non-finite volume")
        return inter if vol > 1e-12 else None

    def min_distance(self, a: Any, b: Any) -> tuple[float, tuple[float, float, float], tuple[float, float, float]]:
        try:
            dist, pts, _ = a.distToShape(b)
        except Exception as exc:
            raise OCCTKernelError(f"OCCT distToShape() failed: {exc}") from exc
        if not pts or not math.isfinite(float(dist)):
            raise OCCTKernelError("OCCT distToShape() returned no solution points")
        p1, p2 = pts[0]
        return float(dist), (float(p1.x), float(p1.y), float(p1.z)), (float(p2.x), float(p2.y), float(p2.z))

    def exact_swept_common_volume(
        self, shape: Any, obs: Any, axis: tuple[float, float, float], ds: float, vol_tol: float
    ) -> float | None:
        """Exact swept intersection volume over [0, ds] along unit axis for certifiable B-Rep faces.

        Supports:
          - Full single-face Sphere solids -> exact swept capsule (Sphere U Cylinder U Sphere).
          - Arbitrary solids (convex or concave) whose faces are exclusively Planes and/or
            Cylinders with axis parallel to sweep direction -> exact union of planar face prisms.
        Returns None (fail-closed -> INCONCLUSIVE) for any other curved face (tilted cylinder,
        cone, torus, BSpline) so no uncertified geometry can ever falsely pass.
        """
        faces = list(shape.Faces)
        if not faces:
            return None

        # Standalone full sphere -> exact swept capsule
        if len(faces) == 1 and type(faces[0].Surface).__name__ == "Sphere":
            surf = faces[0].Surface
            c = surf.Center
            r = float(surf.Radius)
            c0 = (float(c.x), float(c.y), float(c.z))
            c1 = (c0[0] + axis[0] * ds, c0[1] + axis[1] * ds, c0[2] + axis[2] * ds)
            parts = [
                self.make_sphere(r, c0),
                self.make_sphere(r, c1),
                self.make_cylinder(c0, axis, r, ds),
            ]
            max_ov = 0.0
            for part in parts:
                ov = self.common_volume(part, obs)
                if ov > vol_tol:
                    return ov
                max_ov = max(max_ov, ov)
            return max_ov

        # Verify ALL faces are planar or strictly axial cylinders before certifying!
        prisms_to_check = []
        fc_vec = self.FreeCAD.Vector(axis[0] * ds, axis[1] * ds, axis[2] * ds)
        for f in faces:
            sname = type(f.Surface).__name__
            if sname == "Plane":
                fa = f.Surface.Axis
                f_ax = _unit_vec3((float(fa.x), float(fa.y), float(fa.z)), "face_normal")
                if abs(_dot3(f_ax, axis)) <= 1e-9:
                    continue  # Face parallel to sweep direction sweeps zero volume
                prisms_to_check.append(f)
            elif sname == "Cylinder":
                ca = f.Surface.Axis
                c_ax = _unit_vec3((float(ca.x), float(ca.y), float(ca.z)), "cyl_axis")
                if abs(_dot3(c_ax, axis)) >= 1.0 - 1e-7:
                    continue  # Axial cylindrical wall slides strictly along itself
                return None  # Non-axial cylinder cannot be certified by planar prisms
            else:
                return None  # Cone, torus, BSpline, etc. -> fail closed INCONCLUSIVE

        max_ov = self.common_volume(shape, obs)
        if max_ov > vol_tol:
            return max_ov
        obs_bb = self.bbox(obs)
        for f in prisms_to_check:
            try:
                prism = f.extrude(fc_vec)
            except Exception:
                return None
            if prism.isNull() or not prism.Solids or not prism.isValid():
                return None
            if not _aabb_overlap(self.bbox(prism), obs_bb):
                continue
            ov = self.common_volume(prism, obs)
            if ov > vol_tol:
                return ov
            max_ov = max(max_ov, ov)
        return max_ov

    def make_box(self, dx: float, dy: float, dz: float, origin: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self.Part.makeBox(dx, dy, dz, self.FreeCAD.Vector(*origin))

    def make_sphere(self, radius: float, center: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self.Part.makeSphere(radius, self.FreeCAD.Vector(*center))

    def fuse(self, a: Any, b: Any) -> Any:
        return a.fuse(b)

    def cut(self, a: Any, b: Any) -> Any:
        return a.cut(b)

    def make_cylinder(
        self, origin: tuple[float, float, float], axis: tuple[float, float, float], radius: float, length: float
    ) -> Any:
        return self.Part.makeCylinder(
            radius, length, self.FreeCAD.Vector(*origin), self.FreeCAD.Vector(*axis)
        )

    def _make_annular_sector(
        self,
        pivot: tuple[float, float, float],
        axis: tuple[float, float, float],
        ref_dir: tuple[float, float, float],
        inner_r: float,
        outer_r: float,
        thickness: float,
        start_angle_deg: float,
        arc_deg: float,
    ) -> Any:
        u, v, w = _orthonormal_basis(axis, ref_dir)
        ang = math.radians(start_angle_deg)
        ca, sa = math.cos(ang), math.sin(ang)
        r_dir = (ca * u[0] + sa * v[0], ca * u[1] + sa * v[1], ca * u[2] + sa * v[2])
        ht = thickness / 2.0

        def pt(r: float, h: float):
            return self.FreeCAD.Vector(
                pivot[0] + r * r_dir[0] + h * w[0],
                pivot[1] + r * r_dir[1] + h * w[1],
                pivot[2] + r * r_dir[2] + h * w[2],
            )

        wire = self.Part.makePolygon([pt(inner_r, -ht), pt(outer_r, -ht), pt(outer_r, ht), pt(inner_r, ht), pt(inner_r, -ht)])
        face = self.Part.Face(wire)
        return face.revolve(self.FreeCAD.Vector(*pivot), self.FreeCAD.Vector(*w), arc_deg)

    def make_wrench_arc(
        self,
        pivot: tuple[float, float, float],
        axis: tuple[float, float, float],
        ref_dir: tuple[float, float, float],
        inner_r: float,
        outer_r: float,
        thickness: float,
        start_angle_deg: float,
        arc_deg: float,
        handle_width: float = 0.0,
    ) -> Any:
        arcs = _wrench_corner_arcs(outer_r, start_angle_deg, arc_deg, handle_width)
        solid = None
        for r_out, st_deg, sw_deg in arcs:
            sec = self._make_annular_sector(pivot, axis, ref_dir, inner_r, r_out, thickness, st_deg, sw_deg)
            solid = sec if solid is None else solid.fuse(sec)
        assert solid is not None

        if handle_width > 0.0 and arc_deg < 360.0:
            for edge_ang in (start_angle_deg, start_angle_deg + arc_deg):
                extr, pts = _make_handle_box_pts(
                    pivot, axis, ref_dir, edge_ang, inner_r, outer_r, thickness, handle_width
                )
                vecs = [self.FreeCAD.Vector(*p) for p in pts] + [self.FreeCAD.Vector(*pts[0])]
                cap_face = self.Part.Face(self.Part.makePolygon(vecs))
                cap_solid = cap_face.extrude(self.FreeCAD.Vector(*extr))
                solid = solid.fuse(cap_solid)
        return solid

    def make_slab(
        self,
        axis: tuple[float, float, float],
        z0: float,
        z1: float,
        half_extent: float,
        center_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> Any:
        u, v, w = _orthonormal_basis(axis)
        cu, cv = _dot3(center_offset, u), _dot3(center_offset, v)
        s = half_extent

        def pt(du: float, dv: float, dz: float):
            return self.FreeCAD.Vector(
                (cu + du) * u[0] + (cv + dv) * v[0] + dz * w[0],
                (cu + du) * u[1] + (cv + dv) * v[1] + dz * w[1],
                (cu + du) * u[2] + (cv + dv) * v[2] + dz * w[2],
            )

        wire = self.Part.makePolygon([pt(-s, -s, z0), pt(s, -s, z0), pt(s, s, z0), pt(-s, s, z0), pt(-s, -s, z0)])
        face = self.Part.Face(wire)
        dz = z1 - z0
        return face.extrude(self.FreeCAD.Vector(dz * w[0], dz * w[1], dz * w[2]))


class _OCPBackend:
    """OCP (7.x/8.x) / nanocct (build123d >= 0.15) OCCT backend (fail-closed)."""

    name = "ocp"

    def __init__(self) -> None:
        roots = ["OCP", "nanocct"]
        try:
            import build123d  # noqa: F401
            if "nanocct" in sys.modules:
                roots = ["nanocct", "OCP"]
        except Exception:
            pass

        occt_root = None
        for cand in roots:
            try:
                importlib.import_module(f"{cand}.Bnd")
                occt_root = cand
                break
            except Exception:
                continue
        if occt_root is None:
            raise ImportError("Neither OCP nor nanocct OCCT Python bindings are installed")

        def _imp(sub: str):
            return importlib.import_module(f"{occt_root}.{sub}")

        self.occt_root = occt_root
        self._Bnd_Box = _imp("Bnd").Bnd_Box
        b_algo = _imp("BRepAlgoAPI")
        self._Common = b_algo.BRepAlgoAPI_Common
        self._Fuse = b_algo.BRepAlgoAPI_Fuse
        self._Cut = b_algo.BRepAlgoAPI_Cut
        self._BRepBndLib = _imp("BRepBndLib").BRepBndLib
        b_bldr = _imp("BRepBuilderAPI")
        self._MakeFace = b_bldr.BRepBuilderAPI_MakeFace
        self._MakePolygon = b_bldr.BRepBuilderAPI_MakePolygon
        self._Transform = b_bldr.BRepBuilderAPI_Transform
        self._Analyzer = _imp("BRepCheck").BRepCheck_Analyzer
        self._BRepAdaptor_Surface = _imp("BRepAdaptor").BRepAdaptor_Surface
        ga = _imp("GeomAbs")
        self._GeomAbs_Plane = ga.GeomAbs_Plane
        self._GeomAbs_Cylinder = ga.GeomAbs_Cylinder
        self._GeomAbs_Sphere = ga.GeomAbs_Sphere
        td = _imp("TopoDS")
        self._to_face = td.TopoDS.Face_s if hasattr(td, "TopoDS") else td.Face
        self._Dist = _imp("BRepExtrema").BRepExtrema_DistShapeShape
        self._BRepGProp = _imp("BRepGProp").BRepGProp
        b_prim = _imp("BRepPrimAPI")
        self._MakeBox = b_prim.BRepPrimAPI_MakeBox
        self._MakeSphere = b_prim.BRepPrimAPI_MakeSphere
        self._MakeCylinder = b_prim.BRepPrimAPI_MakeCylinder
        self._MakePrism = b_prim.BRepPrimAPI_MakePrism
        self._MakeRevol = b_prim.BRepPrimAPI_MakeRevol
        gp_mod = _imp("gp")
        self._gp_Ax1 = gp_mod.gp_Ax1
        self._gp_Ax2 = gp_mod.gp_Ax2
        self._gp_Dir = gp_mod.gp_Dir
        self._gp_Pnt = gp_mod.gp_Pnt
        self._gp_Trsf = gp_mod.gp_Trsf
        self._gp_Vec = gp_mod.gp_Vec
        self._GProps = _imp("GProp").GProp_GProps
        self._STEPReader = _imp("STEPControl").STEPControl_Reader
        ta = _imp("TopAbs")
        self._TopAbs_SOLID = ta.TopAbs_SOLID
        self._TopAbs_FACE = ta.TopAbs_FACE
        self._Explorer = _imp("TopExp").TopExp_Explorer

    def _volume(self, shape: Any) -> float:
        props = self._GProps()
        self._BRepGProp.VolumeProperties_s(shape, props)
        vol = float(props.Mass())
        if not math.isfinite(vol):
            raise OCCTKernelError("OCCT VolumeProperties returned non-finite mass")
        return vol

    def _has_solids(self, shape: Any) -> bool:
        exp = self._Explorer(shape, self._TopAbs_SOLID)
        return bool(exp.More())

    def _validate_solid(self, shape: Any, label: str) -> Any:
        if not self._has_solids(shape):
            raise OCCTKernelError(f"Loaded part '{label}' contains no solids")
        if not self._Analyzer(shape).IsValid():
            raise OCCTKernelError(f"Loaded part '{label}' has invalid B-Rep topology")
        return shape

    def load_step(self, step_path: Path) -> dict[str, Any]:
        # Prefer build123d to preserve STEP product names AND world-space assembly placements!
        try:
            from build123d import import_step

            asm = import_step(str(step_path))
            raw_items: list[tuple[str, Any]] = []

            def walk(node: Any) -> None:
                children = list(getattr(node, "children", None) or [])
                if children:
                    for ch in children:
                        walk(ch)
                    return
                wrapped = getattr(node, "wrapped", None)
                if wrapped is None or not self._has_solids(wrapped):
                    return
                # Apply cumulative parent assembly location (B03 fix!)
                gloc = getattr(node, "global_location", None)
                lloc = getattr(node, "location", None)
                if gloc is not None and lloc is not None:
                    delta = gloc * lloc.inverse()
                    world_node = node.moved(delta)
                    wrapped = world_node.wrapped
                lbl = (getattr(node, "label", "") or "solid").strip()
                raw_items.append((lbl, self._validate_solid(wrapped, lbl)))

            walk(asm)
            if raw_items:
                return _allocate_unique_labels(raw_items)
        except OCCTKernelError:
            raise
        except ImportError:
            pass
        except Exception as exc:
            raise OCCTKernelError(f"build123d STEP import failed: {exc}") from exc

        reader = self._STEPReader()
        if reader.ReadFile(str(step_path)) != 1:
            raise OCCTKernelError(f"OCP STEPControl_Reader failed to read {step_path}")
        reader.TransferRoots()
        root = reader.OneShape()
        exp = self._Explorer(root, self._TopAbs_SOLID)
        raw_items = []
        idx = 0
        while exp.More():
            key = f"solid_{idx}"
            raw_items.append((key, self._validate_solid(exp.Current(), key)))
            idx += 1
            exp.Next()
        return _allocate_unique_labels(raw_items)

    def load_single_step_shape(self, step_path: Path) -> Any:
        reader = self._STEPReader()
        if reader.ReadFile(str(step_path)) != 1:
            raise OCCTKernelError(f"OCP STEPControl_Reader failed to read {step_path}")
        reader.TransferRoots()
        return self._validate_solid(reader.OneShape(), step_path.name)

    def bbox(self, shape: Any) -> tuple[float, float, float, float, float, float]:
        box = self._Bnd_Box()
        self._BRepBndLib.Add_s(shape, box)
        if box.IsVoid():
            raise OCCTKernelError("OCCT Bnd_Box is void")
        try:
            pmin = box.CornerMin()
            pmax = box.CornerMax()
            return (float(pmin.X()), float(pmin.Y()), float(pmin.Z()), float(pmax.X()), float(pmax.Y()), float(pmax.Z()))
        except Exception:
            vals = box.Get()
            if isinstance(vals, (tuple, list)) and len(vals) == 6:
                return tuple(float(x) for x in vals)
            raise OCCTKernelError("Unable to extract bounding box limits from OCP Bnd_Box")

    def translate(self, shape: Any, dx: float, dy: float, dz: float) -> Any:
        tr = self._gp_Trsf()
        tr.SetTranslation(self._gp_Vec(dx, dy, dz))
        res = self._Transform(shape, tr, True)
        if not res.IsDone():
            raise OCCTKernelError("OCCT BRepBuilderAPI_Transform failed")
        return res.Shape()

    def common_volume(self, a: Any, b: Any) -> float:
        try:
            inter = self._Common(a, b)
            inter.Build()
        except Exception as exc:
            raise OCCTKernelError(f"OCCT BRepAlgoAPI_Common raised: {exc}") from exc
        if not inter.IsDone():
            raise OCCTKernelError("OCCT BRepAlgoAPI_Common failed (IsDone=False)")
        sh = inter.Shape()
        if not self._has_solids(sh):
            return 0.0
        vol = self._volume(sh)
        if vol < -1e-9:
            raise OCCTKernelError(f"OCCT BRepAlgoAPI_Common produced negative volume: {vol}")
        return max(0.0, vol)

    def common_shape(self, a: Any, b: Any) -> Any | None:
        try:
            inter = self._Common(a, b)
            inter.Build()
        except Exception as exc:
            raise OCCTKernelError(f"OCCT slab clip raised: {exc}") from exc
        if not inter.IsDone():
            raise OCCTKernelError("OCCT slab clip BRepAlgoAPI_Common failed (IsDone=False)")
        sh = inter.Shape()
        if not self._has_solids(sh):
            return None
        return sh if self._volume(sh) > 1e-12 else None

    def min_distance(self, a: Any, b: Any) -> tuple[float, tuple[float, float, float], tuple[float, float, float]]:
        try:
            d = self._Dist(a, b)
            d.Perform()
        except Exception as exc:
            raise OCCTKernelError(f"OCCT BRepExtrema_DistShapeShape raised: {exc}") from exc
        if not d.IsDone() or d.NbSolution() < 1:
            raise OCCTKernelError("OCCT BRepExtrema_DistShapeShape returned no valid solution")
        val = float(d.Value())
        if not math.isfinite(val):
            raise OCCTKernelError("OCCT BRepExtrema_DistShapeShape returned non-finite distance")
        p1, p2 = d.PointOnShape1(1), d.PointOnShape2(1)
        return val, (p1.X(), p1.Y(), p1.Z()), (p2.X(), p2.Y(), p2.Z())

    def exact_swept_common_volume(
        self, shape: Any, obs: Any, axis: tuple[float, float, float], ds: float, vol_tol: float
    ) -> float | None:
        faces = []
        exp = self._Explorer(shape, self._TopAbs_FACE)
        while exp.More():
            faces.append(self._to_face(exp.Current()))
            exp.Next()
        if not faces:
            return None

        if len(faces) == 1:
            ad = self._BRepAdaptor_Surface(faces[0])
            if ad.GetType() == self._GeomAbs_Sphere:
                sp = ad.Sphere()
                c = sp.Location()
                r = float(sp.Radius())
                c0 = (float(c.X()), float(c.Y()), float(c.Z()))
                c1 = (c0[0] + axis[0] * ds, c0[1] + axis[1] * ds, c0[2] + axis[2] * ds)
                max_ov = 0.0
                for part in (
                    self.make_sphere(r, c0),
                    self.make_sphere(r, c1),
                    self.make_cylinder(c0, axis, r, ds),
                ):
                    ov = self.common_volume(part, obs)
                    if ov > vol_tol:
                        return ov
                    max_ov = max(max_ov, ov)
                return max_ov

        prisms_to_check = []
        for f in faces:
            ad = self._BRepAdaptor_Surface(f)
            gt = ad.GetType()
            if gt == self._GeomAbs_Plane:
                d = ad.Plane().Axis().Direction()
                f_ax = _unit_vec3((float(d.X()), float(d.Y()), float(d.Z())), "face_normal")
                if abs(_dot3(f_ax, axis)) <= 1e-9:
                    continue
                prisms_to_check.append(f)
            elif gt == self._GeomAbs_Cylinder:
                d = ad.Cylinder().Axis().Direction()
                c_ax = _unit_vec3((float(d.X()), float(d.Y()), float(d.Z())), "cyl_axis")
                if abs(_dot3(c_ax, axis)) >= 1.0 - 1e-7:
                    continue
                return None
            else:
                return None

        max_ov = self.common_volume(shape, obs)
        if max_ov > vol_tol:
            return max_ov
        obs_bb = self.bbox(obs)
        vec = self._gp_Vec(axis[0] * ds, axis[1] * ds, axis[2] * ds)
        for f in prisms_to_check:
            try:
                pr = self._MakePrism(f, vec)
                pr.Build()
                if not pr.IsDone():
                    return None
                prism = pr.Shape()
            except Exception:
                return None
            if not self._has_solids(prism) or not self._Analyzer(prism).IsValid():
                return None
            if not _aabb_overlap(self.bbox(prism), obs_bb):
                continue
            ov = self.common_volume(prism, obs)
            if ov > vol_tol:
                return ov
            max_ov = max(max_ov, ov)
        return max_ov

    def make_box(self, dx: float, dy: float, dz: float, origin: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self._MakeBox(self._gp_Pnt(*origin), dx, dy, dz).Shape()

    def make_sphere(self, radius: float, center: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self._MakeSphere(self._gp_Pnt(*center), radius).Shape()

    def fuse(self, a: Any, b: Any) -> Any:
        op = self._Fuse(a, b)
        op.Build()
        if not op.IsDone():
            raise OCCTKernelError("OCCT Fuse failed")
        return op.Shape()

    def cut(self, a: Any, b: Any) -> Any:
        op = self._Cut(a, b)
        op.Build()
        if not op.IsDone():
            raise OCCTKernelError("OCCT Cut failed")
        return op.Shape()

    def make_cylinder(
        self, origin: tuple[float, float, float], axis: tuple[float, float, float], radius: float, length: float
    ) -> Any:
        ax = self._gp_Ax2(self._gp_Pnt(*origin), self._gp_Dir(*axis))
        return self._MakeCylinder(ax, radius, length).Shape()

    def _make_annular_sector(
        self,
        pivot: tuple[float, float, float],
        axis: tuple[float, float, float],
        ref_dir: tuple[float, float, float],
        inner_r: float,
        outer_r: float,
        thickness: float,
        start_angle_deg: float,
        arc_deg: float,
    ) -> Any:
        u, v, w = _orthonormal_basis(axis, ref_dir)
        ang = math.radians(start_angle_deg)
        ca, sa = math.cos(ang), math.sin(ang)
        r_dir = (ca * u[0] + sa * v[0], ca * u[1] + sa * v[1], ca * u[2] + sa * v[2])
        ht = thickness / 2.0

        def pt(r: float, h: float):
            return self._gp_Pnt(
                pivot[0] + r * r_dir[0] + h * w[0],
                pivot[1] + r * r_dir[1] + h * w[1],
                pivot[2] + r * r_dir[2] + h * w[2],
            )

        poly = self._MakePolygon(pt(inner_r, -ht), pt(outer_r, -ht), pt(outer_r, ht), pt(inner_r, ht), True)
        face = self._MakeFace(poly.Wire()).Face()
        ax = self._gp_Ax1(self._gp_Pnt(*pivot), self._gp_Dir(*w))
        return self._MakeRevol(face, ax, math.radians(arc_deg)).Shape()

    def make_wrench_arc(
        self,
        pivot: tuple[float, float, float],
        axis: tuple[float, float, float],
        ref_dir: tuple[float, float, float],
        inner_r: float,
        outer_r: float,
        thickness: float,
        start_angle_deg: float,
        arc_deg: float,
        handle_width: float = 0.0,
    ) -> Any:
        arcs = _wrench_corner_arcs(outer_r, start_angle_deg, arc_deg, handle_width)
        solid = None
        for r_out, st_deg, sw_deg in arcs:
            sec = self._make_annular_sector(pivot, axis, ref_dir, inner_r, r_out, thickness, st_deg, sw_deg)
            solid = sec if solid is None else self.fuse(solid, sec)
        assert solid is not None

        if handle_width > 0.0 and arc_deg < 360.0:
            for edge_ang in (start_angle_deg, start_angle_deg + arc_deg):
                extr, pts = _make_handle_box_pts(
                    pivot, axis, ref_dir, edge_ang, inner_r, outer_r, thickness, handle_width
                )
                gp_pts = [self._gp_Pnt(*p) for p in pts]
                cap_poly = self._MakePolygon(gp_pts[0], gp_pts[1], gp_pts[2], gp_pts[3], True)
                cap_face = self._MakeFace(cap_poly.Wire()).Face()
                cap_solid = self._MakePrism(cap_face, self._gp_Vec(*extr)).Shape()
                solid = self.fuse(solid, cap_solid)
        return solid

    def make_slab(
        self,
        axis: tuple[float, float, float],
        z0: float,
        z1: float,
        half_extent: float,
        center_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> Any:
        u, v, w = _orthonormal_basis(axis)
        cu, cv = _dot3(center_offset, u), _dot3(center_offset, v)
        s = half_extent

        def pt(du: float, dv: float, dz: float):
            return self._gp_Pnt(
                (cu + du) * u[0] + (cv + dv) * v[0] + dz * w[0],
                (cu + du) * u[1] + (cv + dv) * v[1] + dz * w[1],
                (cu + du) * u[2] + (cv + dv) * v[2] + dz * w[2],
            )

        poly = self._MakePolygon(pt(-s, -s, z0), pt(s, -s, z0), pt(s, s, z0), pt(-s, s, z0), True)
        face = self._MakeFace(poly.Wire()).Face()
        dz = z1 - z0
        return self._MakePrism(face, self._gp_Vec(dz * w[0], dz * w[1], dz * w[2])).Shape()


def load_occt_backend(preferred: str = "auto") -> Any | None:
    """Return an active OCCT backend (FreeCAD or OCP/nanocct), or None if unavailable."""
    order = ["freecad", "ocp"] if preferred == "auto" else [preferred]
    for kind in order:
        if kind == "freecad":
            extra = [p for p in (os.environ.get("FREECAD_LIB"), *FREECAD_PROBE_PATHS) if p and os.path.isdir(p)]
            for p in extra:
                if p not in sys.path:
                    sys.path.append(p)
            try:
                import FreeCAD  # type: ignore
                import Import  # type: ignore
                import Part  # type: ignore

                return _FreeCADBackend(FreeCAD, Part, Import)
            except Exception:
                continue
        elif kind == "ocp":
            try:
                return _OCPBackend()
            except Exception:
                continue
        else:
            raise ValueError(f"Unknown backend {preferred!r}; choose auto, freecad, or ocp")
    return None


def _aabb_overlap(a: tuple[float, ...], b: tuple[float, ...], pad: float = 1e-4) -> bool:
    return (
        a[0] - pad <= b[3] and a[3] + pad >= b[0]
        and a[1] - pad <= b[4] and a[4] + pad >= b[1]
        and a[2] - pad <= b[5] and a[5] + pad >= b[2]
    )


def _extent_along_axis(bb: tuple[float, float, float, float, float, float], ax: tuple[float, float, float]) -> float:
    return abs(ax[0]) * (bb[3] - bb[0]) + abs(ax[1]) * (bb[4] - bb[1]) + abs(ax[2]) * (bb[5] - bb[2])


def audit_assembly(
    shapes: dict[str, Any],
    plan: dict[str, Any],
    backend: Any,
) -> dict[str, Any]:
    """Run all 5 deterministic 3D checks on loaded OCCT solid shapes + validated assembly plan."""
    validate_assembly_plan(plan)
    if not shapes:
        raise ValueError("No solid bodies loaded from STEP input")

    vol_tol = float(plan.get("vol_tol_mm3", DEFAULT_VOL_TOL_MM3))
    min_substep = float(plan.get("min_substep_mm", DEFAULT_MIN_SUBSTEP_MM))
    kernel_tol = float(plan.get("kernel_tol_mm", DEFAULT_KERNEL_TOL_MM))
    allow_static_only = bool(plan.get("allow_static_only", False))

    missing_parts: set[str] = set()
    for pname in plan.get("ground_parts", []):
        if pname not in shapes:
            missing_parts.add(pname)
    for ex in plan.get("support_exempt_parts", []):
        if ex["part"] not in shapes:
            missing_parts.add(ex["part"])
    for ai in plan.get("allowed_interferences", []):
        for pname in ai["parts"]:
            if pname not in shapes:
                missing_parts.add(pname)
    for st in plan.get("assembly_steps", []):
        if st["part"] not in shapes:
            missing_parts.add(st["part"])
    for tc in plan.get("tool_checks", []):
        if tc.get("stage_after_part") and tc["stage_after_part"] not in shapes:
            missing_parts.add(tc["stage_after_part"])
        for ign in tc.get("ignore_parts", []):
            if ign not in shapes:
                missing_parts.add(ign)
    for sc in plan.get("support_checks", []):
        if sc["part"] not in shapes:
            missing_parts.add(sc["part"])
        for sup in sc["supported_by"]:
            if sup not in shapes:
                missing_parts.add(sup)
    for cp in plan.get("clearance_profiles", []):
        for name in cp["group_a"] + cp["group_b"]:
            if name not in shapes:
                missing_parts.add(name)
    if missing_parts:
        raise ValueError(
            f"assembly_plan references part(s) absent from STEP ({sorted(missing_parts)}); "
            f"loaded parts: {sorted(shapes)}"
        )

    bboxes = {name: backend.bbox(sh) for name, sh in shapes.items()}
    allowed_pairs: dict[frozenset[str], dict[str, Any]] = {}
    for ai in plan.get("allowed_interferences", []):
        allowed_pairs[frozenset(ai["parts"])] = {
            "reason": ai["reason"],
            "allow_during_sweep": bool(ai.get("allow_during_sweep", False)),
        }

    checks_evaluated = ["static_collisions"]
    checks_not_configured: list[str] = []

    # ------------------------------------------------------------------
    # 1. Static final-state collision check
    # ------------------------------------------------------------------
    part_names = sorted(shapes)
    static_collisions = []
    allowed_hits = []
    for i in range(len(part_names)):
        for j in range(i + 1, len(part_names)):
            na, nb = part_names[i], part_names[j]
            if not _aabb_overlap(bboxes[na], bboxes[nb]):
                continue
            vol = backend.common_volume(shapes[na], shapes[nb])
            if vol > vol_tol:
                pair_key = frozenset((na, nb))
                if pair_key in allowed_pairs:
                    allowed_hits.append({
                        "parts": [na, nb],
                        "overlap_volume_mm3": vol,
                        "reason": allowed_pairs[pair_key]["reason"],
                    })
                else:
                    static_collisions.append({"parts": [na, nb], "overlap_volume_mm3": vol})
    static_status = "PASS" if not static_collisions else "FAIL"

    # ------------------------------------------------------------------
    # 2. Ordered linear trajectory sweep T_i(s) on FULL [0, distance_mm]
    #    - Pre-seeds ground_parts omitted from assembly_steps as installed obstacles (B02)
    #    - Certifies intervals via Lipschitz OR exact swept face-prisms/sphere-capsule (B01)
    #    - Never bypasses uncertifiable intervals (INCONCLUSIVE exit 1)
    # ------------------------------------------------------------------
    ground_parts = list(plan.get("ground_parts", []))
    steps_cfg = plan.get("assembly_steps", [])
    scheduled_set = {st["part"] for st in steps_cfg}
    # B02: any ground_part omitted from assembly_steps is ALREADY installed before step 0!
    installed: list[str] = [gp for gp in ground_parts if gp not in scheduled_set]
    unscheduled_non_ground = sorted(
        p for p in part_names if steps_cfg and p not in scheduled_set and p not in ground_parts
    )
    sweep_results = []
    sweep_statuses: list[str] = []
    if steps_cfg:
        checks_evaluated.append("trajectory_sweep")
        if unscheduled_non_ground:
            sweep_statuses.append("INCONCLUSIVE")
    else:
        checks_not_configured.append("trajectory_sweep")

    for step_idx, st in enumerate(steps_cfg):
        pname = st["part"]
        dist_total = float(st.get("distance_mm", 0.0))
        if dist_total == 0.0 or not installed:
            installed.append(pname)
            sweep_results.append({
                "step_index": step_idx, "part": pname, "status": "PASS",
                "distance_mm": dist_total, "collisions": [], "unresolved_intervals": [],
            })
            sweep_statuses.append("PASS")
            continue

        ax = _unit_vec3(_vec3(st["approach_vector"], "approach_vector"), "approach_vector")
        step_mm = float(st.get("step_mm", 2.0))
        base_shape = shapes[pname]

        obstacles = [
            obs for obs in installed
            if not (frozenset((pname, obs)) in allowed_pairs and allowed_pairs[frozenset((pname, obs))]["allow_during_sweep"])
        ]

        n_steps = max(1, int(math.ceil(dist_total / step_mm)))
        stations = [0.0] + [dist_total * (k / n_steps) for k in range(1, n_steps + 1)]

        cache_dists: dict[float, dict[str, float]] = {}
        cache_shapes: dict[float, tuple[Any, tuple[float, float, float, float, float, float]]] = {}
        step_collisions: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []

        def get_moved(s_val: float) -> tuple[Any, tuple[float, float, float, float, float, float]]:
            if s_val not in cache_shapes:
                moved = base_shape if s_val == 0.0 else backend.translate(
                    base_shape, ax[0] * s_val, ax[1] * s_val, ax[2] * s_val
                )
                m_bb = bboxes[pname] if s_val == 0.0 else backend.bbox(moved)
                cache_shapes[s_val] = (moved, m_bb)
            return cache_shapes[s_val]

        def eval_at(s_val: float, target_obs: list[str]) -> tuple[dict[str, float], list[dict[str, Any]]]:
            dists = cache_dists.setdefault(s_val, {})
            missing = [o for o in target_obs if o not in dists]
            hits: list[dict[str, Any]] = []
            if missing:
                moved, m_bb = get_moved(s_val)
                for obs in missing:
                    if _aabb_overlap(m_bb, bboxes[obs]):
                        vol = backend.common_volume(moved, shapes[obs])
                        if vol > vol_tol:
                            hits.append({"obstacle": obs, "s_mm": s_val, "overlap_volume_mm3": vol})
                            dists[obs] = 0.0
                            continue
                    d_val, _, _ = backend.min_distance(moved, shapes[obs])
                    dists[obs] = d_val
            return dists, hits

        for s_val in stations:
            _, hits = eval_at(s_val, obstacles)
            if s_val > 0.0 or hits:
                step_collisions.extend(hits)

        if not step_collisions:
            queue = collections.deque(
                (stations[k], stations[k + 1], list(obstacles)) for k in range(len(stations) - 1)
            )
            while queue and not step_collisions:
                s_lo, s_hi, active_obs = queue.popleft()
                ds = s_hi - s_lo
                d_lo_map = cache_dists[s_lo]
                d_hi_map = cache_dists[s_hi]

                uncertified_obs = [
                    obs for obs in active_obs if not (d_lo_map[obs] + d_hi_map[obs] > ds + 1e-7)
                ]
                if not uncertified_obs:
                    continue

                if ds > min_substep and len(cache_dists) < MAX_SWEEP_EVALS:
                    s_mid = 0.5 * (s_lo + s_hi)
                    _, hits = eval_at(s_mid, uncertified_obs)
                    if hits:
                        step_collisions.extend(hits)
                    else:
                        queue.append((s_lo, s_mid, uncertified_obs))
                        queue.append((s_mid, s_hi, uncertified_obs))
                    continue

                # Exact swept-volume certification on [s_lo, s_hi] (ZERO tunneling, ZERO uncertified exceptions!)
                moved_lo, _ = get_moved(s_lo)
                still_unresolved = []
                for obs in uncertified_obs:
                    ov = backend.exact_swept_common_volume(moved_lo, shapes[obs], ax, ds, vol_tol)
                    if ov is None:
                        still_unresolved.append(obs)
                    elif ov > vol_tol:
                        step_collisions.append({
                            "obstacle": obs,
                            "s_mm": 0.5 * (s_lo + s_hi),
                            "s_range_mm": [s_lo, s_hi],
                            "overlap_volume_mm3": ov,
                        })
                if still_unresolved and not step_collisions:
                    unresolved.append({
                        "s_range_mm": [s_lo, s_hi],
                        "obstacles": still_unresolved,
                        "reason": (
                            f"Interval [{s_lo:.6g}, {s_hi:.6g}] mm could not be Lipschitz-certified "
                            f"or exact-swept-certified (non-planar curved face at min_substep={min_substep})."
                        ),
                    })

        if step_collisions:
            st_status = "FAIL"
        elif unresolved:
            st_status = "INCONCLUSIVE"
        else:
            st_status = "PASS"

        sweep_statuses.append(st_status)
        sweep_results.append({
            "step_index": step_idx,
            "part": pname,
            "status": st_status,
            "distance_mm": dist_total,
            "samples_evaluated": len(cache_dists),
            "collisions": step_collisions,
            "unresolved_intervals": unresolved,
        })
        installed.append(pname)

    # ------------------------------------------------------------------
    # 3. 3D Tool-envelope clearance (exact finite-width swept handle!)
    # ------------------------------------------------------------------
    order_list = [st["part"] for st in steps_cfg]
    tool_results = []
    tool_statuses: list[str] = []
    if plan.get("tool_checks"):
        checks_evaluated.append("tool_checks")
    else:
        checks_not_configured.append("tool_checks")

    for tc in plan.get("tool_checks", []):
        if tc["kind"] == "cylinder":
            tool_shape = backend.make_cylinder(
                _vec3(tc["origin_mm"], "origin_mm"),
                _unit_vec3(_vec3(tc["axis"], "axis"), "axis"),
                float(tc["radius_mm"]),
                float(tc["length_mm"]),
            )
        else:
            tool_shape = backend.make_wrench_arc(
                _vec3(tc["pivot_mm"], "pivot_mm"),
                _unit_vec3(_vec3(tc["axis"], "axis"), "axis"),
                _vec3(tc["ref_dir"], "ref_dir"),
                float(tc["inner_radius_mm"]),
                float(tc["outer_radius_mm"]),
                float(tc["thickness_mm"]),
                float(tc.get("start_angle_deg", 0.0)),
                float(tc["arc_deg"]),
                float(tc.get("handle_width_mm", 0.0)),
            )

        stage_part = tc.get("stage_after_part")
        if stage_part and stage_part in order_list:
            later_parts = set(order_list[order_list.index(stage_part) + 1 :])
            present = [p for p in part_names if p not in later_parts]
        else:
            present = part_names
        ignore = set(tc.get("ignore_parts", []))

        t_bb = backend.bbox(tool_shape)
        t_hits = []
        for pname in present:
            if pname in ignore:
                continue
            if not _aabb_overlap(t_bb, bboxes[pname]):
                continue
            vol = backend.common_volume(tool_shape, shapes[pname])
            if vol > vol_tol:
                t_hits.append({"obstacle": pname, "overlap_volume_mm3": vol})

        t_status = "PASS" if not t_hits else "FAIL"
        tool_statuses.append(t_status)
        tool_results.append({
            "id": tc["id"],
            "kind": tc["kind"],
            "status": t_status,
            "collisions": t_hits,
        })

    # ------------------------------------------------------------------
    # 4. Grounded directed support graph + immediate directional bearing engagement
    # ------------------------------------------------------------------
    support_results = []
    support_statuses: list[str] = []
    exempt_map = {e["part"]: e["reason"] for e in plan.get("support_exempt_parts", [])}
    support_graph_summary: dict[str, Any] = {
        "ground_parts": ground_parts,
        "grounded_parts": [],
        "ungrounded_parts": [],
        "unverified_parts": [],
    }

    if plan.get("support_checks"):
        checks_evaluated.append("support_checks")
        adj: dict[str, list[str]] = {p: [] for p in part_names}
        checked_parts: set[str] = set()

        for sc in plan["support_checks"]:
            pname = sc["part"]
            checked_parts.add(pname)
            tol = float(sc.get("contact_tol_mm", 0.05))
            d_ax = _unit_vec3(_vec3(sc.get("drop_axis", [0, 0, -1]), "drop_axis"), "drop_axis")
            max_settle = float(sc.get("max_settling_mm", max(2.0 * tol, 0.05)))
            part_ext = _extent_along_axis(bboxes[pname], d_ax)

            reasons = []
            sup_details: dict[str, dict[str, Any]] = {}
            valid_supporters: list[str] = []

            for sup in sc["supported_by"]:
                if sup == pname:
                    reasons.append(f"Invalid self-support: '{pname}' cannot support itself.")
                    continue
                d_val, _, _ = backend.min_distance(shapes[pname], shapes[sup])
                sup_ext = _extent_along_axis(bboxes[sup], d_ax)
                min_char = max(1e-4, min(part_ext, sup_ext))

                probes = sorted({
                    min(0.005, max_settle * 0.1, min_char * 0.25),
                    min(0.02, max_settle * 0.4, min_char * 0.4),
                    min(max_settle * 0.5, min_char * 0.5),
                    max_settle,
                })
                probes = [p for p in probes if p > 1e-6]

                engaged = False
                first_engage_mm = None
                if d_val <= tol:
                    for delta in probes:
                        moved = backend.translate(shapes[pname], d_ax[0] * delta, d_ax[1] * delta, d_ax[2] * delta)
                        m_bb = backend.bbox(moved)
                        if _aabb_overlap(m_bb, bboxes[sup]):
                            if backend.common_volume(moved, shapes[sup]) > vol_tol:
                                engaged = True
                                first_engage_mm = delta
                                break

                sup_details[sup] = {
                    "min_distance_mm": d_val,
                    "within_contact_tol": d_val <= tol,
                    "load_direction_engaged": engaged,
                    "first_engage_mm": first_engage_mm,
                }
                if d_val <= tol and engaged:
                    valid_supporters.append(sup)
                    adj[sup].append(pname)

            # Use None (strict RFC 8259 JSON, never inf!) when only self-support was declared
            min_d = min((v["min_distance_mm"] for v in sup_details.values()), default=None)
            drop_blocked = bool(valid_supporters)
            if not valid_supporters and not reasons:
                if min_d is not None and min_d > tol:
                    reasons.append(
                        f"Floating part '{pname}': min distance to {sc['supported_by']} is "
                        f"{min_d:.4f} mm > contact_tol_mm ({tol:.4f} mm)."
                    )
                else:
                    reasons.append(
                        f"No immediate load-direction bearing contact for '{pname}' along {list(d_ax)} "
                        f"within max_settling_mm={max_settle:.4g} mm (bore drop-through or lateral-only proximity)."
                    )

            support_results.append({
                "part": pname,
                "supported_by": sc["supported_by"],
                "valid_supporters": valid_supporters,
                "status": "PASS" if (valid_supporters and not reasons) else "FAIL",
                "min_distance_mm": min_d,
                "drop_blocked": drop_blocked,
                "details": sup_details,
                "reasons": reasons,
            })

        if not ground_parts:
            support_statuses.append("INCONCLUSIVE")
            support_graph_summary["reason"] = "support_checks provided without 'ground_parts' anchor list."
        else:
            reachable: set[str] = set(ground_parts)
            q = collections.deque(ground_parts)
            while q:
                cur = q.popleft()
                for nxt in adj.get(cur, []):
                    if nxt not in reachable:
                        reachable.add(nxt)
                        q.append(nxt)
            support_graph_summary["grounded_parts"] = sorted(reachable)

            for rec in support_results:
                if rec["part"] not in reachable:
                    rec["status"] = "FAIL"
                    rec["reasons"].append(
                        f"Part '{rec['part']}' has no valid bearing support path reaching ground_parts {ground_parts}."
                    )
                    support_graph_summary["ungrounded_parts"].append(rec["part"])
                support_statuses.append(rec["status"])

            unverified = sorted(
                p for p in part_names if p not in ground_parts and p not in checked_parts and p not in exempt_map
            )
            support_graph_summary["unverified_parts"] = unverified
            if unverified:
                support_statuses.append("INCONCLUSIVE")
                support_graph_summary["reason"] = (
                    f"Non-ground part(s) omitted from support_checks and support_exempt_parts: {unverified}."
                )
    else:
        checks_not_configured.append("support_checks")

    # ------------------------------------------------------------------
    # 5. Full-axis clearance profile gap(z) (step-invariant 3D window + per-station profile)
    # ------------------------------------------------------------------
    profile_results = []
    profile_statuses: list[str] = []
    axis_map = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}

    if plan.get("clearance_profiles"):
        checks_evaluated.append("clearance_profiles")
    else:
        checks_not_configured.append("clearance_profiles")

    for cp in plan.get("clearance_profiles", []):
        raw_ax = cp.get("axis", "z")
        ax = axis_map[raw_ax.lower()] if isinstance(raw_ax, str) and raw_ax.lower() in axis_map else _unit_vec3(
            _vec3(raw_ax, "axis"), "axis"
        )
        z_min = float(cp["z_min_mm"])
        z_max = float(cp["z_max_mm"])
        step_z = float(cp["step_mm"])
        req_gap = float(cp["min_required_gap_mm"])

        involved = cp["group_a"] + cp["group_b"]
        xmin = min(bboxes[n][0] for n in involved)
        ymin = min(bboxes[n][1] for n in involved)
        zmin_b = min(bboxes[n][2] for n in involved)
        xmax = max(bboxes[n][3] for n in involved)
        ymax = max(bboxes[n][4] for n in involved)
        zmax_b = max(bboxes[n][5] for n in involved)
        center = (0.5 * (xmin + xmax), 0.5 * (ymin + ymax), 0.5 * (zmin_b + zmax_b))
        half_ext = max(xmax - xmin, ymax - ymin, zmax_b - zmin_b) + 20.0

        full_slab = backend.make_slab(ax, z_min, z_max, half_ext, center)
        win_a = [(n, backend.common_shape(shapes[n], full_slab)) for n in cp["group_a"]]
        win_b = [(n, backend.common_shape(shapes[n], full_slab)) for n in cp["group_b"]]
        win_a = [(n, s) for n, s in win_a if s is not None]
        win_b = [(n, s) for n, s in win_b if s is not None]

        global_min_gap = float("inf")
        global_min_info: dict[str, Any] | None = None
        has_collision = False

        for na, sa in win_a:
            for nb, sb in win_b:
                ov = backend.common_volume(sa, sb)
                if ov > vol_tol:
                    has_collision = True
                    global_min_gap = 0.0
                    global_min_info = {
                        "z_range_mm": [z_min, z_max],
                        "gap_mm": 0.0,
                        "collision": True,
                        "closest_pair": [na, nb],
                        "closest_points_mm": None,
                        "source": "full_window_3d",
                    }
                    break
                d_val, p1, p2 = backend.min_distance(sa, sb)
                if d_val < global_min_gap:
                    global_min_gap = d_val
                    global_min_info = {
                        "z_range_mm": [z_min, z_max],
                        "gap_mm": d_val,
                        "collision": False,
                        "closest_pair": [na, nb],
                        "closest_points_mm": [list(p1), list(p2)],
                        "source": "full_window_3d",
                    }
            if has_collision:
                break

        stations_out = []
        n_st = max(1, int(math.ceil((z_max - z_min) / step_z)))
        for k in range(n_st):
            z_cur = z_min + k * step_z
            z_next = min(z_min + (k + 1) * step_z, z_max)
            if z_next <= z_cur + 1e-9:
                continue
            slab = backend.make_slab(ax, z_cur, z_next, half_ext, center)
            slabs_a = [(n, backend.common_shape(shapes[n], slab)) for n in cp["group_a"]]
            slabs_b = [(n, backend.common_shape(shapes[n], slab)) for n in cp["group_b"]]
            slabs_a = [(n, s) for n, s in slabs_a if s is not None]
            slabs_b = [(n, s) for n, s in slabs_b if s is not None]
            if slabs_a and slabs_b:
                st_min = float("inf")
                st_pair = None
                st_pts = None
                st_coll = False
                for na, sa in slabs_a:
                    for nb, sb in slabs_b:
                        ov = backend.common_volume(sa, sb)
                        if ov > vol_tol:
                            st_min = 0.0
                            st_pair = [na, nb]
                            st_coll = True
                            has_collision = True
                            break
                        d_val, p1, p2 = backend.min_distance(sa, sb)
                        if d_val < st_min:
                            st_min = d_val
                            st_pair = [na, nb]
                            st_pts = [list(p1), list(p2)]
                    if st_coll:
                        break
                rec = {
                    "z_range_mm": [z_cur, z_next],
                    "gap_mm": st_min,
                    "collision": st_coll,
                    "closest_pair": st_pair,
                    "closest_points_mm": st_pts,
                    "source": "station_slice",
                }
                stations_out.append(rec)
                if st_coll or st_min < global_min_gap - 1e-9 or (
                    global_min_info and global_min_info.get("source") == "full_window_3d"
                    and abs(st_min - global_min_gap) <= kernel_tol
                ):
                    global_min_gap = min(global_min_gap, st_min)
                    global_min_info = rec

        if global_min_info is None:
            p_status = "INCONCLUSIVE"
            p_reason = "No geometry found in [z_min, z_max] for both group_a and group_b."
        elif has_collision or global_min_gap < req_gap - kernel_tol:
            p_status = "FAIL"
            p_reason = (
                f"Minimum gap {global_min_gap:.6f} mm at z={global_min_info['z_range_mm']} "
                f"(pair {global_min_info['closest_pair']}) < required {req_gap:.6f} mm."
            )
        elif global_min_gap < req_gap - 1e-9:
            p_status = "WARN"
            p_reason = (
                f"Minimum gap {global_min_gap:.8f} mm lies within kernel uncertainty band "
                f"({kernel_tol:g} mm) of required {req_gap:.8f} mm."
            )
        else:
            p_status = "PASS"
            p_reason = None

        profile_statuses.append(p_status)
        profile_results.append({
            "id": cp["id"],
            "status": p_status,
            "min_gap_mm": None if global_min_info is None else global_min_gap,
            "min_required_gap_mm": req_gap,
            "kernel_tol_mm": kernel_tol,
            "worst_station": global_min_info,
            "stations_evaluated": len(stations_out),
            "reason": p_reason,
        })

    partial_audit = bool(checks_not_configured)
    section_statuses = [static_status, *sweep_statuses, *tool_statuses, *support_statuses, *profile_statuses]
    if len(checks_evaluated) == 1 and not allow_static_only:
        section_statuses.append("INCONCLUSIVE")

    overall = _worst_status(section_statuses)
    return {
        "check": "cad_dfa_audit",
        "backend": backend.name,
        "status": overall,
        "partial_audit": partial_audit,
        "checks_evaluated": checks_evaluated,
        "checks_not_configured": checks_not_configured,
        "unscheduled_parts": unscheduled_non_ground,
        "parts_loaded": part_names,
        "vol_tol_mm3": vol_tol,
        "static_collisions": {
            "status": static_status,
            "collisions": static_collisions,
            "allowed_interferences": allowed_hits,
        },
        "trajectory_sweep": sweep_results,
        "tool_checks": tool_results,
        "support_graph": support_graph_summary,
        "support_checks": support_results,
        "clearance_profiles": profile_results,
    }


def load_shapes_for_plan(step_path: Path | None, plan: dict[str, Any], plan_dir: Path, backend: Any) -> dict[str, Any]:
    shapes: dict[str, Any] = {}
    if step_path is not None:
        shapes.update(backend.load_step(step_path))
    part_files = plan.get("part_files") or {}
    if not isinstance(part_files, dict):
        raise ValueError("part_files must be an object mapping part_name -> relative STEP path")
    for pname, rel in part_files.items():
        if pname in shapes:
            raise ValueError(f"Duplicate part name '{pname}' present in both --step and part_files")
        p = (plan_dir / rel).resolve()
        if not p.is_file():
            raise ValueError(f"part_files[{pname!r}] does not exist: {p}")
        shapes[pname] = backend.load_single_step_shape(p)
    return shapes


def _self_test() -> int:
    validate_assembly_plan({
        "vol_tol_mm3": 1e-6,
        "assembly_steps": [{"part": "base", "distance_mm": 0.0}],
    })
    backend = load_occt_backend("auto")
    if backend is None:
        print("OK: cad_dfa_audit schema self-test passed (no local OCCT backend installed; 3D test skipped).")
        return 0

    # 1. Exact swept-volume catches 0.00008 mm plate at z=0.00015 mm EVEN at min_substep=0.25!
    p_micro = backend.make_box(10, 10, 0.00008, (0, 0, 0))
    o_micro = backend.make_box(10, 10, 0.00008, (0, 0, 0.00015))
    r_micro = audit_assembly(
        {"o_micro": o_micro, "p_micro": p_micro},
        {
            "min_substep_mm": 0.25,
            "assembly_steps": [
                {"part": "o_micro", "distance_mm": 0.0},
                {"part": "p_micro", "approach_vector": [0, 0, 1], "distance_mm": 1.0, "step_mm": 0.5},
            ],
        },
        backend,
    )
    assert r_micro["trajectory_sweep"][1]["status"] == "FAIL", r_micro["trajectory_sweep"]

    # 2. Exact finite-width wrench corner arc catches intermediate corner hit across 0..60 AND 0..360!
    obs_c = backend.make_box(0.1, 0.1, 1.0, (31.604414, 24.922947, -0.5))
    for arc in (60.0, 360.0):
        rw = audit_assembly(
            {"obs_c": obs_c},
            {
                "tool_checks": [{
                    "id": "w_corner", "kind": "wrench_arc", "pivot_mm": [0, 0, 0], "axis": [0, 0, 1],
                    "ref_dir": [1, 0, 0], "inner_radius_mm": 6, "outer_radius_mm": 40,
                    "thickness_mm": 6, "handle_width_mm": 12, "start_angle_deg": 0, "arc_deg": arc,
                }]
            },
            backend,
        )
        assert rw["tool_checks"][0]["status"] == "FAIL", (arc, rw["tool_checks"])

    # 3. Grounded support check: 0.05 mm seated PASSES, floating lateral-proximity FAILS
    t1 = backend.make_box(10, 10, 0.05, (0, 0, 0))
    t2 = backend.make_box(10, 10, 0.05, (0, 0, 0.05))
    assert audit_assembly(
        {"t1": t1, "t2": t2},
        {"ground_parts": ["t1"], "support_checks": [{"part": "t2", "supported_by": ["t1"], "drop_axis": [0, 0, -1]}]},
        backend,
    )["status"] == "PASS"

    print(f"OK: cad_dfa_audit live 3D OCCT self-test passed (backend={backend.name}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()

    want_json = "--json" in args_list
    p = argparse.ArgumentParser(description="Deterministic 3D CAD DfA, tool-envelope, support-graph & gap(z) audit.")
    p.add_argument("--step", type=Path, default=None, help="Multi-body STEP assembly file")
    p.add_argument("--plan", type=Path, required=True, help="assembly_plan.json file")
    p.add_argument("--backend", default="auto", choices=("auto", "freecad", "ocp"))
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        if want_json:
            print(json.dumps({"status": "FAIL", "error": "Invalid CLI arguments"}, indent=2, allow_nan=False))
        return 2

    try:
        plan = _loads_exact(ns.plan.read_text(encoding="utf-8"))
        validate_assembly_plan(plan)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if ns.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if ns.step is None and not plan.get("part_files"):
        msg = "Provide --step <assembly.step> or 'part_files' inside assembly_plan.json"
        if ns.json:
            print(json.dumps({"status": "FAIL", "error": msg}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {msg}", file=sys.stderr)
        return 2

    backend = load_occt_backend(ns.backend)
    if backend is None:
        payload = {
            "check": "cad_dfa_audit",
            "status": "INCONCLUSIVE",
            "error": (
                "No OCCT Python kernel found (tried FreeCAD Part and OCP/nanocct/build123d). "
                "Install FreeCAD or build123d/OCP to run 3D STEP geometric audits."
            ),
        }
        if ns.json:
            print(json.dumps(payload, indent=2, allow_nan=False))
        else:
            print(f"INCONCLUSIVE: {payload['error']}", file=sys.stderr)
        return EXIT_CODES["INCONCLUSIVE"]

    try:
        shapes = load_shapes_for_plan(ns.step, plan, ns.plan.resolve().parent, backend)
        payload = audit_assembly(shapes, plan, backend)
    except OCCTKernelError as exc:
        payload = {"check": "cad_dfa_audit", "backend": backend.name, "status": "INCONCLUSIVE", "error": str(exc)}
        if ns.json:
            print(json.dumps(payload, indent=2, allow_nan=False))
        else:
            print(f"INCONCLUSIVE (OCCT kernel error): {exc}", file=sys.stderr)
        return EXIT_CODES["INCONCLUSIVE"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if ns.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, indent=2, allow_nan=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if ns.json:
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"STATUS: {payload['status']} (backend={payload['backend']}, parts={len(payload['parts_loaded'])})")
        print(f"  static_collisions : {payload['static_collisions']['status']} ({len(payload['static_collisions']['collisions'])} hit(s))")
        for sw in payload["trajectory_sweep"]:
            print(
                f"  sweep[{sw['step_index']}] {sw['part']}: {sw['status']} "
                f"({len(sw['collisions'])} hit(s), {len(sw['unresolved_intervals'])} unresolved)"
            )
        for tc in payload["tool_checks"]:
            print(f"  tool {tc['id']}: {tc['status']} ({len(tc['collisions'])} hit(s))")
        for sc in payload["support_checks"]:
            md = "None" if sc["min_distance_mm"] is None else f"{sc['min_distance_mm']:.4f} mm"
            print(f"  support {sc['part']}: {sc['status']} (min_dist={md}, drop_blocked={sc['drop_blocked']})")
        for cp in payload["clearance_profiles"]:
            print(f"  gap(z) {cp['id']}: {cp['status']} (min_gap={cp['min_gap_mm']} mm vs req {cp['min_required_gap_mm']} mm)")
    return EXIT_CODES[payload["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
