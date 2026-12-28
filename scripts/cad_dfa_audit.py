#!/usr/bin/env python3
"""Deterministic 3D CAD DfA / tool-access / grounded support-graph / gap(z) audit on STEP assemblies.

Bridges static "0-collision in final state" CAD checks and physical shop-floor assembly reality
using OpenCASCADE (via FreeCAD Part or OCP/nanocct/build123d):
  1. Static final-state collision check (vol_tol = 1e-6 mm^3), honoring explicit allowed_interferences.
  2. Ordered linear trajectory sweep T_i(s) over FULL [0, distance_mm] against all installed parts
     (including omitted ground_parts) using swept-AABB broad-phase culling, per-obstacle eval
     budgets, tolerance-scaled Lipschitz certification, and exact union-bound + fused swept-volume
     certification (planar/axial-cylinder face prisms and single/multi-face sphere capsules).
     Uncertifiable curved surfaces unresolved at min_substep_mm fail closed as INCONCLUSIVE (exit 1).
     (Linear translations only; rotational/helical/multi-segment paths require CAD kinematics.)
  3. Parametric 3D tool-envelope clearance: coaxial cylinders and exact finite-width swept
     wrench envelopes (including outer handle corner arcs at hypot(outer_r, handle_width/2)).
  4. Grounded directed support graph: requires ground_parts, rejects self-support and floating
     cycles, verifies immediate load-direction bearing engagement within max_settling_mm, and
     flags unverified non-ground parts as INCONCLUSIVE unless explicitly exempted.
  5. Full-axis clearance profile gap(z): combines step-invariant full-window 3D spatial minimum
     clearance inside [z_min, z_max] with emitted per-station profile and conservative kernel_tol_mm.

Fail-closed exit codes:
  0  : PASS (all configured gates passed cleanly)
  1  : INCONCLUSIVE (missing OCCT kernel, OCCT error, uncertifiable curved sweep, or incomplete plan)
  2  : FAIL / REJECT (genuine geometric interference or clearance/support failure)
  3  : WARN / MARGINAL
  64 : USAGE_ERROR (invalid CLI arguments, missing file, invalid JSON, or schema error)

Run with no arguments for a built-in self-test (schema + math always; live 3D OCCT when available).
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import ctypes
import difflib
import fnmatch
import hashlib
import importlib
import json
import math
import numbers
import os
import signal
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import triad_contract as triad_c  # noqa: E402


def _flush_c_stdio() -> None:
    """Flush both Python stdout and libc FILE* buffers so redirected C++/OCCT output never leaks onto a pipe."""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        ctypes.CDLL(None).fflush(None)
    except Exception:
        pass


@contextlib.contextmanager
def _suppress_c_stdout(enabled: bool) -> Any:
    """Redirect low-level fd 1 (C++/OCCT diagnostic prints) to devnull while keeping Python stdout clean for --json."""
    if not enabled:
        yield
        return
    try:
        _flush_c_stdio()
        saved_fd = os.dup(1)
    except OSError:
        yield
        return
    try:
        with open(os.devnull, "wb") as devnull:
            os.dup2(devnull.fileno(), 1)
        yield
    finally:
        try:
            _flush_c_stdio()
            os.dup2(saved_fd, 1)
        finally:
            os.close(saved_fd)

SCHEMA_VERSION = "1.0"
CHECK_NAME = "cad_dfa_audit"
SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schemas" / "assembly_plan.schema.json"
EXIT_CODES = {"PASS": 0, "INCONCLUSIVE": 1, "FAIL": 2, "REJECT": 2, "WARN": 3, "MARGINAL": 3, "USAGE_ERROR": 64}
SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "MARGINAL": 1, "INCONCLUSIVE": 2, "FAIL": 3, "REJECT": 3}

DEFAULT_VOL_TOL_MM3 = 1e-6
DEFAULT_MIN_SUBSTEP_MM = 0.25
DEFAULT_KERNEL_TOL_MM = 1e-6
MAX_SWEEP_EVALS = 2000
MAX_CLEARANCE_STATIONS = 5000
MAX_PAIR_TIMEOUT_RESTARTS = 8
AUDIT_PHASES = (
    "import",
    "validity",
    "detached",
    "static_pairs",
    "trajectory_sweep",
    "tool_access",
    "support_checks",
    "clearance_profiles",
)
BEARING_MECHANISMS = ("contact", "threaded_fastener", "interference_fit")


class _PhaseReporter:
    """Flushed stderr phase logger and line-buffered JSONL progress writer for parent-guarded timeouts."""

    def __init__(self, *, profile_phases: bool = False, progress_file: Path | None = None) -> None:
        self.profile_phases = profile_phases
        self.progress_file = progress_file
        self.timings: dict[str, float] = {}
        self._starts: dict[str, float] = {}
        self._fh = open(progress_file, "a", encoding="utf-8") if progress_file is not None else None

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def emit(self, event: str, **data: Any) -> None:
        if self._fh is not None:
            rec = {"event": event, "t": time.monotonic(), **data}
            try:
                self._fh.write(json.dumps(rec, allow_nan=False) + "\n")
                self._fh.flush()
            except OSError:
                pass

    def phase_start(self, phase: str, detail: str = "") -> None:
        self._starts[phase] = time.perf_counter()
        if self.profile_phases:
            suffix = f" ({detail})" if detail else ""
            print(f"[cad_dfa_audit] phase={phase} start{suffix}", file=sys.stderr, flush=True)
        self.emit("phase_start", phase=phase, detail=detail)

    def phase_end(self, phase: str, detail: str = "") -> float:
        t0 = self._starts.pop(phase, None)
        dt = round(time.perf_counter() - t0, 4) if t0 is not None else 0.0
        self.timings[phase] = round(self.timings.get(phase, 0.0) + dt, 4)
        if self.profile_phases:
            suffix = f" ({detail})" if detail else ""
            print(f"[cad_dfa_audit] phase={phase} done elapsed={dt:.3f}s{suffix}", file=sys.stderr, flush=True)
        self.emit("phase_end", phase=phase, elapsed_s=dt, detail=detail)
        return dt

FREECAD_PROBE_PATHS = (
    "/usr/lib/freecad/lib",
    "/usr/lib/freecad/Ext",
    "/usr/lib64/freecad/lib",
    "/usr/lib/freecad-python3/lib",
    "/usr/share/freecad/lib",
)


class OCCTKernelError(RuntimeError):
    """Raised when an OpenCASCADE geometric operation fails (mapped to INCONCLUSIVE exit 1)."""


class _CLIUsageError(Exception):
    pass


class _JSONFormatError(ValueError):
    pass


class _SilentArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIUsageError(message)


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
    raise _JSONFormatError(f"Non-standard JSON numeric constant not allowed: {val!r}")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _JSONFormatError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _loads_exact(text: str) -> Any:
    try:
        return json.loads(
            text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs
        )
    except json.JSONDecodeError as exc:
        raise _JSONFormatError(str(exc)) from exc


def _worst_status(statuses: list[str]) -> str:
    if not statuses:
        return "INCONCLUSIVE"
    return max(statuses, key=lambda s: SEVERITY_ORDER[s])


def _check_keys(obj: dict[str, Any], allowed: set[str], label: str) -> None:
    extra = sorted(set(obj.keys()) - allowed)
    if not extra:
        return
    allowed_sorted = sorted(allowed)
    hints = []
    for k in extra:
        close = difflib.get_close_matches(k, allowed_sorted, n=1, cutoff=0.5)
        hints.append(f"{k!r} (did you mean {close[0]!r}?)" if close else repr(k))
    raise ValueError(f"{label}: unknown key(s) {', '.join(hints)}; allowed keys: {allowed_sorted}")


def _print_schema() -> int:
    if not SCHEMA_FILE.is_file():
        raise FileNotFoundError(f"Schema file not found: {SCHEMA_FILE}")
    print(SCHEMA_FILE.read_text(encoding="utf-8"), end="")
    return 0


def _is_glob_pattern(name: str) -> bool:
    return any(ch in name for ch in ("*", "?", "["))


def _expand_part_patterns(patterns: list[str], all_parts: list[str], context: str) -> list[str]:
    """Expand exact names (checked first so names like 'Part[1]' match literally) and fnmatch globs (fail-closed)."""
    part_set = set(all_parts)
    out: list[str] = []
    seen: set[str] = set()
    for pat in patterns:
        if pat in part_set:
            if pat not in seen:
                seen.add(pat)
                out.append(pat)
        elif _is_glob_pattern(pat):
            matches = [p for p in all_parts if fnmatch.fnmatchcase(p, pat)]
            if not matches:
                raise ValueError(f"{context}: glob pattern {pat!r} matched 0 loaded STEP parts")
            for m in matches:
                if m not in seen:
                    seen.add(m)
                    out.append(m)
        else:
            raise ValueError(f"{context}: part {pat!r} absent from loaded STEP parts")
    return out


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


def _translate_bb(
    bb: tuple[float, float, float, float, float, float], dx: float, dy: float, dz: float
) -> tuple[float, float, float, float, float, float]:
    return (bb[0] + dx, bb[1] + dy, bb[2] + dz, bb[3] + dx, bb[4] + dy, bb[5] + dz)


def _swept_aabb(
    bb: tuple[float, float, float, float, float, float],
    ax: tuple[float, float, float],
    s0: float,
    s1: float,
) -> tuple[float, float, float, float, float, float]:
    b0 = _translate_bb(bb, ax[0] * s0, ax[1] * s0, ax[2] * s0)
    b1 = _translate_bb(bb, ax[0] * s1, ax[1] * s1, ax[2] * s1)
    return (
        min(b0[0], b1[0]), min(b0[1], b1[1]), min(b0[2], b1[2]),
        max(b0[3], b1[3]), max(b0[4], b1[4]), max(b0[5], b1[5]),
    )


def validate_assembly_plan(plan: dict[str, Any]) -> None:
    """Validate assembly_plan.json strictly (rejects unknown keys and malformed parameters)."""
    if not isinstance(plan, dict):
        raise ValueError("assembly_plan must be a JSON object")
    _check_keys(
        plan,
        {
            "revision",
            "provenance",
            "vol_tol_mm3",
            "min_substep_mm",
            "kernel_tol_mm",
            "allow_static_only",
            "check_disconnected_solids",
            "disconnected_tol_mm",
            "allow_multisolid_parts",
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
    if plan.get("revision") is not None and (not isinstance(plan["revision"], str) or not plan["revision"].strip()):
        raise ValueError("assembly_plan.revision must be a non-empty string or null")
    if plan.get("provenance") is not None:
        triad_c.validate_provenance_map(plan["provenance"], "assembly_plan.provenance")

    if _finite_float(plan.get("vol_tol_mm3", DEFAULT_VOL_TOL_MM3), "vol_tol_mm3") <= 0:
        raise ValueError("vol_tol_mm3 must be > 0")
    if _finite_float(plan.get("min_substep_mm", DEFAULT_MIN_SUBSTEP_MM), "min_substep_mm") <= 0:
        raise ValueError("min_substep_mm must be > 0")
    if _finite_float(plan.get("kernel_tol_mm", DEFAULT_KERNEL_TOL_MM), "kernel_tol_mm") < 0:
        raise ValueError("kernel_tol_mm must be >= 0")
    if "allow_static_only" in plan:
        _require_bool(plan["allow_static_only"], "allow_static_only")
    if "check_disconnected_solids" in plan:
        _require_bool(plan["check_disconnected_solids"], "check_disconnected_solids")
    if _finite_float(plan.get("disconnected_tol_mm", 0.05), "disconnected_tol_mm") < 0:
        raise ValueError("disconnected_tol_mm must be >= 0")
    if "allow_multisolid_parts" in plan:
        amp = plan["allow_multisolid_parts"]
        if not isinstance(amp, list) or not all(isinstance(x, str) and x.strip() for x in amp):
            raise ValueError("allow_multisolid_parts must be a list of non-empty part names or glob patterns")

    if "ground_parts" in plan:
        gp = plan["ground_parts"]
        if not isinstance(gp, list) or not all(isinstance(x, str) and x.strip() for x in gp):
            raise ValueError("ground_parts must be a list of non-empty part names or glob patterns")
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
        _check_keys(
            st,
            {"id", "part", "parts", "approach_vector", "distance_mm", "step_mm", "preassembled", "preassembled_ref"},
            f"assembly_steps[{i}]",
        )
        if "preassembled" in st:
            _require_bool(st["preassembled"], f"assembly_steps[{i}].preassembled")
        if st.get("preassembled_ref") is not None and (
            not isinstance(st["preassembled_ref"], str) or not st["preassembled_ref"].strip()
        ):
            raise ValueError(f"assembly_steps[{i}].preassembled_ref must be a non-empty string")
        has_single = "part" in st and st["part"] is not None
        has_group = "parts" in st and st["parts"] is not None
        if has_single == has_group:
            raise ValueError(f"assembly_steps[{i}] must specify exactly one of 'part' (string) or 'parts' (list)")
        if has_single:
            if not isinstance(st["part"], str) or not st["part"].strip():
                raise ValueError(f"assembly_steps[{i}].part must be a non-empty string")
            part = st["part"].strip()
            if not _is_glob_pattern(part):
                if part in seen_steps:
                    raise ValueError(f"Duplicate part '{part}' in assembly_steps")
                seen_steps.add(part)
        else:
            plist = st["parts"]
            if not isinstance(plist, list) or not plist or not all(isinstance(x, str) and x.strip() for x in plist):
                raise ValueError(f"assembly_steps[{i}].parts must be a non-empty list of part names/globs")
            for p_item in plist:
                p_clean = p_item.strip()
                if not _is_glob_pattern(p_clean):
                    if p_clean in seen_steps:
                        raise ValueError(f"Duplicate part '{p_clean}' in assembly_steps")
                    seen_steps.add(p_clean)
        if "id" in st and st["id"] is not None:
            if not isinstance(st["id"], str) or not st["id"].strip():
                raise ValueError(f"assembly_steps[{i}].id must be a non-empty string")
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
        elif kind == "stepped_cylinder":
            _check_keys(
                tc,
                {"id", "kind", "stage_after_part", "origin_mm", "axis", "segments", "ignore_parts"},
                f"tool_checks[{i}]",
            )
            _vec3(tc.get("origin_mm"), f"tool_checks[{i}].origin_mm")
            _unit_vec3(_vec3(tc.get("axis"), f"tool_checks[{i}].axis"), "axis")
            segs = tc.get("segments")
            if not isinstance(segs, list) or not segs:
                raise ValueError(f"tool_checks[{i}].segments must be a non-empty list of {{radius_mm, length_mm}}")
            for si, seg in enumerate(segs):
                if not isinstance(seg, dict):
                    raise ValueError(f"tool_checks[{i}].segments[{si}] must be an object")
                _check_keys(seg, {"radius_mm", "length_mm"}, f"tool_checks[{i}].segments[{si}]")
                if _finite_float(seg.get("radius_mm"), "radius_mm") <= 0:
                    raise ValueError(f"tool_checks[{i}].segments[{si}].radius_mm must be > 0")
                if _finite_float(seg.get("length_mm"), "length_mm") <= 0:
                    raise ValueError(f"tool_checks[{i}].segments[{si}].length_mm must be > 0")
        elif kind == "line_segment_cylinder":
            _check_keys(
                tc,
                {"id", "kind", "stage_after_part", "start_mm", "end_mm", "radius_mm", "ignore_parts"},
                f"tool_checks[{i}]",
            )
            p0 = _vec3(tc.get("start_mm"), f"tool_checks[{i}].start_mm")
            p1 = _vec3(tc.get("end_mm"), f"tool_checks[{i}].end_mm")
            if math.hypot(p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]) <= 1e-9:
                raise ValueError(f"tool_checks[{i}]: start_mm and end_mm must be distinct points")
            if _finite_float(tc.get("radius_mm"), "radius_mm") <= 0:
                raise ValueError(f"tool_checks[{i}].radius_mm must be > 0")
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
        elif kind == "full_revolution":
            _check_keys(
                tc,
                {
                    "id", "kind", "stage_after_part", "pivot_mm", "axis", "ref_dir",
                    "inner_radius_mm", "outer_radius_mm", "thickness_mm",
                    "handle_width_mm", "axial_travel_mm", "ignore_parts",
                },
                f"tool_checks[{i}]",
            )
            _vec3(tc.get("pivot_mm"), f"tool_checks[{i}].pivot_mm")
            ax = _unit_vec3(_vec3(tc.get("axis"), f"tool_checks[{i}].axis"), "axis")
            if tc.get("ref_dir") is not None:
                _orthonormal_basis(ax, _vec3(tc["ref_dir"], f"tool_checks[{i}].ref_dir"))
            ri = _finite_float(tc.get("inner_radius_mm", 0.0), "inner_radius_mm")
            ro = _finite_float(tc.get("outer_radius_mm"), "outer_radius_mm")
            th = _finite_float(tc.get("thickness_mm"), "thickness_mm")
            hw = _finite_float(tc.get("handle_width_mm", 0.0), "handle_width_mm")
            at = _finite_float(tc.get("axial_travel_mm", 0.0), "axial_travel_mm")
            if ri < 0 or ro <= ri or th <= 0 or hw < 0 or at < 0:
                raise ValueError(f"tool_checks[{i}] invalid full_revolution dimensions")
        else:
            raise ValueError(
                f"tool_checks[{i}].kind must be one of "
                "['cylinder', 'full_revolution', 'line_segment_cylinder', 'stepped_cylinder', 'wrench_arc']"
            )

    for i, sc in enumerate(plan.get("support_checks", [])):
        if not isinstance(sc, dict):
            raise ValueError(f"support_checks[{i}] must be an object")
        _check_keys(
            sc,
            {
                "part", "supported_by", "contact_tol_mm", "drop_axis", "max_settling_mm",
                "bearing_mechanism", "verification_ref",
            },
            f"support_checks[{i}]",
        )
        bm = sc.get("bearing_mechanism", "contact")
        if bm not in BEARING_MECHANISMS:
            raise ValueError(
                f"support_checks[{i}].bearing_mechanism must be one of {list(BEARING_MECHANISMS)}"
            )
        if sc.get("verification_ref") is not None and (
            not isinstance(sc["verification_ref"], str) or not sc["verification_ref"].strip()
        ):
            raise ValueError(f"support_checks[{i}].verification_ref must be a non-empty string")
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

    seen_prof_ids: set[str] = set()
    axis_names = {"x", "y", "z"}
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
        cp_id = cp["id"].strip()
        if cp_id in seen_prof_ids:
            raise ValueError(f"Duplicate clearance_profiles id {cp_id!r}")
        seen_prof_ids.add(cp_id)
        for grp in ("group_a", "group_b"):
            g = cp.get(grp)
            if not isinstance(g, list) or not g or not all(isinstance(x, str) and x.strip() for x in g):
                raise ValueError(f"clearance_profiles[{i}].{grp} must be a non-empty list of part names")
        raw_ax = cp.get("axis", "z")
        if not (isinstance(raw_ax, str) and raw_ax.lower() in axis_names):
            _unit_vec3(_vec3(raw_ax, f"clearance_profiles[{i}].axis"), "axis")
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


def _wrench_corner_arcs(
    outer_r: float, start_angle_deg: float, arc_deg: float, handle_width: float
) -> list[tuple[float, float, float]]:
    """Return exact (outer_radius, start_deg, sweep_deg) annular sectors needed for finite-width handle sweep."""
    if handle_width <= 0.0:
        return [(outer_r, start_angle_deg, arc_deg)]
    r_corner = math.hypot(outer_r, handle_width / 2.0)
    if arc_deg >= 360.0:
        return [(r_corner, start_angle_deg, 360.0)]
    alpha = math.degrees(math.atan2(handle_width / 2.0, outer_r))
    if arc_deg + 2.0 * alpha >= 360.0:
        return [(r_corner, start_angle_deg, 360.0)]
    if arc_deg >= 2.0 * alpha:
        return [(r_corner, start_angle_deg - alpha, arc_deg + 2.0 * alpha)]
    return [
        (outer_r, start_angle_deg, arc_deg),
        (r_corner, start_angle_deg - alpha, arc_deg),
        (r_corner, start_angle_deg + alpha, arc_deg),
    ]


def _evaluate_swept_pieces_exact(
    backend: Any,
    pieces: list[Any],
    obs: Any,
    obs_bb: tuple[float, float, float, float, float, float],
    vol_tol: float,
    pad: float,
) -> float:
    """Exact non-additive-safe union volume of (U_i P_i) ∩ obs using union bound + selective fuse.

    - Fast FAIL if any single piece overlaps > vol_tol.
    - Fast PASS (0 fuses) if sum(ov_i) <= vol_tol (exact union bound).
    - Selective Boolean fuse of positive intersection chunks ONLY when max(ov_i) <= vol_tol < sum(ov_i)
      (eliminates both seam-split false-PASS and hemisphere/prism double-counting false-FAIL!).
    """
    sum_ov = 0.0
    pos_chunks: list[Any] = []
    for piece in pieces:
        if not _aabb_overlap(backend.bbox(piece), obs_bb, pad):
            continue
        inter, ov = backend._common_solid_and_volume(piece, obs)
        if ov > vol_tol:
            return ov
        if ov > 0.0 and inter is not None:
            sum_ov += ov
            pos_chunks.append(inter)
    if sum_ov <= vol_tol or len(pos_chunks) <= 1:
        return sum_ov
    fused = pos_chunks[0]
    for ch in pos_chunks[1:]:
        fused = backend.fuse(fused, ch)
    return backend._solid_volume(fused)


class _FreeCADBackend:
    name = "freecad"

    def __init__(self, fc_mod: Any, part_mod: Any, import_mod: Any) -> None:
        self.FreeCAD = fc_mod
        self.Part = part_mod
        self.Import = import_mod
        self.bop_warning_count = 0

    def is_valid_solid(self, sh: Any) -> tuple[bool, str | None]:
        if sh is None or sh.isNull() or not sh.Solids:
            return False, "contains no valid solid"
        if hasattr(sh, "isValid") and not sh.isValid():
            return False, "invalid B-Rep topology"
        return True, None

    def _validate_solid(self, sh: Any, label: str) -> Any:
        ok, why = self.is_valid_solid(sh)
        if not ok:
            raise OCCTKernelError(f"Loaded part '{label}' has {why}")
        return sh

    def load_step(self, step_path: Path, *, validate: bool = True) -> dict[str, Any]:
        doc_name = f"mechdfx_step_{abs(hash(str(step_path))) % 10_000_000}"
        doc_pref = None
        old_dup_labels = None
        try:
            doc_pref = self.FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Document")
            old_dup_labels = bool(doc_pref.GetBool("DuplicateLabels", False))
            doc_pref.SetBool("DuplicateLabels", True)
        except Exception:
            doc_pref = None
        doc = self.FreeCAD.newDocument(doc_name)
        try:
            try:
                self.Import.insert(str(step_path), doc.Name)
            except Exception as exc:
                raise OCCTKernelError(f"FreeCAD failed to read STEP file '{step_path}': {exc}") from exc
            raw_items: list[tuple[str, Any]] = []

            def resolve_leaf(root: Any, obj: Any, sub_prefix: str, label: str) -> None:
                try:
                    if sub_prefix and hasattr(self.Part, "getShape"):
                        sh = self.Part.getShape(root, sub_prefix)
                    elif sub_prefix and hasattr(root, "getSubObject"):
                        pl = root.getSubObject(sub_prefix, retType=3)
                        sh = obj.Shape.copy()
                        if pl is not None and not pl.isIdentity():
                            sh.transformShape(pl.toMatrix(), True)
                    else:
                        sh = obj.Shape.copy()
                except Exception as exc:
                    raise OCCTKernelError(f"Failed resolving world shape for '{label}': {exc}") from exc
                if sh.isNull() or not sh.Solids:
                    return
                raw_items.append((label, self._validate_solid(sh, label) if validate else sh))

            def walk(root: Any, obj: Any, sub_prefix: str, visited: set[str]) -> None:
                tid = getattr(obj, "TypeId", "")
                if tid in ("App::Origin", "App::Line", "App::Plane", "App::Point"):
                    return
                if tid in ("App::Part", "App::DocumentObjectGroup"):
                    for ch in getattr(obj, "Group", None) or []:
                        walk(root, ch, f"{sub_prefix}{ch.Name}.", visited)
                    return
                if tid == "App::LinkGroup":
                    for ch in getattr(obj, "ElementList", None) or []:
                        walk(root, ch, f"{sub_prefix}{ch.Name}.", visited)
                    return
                if tid == "App::Link":
                    elms = getattr(obj, "ElementList", None) or []
                    if elms:
                        for idx, ch in enumerate(elms):
                            walk(root, ch, f"{sub_prefix}{idx}.", visited)
                        return
                    linked = getattr(obj, "LinkedObject", None)
                    if linked is None:
                        return
                    if linked.Name in visited:
                        return
                    ltid = getattr(linked, "TypeId", "")
                    if ltid in ("App::Part", "App::DocumentObjectGroup", "App::LinkGroup", "App::Link"):
                        walk(root, linked, sub_prefix, visited | {linked.Name})
                    else:
                        lbl = (obj.Label or linked.Label or obj.Name).strip()
                        resolve_leaf(root, linked, sub_prefix, lbl)
                    return
                if tid == "Part::Compound" and (getattr(obj, "Links", None) or []):
                    for ch in obj.Links:
                        walk(root, ch, f"{sub_prefix}{ch.Name}.", visited)
                    return
                if hasattr(obj, "Shape") and not obj.Shape.isNull() and obj.Shape.Solids:
                    lbl = (obj.Label or obj.Name).strip()
                    resolve_leaf(root, obj, sub_prefix, lbl)

            roots = [o for o in doc.Objects if not getattr(o, "InList", [])]
            for r in roots:
                walk(r, r, "", {r.Name})
            return _allocate_unique_labels(raw_items)
        finally:
            self.FreeCAD.closeDocument(doc.Name)
            if doc_pref is not None and old_dup_labels is not None:
                try:
                    doc_pref.SetBool("DuplicateLabels", old_dup_labels)
                except Exception:
                    pass

    def extract_solids(self, shape: Any) -> list[Any]:
        return list(shape.Solids) if (shape is not None and not shape.isNull()) else []

    def mass_properties(self, shape: Any) -> dict[str, Any]:
        solids = self.extract_solids(shape)
        if not solids:
            raise OCCTKernelError("Shape contains no solids for mass properties")
        vol = sum(float(s.Volume) for s in solids)
        if not math.isfinite(vol) or vol <= 0.0:
            raise OCCTKernelError(f"Non-positive volume for mass properties: {vol}")
        cx = sum(float(s.CenterOfMass.x) * float(s.Volume) for s in solids) / vol
        cy = sum(float(s.CenterOfMass.y) * float(s.Volume) for s in solids) / vol
        cz = sum(float(s.CenterOfMass.z) * float(s.Volume) for s in solids) / vol
        return {
            "volume_mm3": round(vol, 6),
            "cog_mm": [round(cx, 4), round(cy, 4), round(cz, 4)],
            "bbox_mm": [float(v) for v in self.bbox(shape)],
            "solid_count": len(solids),
        }

    def load_single_step_shape(self, step_path: Path, *, validate: bool = True) -> Any:
        sh = self.Part.Shape()
        try:
            sh.read(str(step_path))
        except Exception as exc:
            raise OCCTKernelError(f"FreeCAD failed to read STEP shape '{step_path}': {exc}") from exc
        return self._validate_solid(sh, step_path.name) if validate else sh

    def max_tolerance(self, shape: Any) -> float:
        try:
            tol = float(shape.getTolerance(1))
            if math.isfinite(tol) and tol >= 0.0:
                return tol
        except Exception:
            pass
        return 1e-7

    def bbox(self, shape: Any) -> tuple[float, float, float, float, float, float]:
        if hasattr(shape, "optimalBoundingBox"):
            try:
                bb = shape.optimalBoundingBox(False, True)
                return (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)
            except Exception:
                pass
        bb = shape.BoundBox
        return (bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)

    def translate(self, shape: Any, dx: float, dy: float, dz: float) -> Any:
        cp = shape.copy()
        cp.translate(self.FreeCAD.Vector(dx, dy, dz))
        return cp

    def _solid_volume(self, shape: Any) -> float:
        if shape.isNull() or not shape.Solids:
            return 0.0
        vol = float(shape.Volume)
        if not math.isfinite(vol) or vol < -1e-9:
            raise OCCTKernelError(f"OCCT returned non-finite/negative volume: {vol}")
        return max(0.0, vol)

    def _common_solid_and_volume(self, a: Any, b: Any) -> tuple[Any | None, float]:
        try:
            inter = a.common(b)
        except Exception as exc:
            raise OCCTKernelError(f"OCCT Boolean common() failed: {exc}") from exc
        if inter.isNull() or not inter.Solids:
            return None, 0.0
        if hasattr(inter, "isValid") and not inter.isValid():
            raise OCCTKernelError("OCCT Boolean common() produced invalid B-Rep solid")
        return inter, self._solid_volume(inter)

    def common_volume(self, a: Any, b: Any) -> float:
        _, vol = self._common_solid_and_volume(a, b)
        return vol

    def common_shape(self, a: Any, b: Any, min_vol: float = 1e-12) -> Any | None:
        inter, vol = self._common_solid_and_volume(a, b)
        return inter if (inter is not None and vol > min_vol) else None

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
        self,
        shape: Any,
        obs: Any,
        axis: tuple[float, float, float],
        ds: float,
        vol_tol: float,
        obs_bb: tuple[float, float, float, float, float, float] | None = None,
        pad: float = 1e-4,
    ) -> float | None:
        """Exact swept intersection volume over [0, ds] along unit axis for certifiable B-Rep faces."""
        faces = list(shape.Faces)
        if not faces:
            return None
        obb = self.bbox(obs) if obs_bb is None else obs_bb

        # Single- or multi-face full sphere (e.g. two fused hemispheres) -> exact swept capsule
        if len(shape.Solids) == 1 and all(type(f.Surface).__name__ == "Sphere" for f in faces):
            s0 = faces[0].Surface
            c0 = (float(s0.Center.x), float(s0.Center.y), float(s0.Center.z))
            r0 = float(s0.Radius)
            tol_c = max(1e-5, 2.0 * self.max_tolerance(shape))
            if r0 > 0.0 and all(
                math.hypot(float(f.Surface.Center.x) - c0[0], float(f.Surface.Center.y) - c0[1], float(f.Surface.Center.z) - c0[2]) <= tol_c
                and abs(float(f.Surface.Radius) - r0) <= tol_c
                for f in faces[1:]
            ):
                expected_vol = (4.0 / 3.0) * math.pi * (r0 ** 3)
                actual_vol = self._solid_volume(shape)
                if abs(actual_vol - expected_vol) <= max(vol_tol, 1e-4 * expected_vol):
                    c1 = (c0[0] + axis[0] * ds, c0[1] + axis[1] * ds, c0[2] + axis[2] * ds)
                    pieces = [self.make_sphere(r0, c0), self.make_sphere(r0, c1)]
                    if ds > 1e-7:
                        pieces.append(self.make_cylinder(c0, axis, r0, ds))
                    return _evaluate_swept_pieces_exact(self, pieces, obs, obb, vol_tol, pad)
            return None

        # Verify ALL faces are planar or strictly axial cylinders before certifying!
        prisms_to_check = []
        fc_vec = self.FreeCAD.Vector(axis[0] * ds, axis[1] * ds, axis[2] * ds)
        for f in faces:
            sname = type(f.Surface).__name__
            if sname == "Plane":
                fa = f.Surface.Axis
                f_ax = _unit_vec3((float(fa.x), float(fa.y), float(fa.z)), "face_normal")
                if abs(_dot3(f_ax, axis)) <= 1e-9:
                    continue
                prisms_to_check.append(f)
            elif sname == "Cylinder":
                ca = f.Surface.Axis
                c_ax = _unit_vec3((float(ca.x), float(ca.y), float(ca.z)), "cyl_axis")
                if abs(_dot3(c_ax, axis)) >= 1.0 - 1e-7:
                    continue
                return None
            else:
                return None

        pieces = [shape]
        for f in prisms_to_check:
            try:
                prism = f.extrude(fc_vec)
            except Exception:
                return None
            if prism.isNull() or not prism.Solids or not prism.isValid():
                return None
            pieces.append(prism)
        return _evaluate_swept_pieces_exact(self, pieces, obs, obb, vol_tol, pad)

    def make_box(self, dx: float, dy: float, dz: float, origin: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self.Part.makeBox(dx, dy, dz, self.FreeCAD.Vector(*origin))

    def make_sphere(self, radius: float, center: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self.Part.makeSphere(radius, self.FreeCAD.Vector(*center))

    def fuse(self, a: Any, b: Any) -> Any:
        try:
            res = a.fuse(b)
        except Exception as exc:
            raise OCCTKernelError(f"OCCT Fuse failed: {exc}") from exc
        if res.isNull() or (res.Solids and hasattr(res, "isValid") and not res.isValid()):
            raise OCCTKernelError("OCCT Fuse produced invalid B-Rep solid")
        return res

    def cut(self, a: Any, b: Any) -> Any:
        try:
            res = a.cut(b)
        except Exception as exc:
            raise OCCTKernelError(f"OCCT Cut failed: {exc}") from exc
        if res.isNull() or (res.Solids and hasattr(res, "isValid") and not res.isValid()):
            raise OCCTKernelError("OCCT Cut produced invalid B-Rep solid")
        return res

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
            solid = sec if solid is None else self.fuse(solid, sec)
        assert solid is not None

        if handle_width > 0.0 and arc_deg < 360.0:
            for edge_ang in (start_angle_deg, start_angle_deg + arc_deg):
                extr, pts = _make_handle_box_pts(
                    pivot, axis, ref_dir, edge_ang, inner_r, outer_r, thickness, handle_width
                )
                vecs = [self.FreeCAD.Vector(*p) for p in pts] + [self.FreeCAD.Vector(*pts[0])]
                cap_face = self.Part.Face(self.Part.makePolygon(vecs))
                cap_solid = cap_face.extrude(self.FreeCAD.Vector(*extr))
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

        def _opt_imp(sub: str):
            try:
                return importlib.import_module(f"{occt_root}.{sub}")
            except Exception:
                return None

        self.occt_root = occt_root
        self.bop_warning_count = 0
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
        self._BRep_Tool = getattr(_opt_imp("BRep"), "BRep_Tool", None)
        sa = _opt_imp("ShapeAnalysis")
        self._ShapeTol = getattr(sa, "ShapeAnalysis_ShapeTolerance", None) if sa else None
        ga = _imp("GeomAbs")
        self._GeomAbs_Plane = ga.GeomAbs_Plane
        self._GeomAbs_Cylinder = ga.GeomAbs_Cylinder
        self._GeomAbs_Sphere = ga.GeomAbs_Sphere
        td = _imp("TopoDS")
        self._to_face = (
            getattr(getattr(td, "TopoDS", None), "Face_s", None)
            or getattr(getattr(td, "TopoDS", None), "Face", None)
            or td.Face
        )
        self._Dist = _imp("BRepExtrema").BRepExtrema_DistShapeShape
        ext_mod = _opt_imp("Extrema")
        self._ExtFlag_MIN = getattr(ext_mod, "Extrema_ExtFlag_MIN", None) if ext_mod else None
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
        iface = _opt_imp("Interface")
        self._Interface_Static = getattr(iface, "Interface_Static", None) if iface else None
        ifs = _opt_imp("IFSelect")
        self._IFSelect_RetDone = getattr(ifs, "IFSelect_RetDone", 1) if ifs else 1
        ta = _imp("TopAbs")
        self._TopAbs_SOLID = ta.TopAbs_SOLID
        self._TopAbs_FACE = ta.TopAbs_FACE
        self._TopAbs_EDGE = ta.TopAbs_EDGE
        self._TopAbs_VERTEX = ta.TopAbs_VERTEX
        self._Explorer = _imp("TopExp").TopExp_Explorer
        self._imp_opt = _opt_imp

    def _lock_mm_units(self, reader: Any = None, doc: Any = None) -> None:
        """Enforce millimeter units across OCCT 7.5 and OCCT 7.6+ STEP / XCAF readers."""
        if self._Interface_Static is not None:
            setter = getattr(self._Interface_Static, "SetCVal_s", None) or getattr(self._Interface_Static, "SetCVal", None)
            if setter is not None:
                setter("xstep.cascade.unit", "MM")
        if reader is not None:
            inner = reader.ChangeReader() if hasattr(reader, "ChangeReader") else reader
            if hasattr(inner, "SetSystemLengthUnit"):
                inner.SetSystemLengthUnit(1.0)
        if doc is not None:
            xd = self._imp_opt("XCAFDoc")
            um = self._imp_opt("UnitsMethods")
            if xd is not None:
                dt = getattr(xd, "XCAFDoc_DocumentTool", None)
                set_lu = getattr(dt, "SetLengthUnit_s", None) or getattr(dt, "SetLengthUnit", None)
                if set_lu is not None:
                    mm_enum = (
                        getattr(um, "UnitsMethods_LengthUnit_Millimeter", None)
                        or getattr(um, "UnitsMethods_LengthUnit_Millimetre", None)
                        if um is not None
                        else None
                    )
                    if mm_enum is not None:
                        set_lu(doc, 1.0, mm_enum)
                    else:
                        set_lu(doc, 0.001)

    def _solid_volume(self, shape: Any) -> float:
        if not self._has_solids(shape):
            return 0.0
        props = self._GProps()
        self._BRepGProp.VolumeProperties_s(shape, props)
        vol = float(props.Mass())
        if not math.isfinite(vol) or vol < -1e-9:
            raise OCCTKernelError(f"OCCT VolumeProperties returned invalid mass: {vol}")
        return max(0.0, vol)

    def _has_solids(self, shape: Any) -> bool:
        exp = self._Explorer(shape, self._TopAbs_SOLID)
        return bool(exp.More())

    def _count_solids(self, shape: Any) -> int:
        n = 0
        exp = self._Explorer(shape, self._TopAbs_SOLID)
        while exp.More():
            n += 1
            exp.Next()
        return n

    def extract_solids(self, shape: Any) -> list[Any]:
        out = []
        exp = self._Explorer(shape, self._TopAbs_SOLID)
        while exp.More():
            out.append(exp.Current())
            exp.Next()
        return out

    def mass_properties(self, shape: Any) -> dict[str, Any]:
        solids = self.extract_solids(shape)
        if not solids:
            raise OCCTKernelError("Shape contains no solids for mass properties")
        props = self._GProps()
        self._BRepGProp.VolumeProperties_s(shape, props)
        vol = float(props.Mass())
        if not math.isfinite(vol) or vol <= 0.0:
            raise OCCTKernelError(f"OCCT VolumeProperties returned invalid volume: {vol}")
        com = props.CentreOfMass()
        return {
            "volume_mm3": round(vol, 6),
            "cog_mm": [round(float(com.X()), 4), round(float(com.Y()), 4), round(float(com.Z()), 4)],
            "bbox_mm": [float(v) for v in self.bbox(shape)],
            "solid_count": len(solids),
        }

    def is_valid_solid(self, shape: Any) -> tuple[bool, str | None]:
        if not self._has_solids(shape):
            return False, "contains no solids"
        if not self._Analyzer(shape).IsValid():
            return False, "invalid B-Rep topology"
        return True, None

    def _validate_solid(self, shape: Any, label: str) -> Any:
        ok, why = self.is_valid_solid(shape)
        if not ok:
            raise OCCTKernelError(f"Loaded part '{label}' has {why}")
        return shape

    def max_tolerance(self, shape: Any) -> float:
        if self._BRep_Tool is not None:
            fn = getattr(self._BRep_Tool, "MaxTolerance_s", None) or getattr(self._BRep_Tool, "MaxTolerance", None)
            if fn is not None:
                try:
                    tols = [float(fn(shape, t)) for t in (self._TopAbs_VERTEX, self._TopAbs_EDGE, self._TopAbs_FACE)]
                    mx = max(t for t in tols if math.isfinite(t) and t >= 0.0)
                    return mx
                except Exception:
                    pass
        if self._ShapeTol is not None:
            try:
                st = self._ShapeTol()
                val = float(st.Tolerance(shape, 1))
                if math.isfinite(val) and val >= 0.0:
                    return val
            except Exception:
                pass
        return 1e-7

    def _load_step_xcaf(self, step_path: Path, *, validate: bool = True) -> dict[str, Any] | None:
        """Canonical direct STEPCAFControl_Reader + XCAFDoc_ShapeTool loader (preserves names, placements & mm units)."""
        scc = self._imp_opt("STEPCAFControl")
        xd = self._imp_opt("XCAFDoc")
        tds = self._imp_opt("TDocStd")
        tc = self._imp_opt("TCollection")
        tdata = self._imp_opt("TDataStd")
        tdf = self._imp_opt("TDF")
        tl = self._imp_opt("TopLoc")
        nc = self._imp_opt("NCollection")
        if not all((scc, xd, tds, tc, tdata, tdf, tl)):
            return None

        seq_cls = getattr(tdf, "TDF_LabelSequence", None) or (
            getattr(nc, "NCollection_Sequence__TDF_Label", None) if nc else None
        )
        if seq_cls is None:
            return None

        self._lock_mm_units()
        doc = tds.TDocStd_Document(tc.TCollection_ExtendedString("MDTV-XCAF"))
        self._lock_mm_units(doc=doc)
        reader = scc.STEPCAFControl_Reader()
        if hasattr(reader, "SetNameMode"):
            reader.SetNameMode(True)
        self._lock_mm_units(reader=reader)
        status = reader.ReadFile(str(step_path))
        if status != self._IFSelect_RetDone and status != 1:
            raise OCCTKernelError(f"OCCT STEPCAFControl_Reader failed to read {step_path}")
        self._lock_mm_units(reader=reader)
        if not reader.Transfer(doc):
            raise OCCTKernelError(f"OCCT STEPCAFControl_Reader Transfer failed for {step_path}")

        dt = xd.XCAFDoc_DocumentTool
        stool_fn = getattr(dt, "ShapeTool_s", None) or getattr(dt, "ShapeTool")
        stool = stool_fn(doc.Main())
        st_cls = xd.XCAFDoc_ShapeTool

        def _call(name: str, *args: Any) -> Any:
            fn = getattr(st_cls, f"{name}_s", None) or getattr(stool, name)
            return fn(*args)

        name_cls = tdata.TDataStd_Name
        name_guid = (getattr(name_cls, "GetID_s", None) or getattr(name_cls, "GetID"))()

        def get_name(lbl: Any) -> str:
            try:
                ok, att = lbl.FindAttribute(name_guid)
                if ok and att is not None:
                    return str(att.Get().ToExtString()).strip()
            except TypeError:
                att = name_cls()
                if lbl.FindAttribute(name_guid, att):
                    return str(att.Get().ToExtString()).strip()
            return ""

        raw_items: list[tuple[str, Any]] = []

        def walk(lbl: Any, acc_loc: Any, inst_name: str = "") -> None:
            if _call("IsReference", lbl):
                loc = _call("GetLocation", lbl)
                ref = tdf.TDF_Label()
                if _call("GetReferredShape", lbl, ref):
                    nm = get_name(lbl) or inst_name
                    walk(ref, acc_loc.Multiplied(loc), nm)
                return
            if _call("IsAssembly", lbl):
                comps = seq_cls()
                _call("GetComponents", lbl, comps)
                for i in range(1, comps.Length() + 1):
                    walk(comps.Value(i), acc_loc, "")
                return
            sh = _call("GetShape", lbl)
            if sh is None or not self._has_solids(sh):
                return
            if not acc_loc.IsIdentity():
                sh = sh.Moved(acc_loc)
            nm = inst_name or get_name(lbl) or "solid"
            raw_items.append((nm, self._validate_solid(sh, nm) if validate else sh))

        free_seq = seq_cls()
        stool.GetFreeShapes(free_seq)
        for i in range(1, free_seq.Length() + 1):
            walk(free_seq.Value(i), tl.TopLoc_Location(), "")
        return _allocate_unique_labels(raw_items) if raw_items else None

    def load_step(self, step_path: Path, *, validate: bool = True) -> dict[str, Any]:
        # 1. Canonical direct XCAF loader (preserves names, nested placements & locked mm units)
        xcaf_shapes = self._load_step_xcaf(step_path, validate=validate)
        if xcaf_shapes:
            return xcaf_shapes

        # 2. Optional build123d fallback (safe parent-solid check: never emit TopAbs_COMPOUND with children)
        try:
            self._lock_mm_units()
            from build123d import import_step

            asm = import_step(str(step_path))
            raw_items: list[tuple[str, Any]] = []

            def walk(node: Any) -> None:
                children = list(getattr(node, "children", None) or [])
                wrapped = getattr(node, "wrapped", None)
                if children:
                    if wrapped is not None and wrapped.ShapeType() == self._TopAbs_SOLID:
                        gloc = getattr(node, "global_location", None)
                        lloc = getattr(node, "location", None)
                        wsh = node.moved(gloc * lloc.inverse()).wrapped if (gloc and lloc) else wrapped
                        lbl = (getattr(node, "label", "") or "solid").strip()
                        raw_items.append((lbl, self._validate_solid(wsh, lbl) if validate else wsh))
                    for ch in children:
                        walk(ch)
                    return
                if wrapped is None or not self._has_solids(wrapped):
                    return
                gloc = getattr(node, "global_location", None)
                lloc = getattr(node, "location", None)
                if gloc is not None and lloc is not None:
                    wrapped = node.moved(gloc * lloc.inverse()).wrapped
                lbl = (getattr(node, "label", "") or "solid").strip()
                raw_items.append((lbl, self._validate_solid(wrapped, lbl) if validate else wrapped))

            walk(asm)
            if raw_items:
                return _allocate_unique_labels(raw_items)
        except OCCTKernelError:
            raise
        except ImportError:
            pass
        except Exception as exc:
            raise OCCTKernelError(f"build123d STEP import failed: {exc}") from exc

        # 3. Minimal STEPControl_Reader fallback (locked to mm)
        self._lock_mm_units()
        reader = self._STEPReader()
        self._lock_mm_units(reader=reader)
        status = reader.ReadFile(str(step_path))
        if status != self._IFSelect_RetDone and status != 1:
            raise OCCTKernelError(f"OCP STEPControl_Reader failed to read {step_path}")
        self._lock_mm_units(reader=reader)
        reader.TransferRoots()
        root = reader.OneShape()
        exp = self._Explorer(root, self._TopAbs_SOLID)
        raw_items = []
        idx = 0
        while exp.More():
            key = f"solid_{idx}"
            raw_items.append((key, self._validate_solid(exp.Current(), key) if validate else exp.Current()))
            idx += 1
            exp.Next()
        return _allocate_unique_labels(raw_items)

    def load_single_step_shape(self, step_path: Path, *, validate: bool = True) -> Any:
        self._lock_mm_units()
        reader = self._STEPReader()
        self._lock_mm_units(reader=reader)
        status = reader.ReadFile(str(step_path))
        if status != self._IFSelect_RetDone and status != 1:
            raise OCCTKernelError(f"OCP STEPControl_Reader failed to read {step_path}")
        self._lock_mm_units(reader=reader)
        reader.TransferRoots()
        one = reader.OneShape()
        return self._validate_solid(one, step_path.name) if validate else one

    def bbox(self, shape: Any) -> tuple[float, float, float, float, float, float]:
        box = self._Bnd_Box()
        opt = getattr(self._BRepBndLib, "AddOptimal_s", None) or getattr(self._BRepBndLib, "AddOptimal", None)
        if opt is not None:
            opt(shape, box, False, True)
        else:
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

    def _run_bop(self, op_cls: Any, a: Any, b: Any, name: str) -> Any:
        try:
            op = op_cls(a, b)
            if hasattr(op, "SetNonDestructive"):
                op.SetNonDestructive(True)
            op.Build()
        except Exception as exc:
            raise OCCTKernelError(f"OCCT {name} raised: {exc}") from exc
        if not op.IsDone() or (hasattr(op, "HasErrors") and op.HasErrors()):
            raise OCCTKernelError(f"OCCT {name} failed (IsDone={op.IsDone()})")
        if hasattr(op, "HasWarnings") and op.HasWarnings():
            self.bop_warning_count += 1
        sh = op.Shape()
        if self._has_solids(sh) and not self._Analyzer(sh).IsValid():
            raise OCCTKernelError(f"OCCT {name} produced invalid B-Rep solid")
        return sh

    def _common_solid_and_volume(self, a: Any, b: Any) -> tuple[Any | None, float]:
        sh = self._run_bop(self._Common, a, b, "BRepAlgoAPI_Common")
        if not self._has_solids(sh):
            return None, 0.0
        return sh, self._solid_volume(sh)

    def common_volume(self, a: Any, b: Any) -> float:
        _, vol = self._common_solid_and_volume(a, b)
        return vol

    def common_shape(self, a: Any, b: Any, min_vol: float = 1e-12) -> Any | None:
        sh, vol = self._common_solid_and_volume(a, b)
        return sh if (sh is not None and vol > min_vol) else None

    def min_distance(self, a: Any, b: Any) -> tuple[float, tuple[float, float, float], tuple[float, float, float]]:
        try:
            d = self._Dist()
            d.LoadS1(a)
            d.LoadS2(b)
            if self._ExtFlag_MIN is not None and hasattr(d, "SetFlag"):
                d.SetFlag(self._ExtFlag_MIN)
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
        self,
        shape: Any,
        obs: Any,
        axis: tuple[float, float, float],
        ds: float,
        vol_tol: float,
        obs_bb: tuple[float, float, float, float, float, float] | None = None,
        pad: float = 1e-4,
    ) -> float | None:
        faces = []
        exp = self._Explorer(shape, self._TopAbs_FACE)
        while exp.More():
            faces.append(self._to_face(exp.Current()))
            exp.Next()
        if not faces:
            return None
        obb = self.bbox(obs) if obs_bb is None else obs_bb

        # Single- or multi-face full sphere -> exact swept capsule
        ads = [self._BRepAdaptor_Surface(f) for f in faces]
        if self._count_solids(shape) == 1 and all(ad.GetType() == self._GeomAbs_Sphere for ad in ads):
            sp0 = ads[0].Sphere()
            loc0 = sp0.Location()
            c0 = (float(loc0.X()), float(loc0.Y()), float(loc0.Z()))
            r0 = float(sp0.Radius())
            tol_c = max(1e-5, 2.0 * self.max_tolerance(shape))
            if r0 > 0.0 and all(
                math.hypot(
                    float(ad.Sphere().Location().X()) - c0[0],
                    float(ad.Sphere().Location().Y()) - c0[1],
                    float(ad.Sphere().Location().Z()) - c0[2],
                ) <= tol_c
                and abs(float(ad.Sphere().Radius()) - r0) <= tol_c
                for ad in ads[1:]
            ):
                expected_vol = (4.0 / 3.0) * math.pi * (r0 ** 3)
                actual_vol = self._solid_volume(shape)
                if abs(actual_vol - expected_vol) <= max(vol_tol, 1e-4 * expected_vol):
                    c1 = (c0[0] + axis[0] * ds, c0[1] + axis[1] * ds, c0[2] + axis[2] * ds)
                    pieces = [self.make_sphere(r0, c0), self.make_sphere(r0, c1)]
                    if ds > 1e-7:
                        pieces.append(self.make_cylinder(c0, axis, r0, ds))
                    return _evaluate_swept_pieces_exact(self, pieces, obs, obb, vol_tol, pad)
            return None

        prisms_to_check = []
        for f, ad in zip(faces, ads):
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

        pieces = [shape]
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
            pieces.append(prism)
        return _evaluate_swept_pieces_exact(self, pieces, obs, obb, vol_tol, pad)

    def make_box(self, dx: float, dy: float, dz: float, origin: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self._MakeBox(self._gp_Pnt(*origin), dx, dy, dz).Shape()

    def make_sphere(self, radius: float, center: tuple[float, float, float] = (0, 0, 0)) -> Any:
        return self._MakeSphere(self._gp_Pnt(*center), radius).Shape()

    def fuse(self, a: Any, b: Any) -> Any:
        return self._run_bop(self._Fuse, a, b, "BRepAlgoAPI_Fuse")

    def cut(self, a: Any, b: Any) -> Any:
        return self._run_bop(self._Cut, a, b, "BRepAlgoAPI_Cut")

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
    """Return an active OCCT backend (prefers OCP/nanocct direct XCAF, then FreeCAD Part), or None."""
    order = ["ocp", "freecad"] if preferred == "auto" else [preferred]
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


def _check_disconnected_solids(backend: Any, shape: Any, contact_tol: float = 0.05) -> dict[str, Any]:
    """Detect if a single named STEP body splits into >1 geometrically disconnected solids."""
    solids = backend.extract_solids(shape)
    n = len(solids)
    if n <= 1:
        return {"solid_count": n, "component_count": n, "disconnected": False, "min_component_gap_mm": None}
    sbbs = [backend.bbox(s) for s in solids]
    adj: list[list[int]] = [[] for _ in range(n)]
    pair_gaps: dict[tuple[int, int], float] = {}
    pad = contact_tol + 1e-4
    for i in range(n):
        for j in range(i + 1, n):
            if _aabb_overlap(sbbs[i], sbbs[j], pad):
                d_val, _, _ = backend.min_distance(solids[i], solids[j])
                pair_gaps[(i, j)] = d_val
                if d_val <= contact_tol:
                    adj[i].append(j)
                    adj[j].append(i)
    comp_id = [-1] * n
    n_comp = 0
    for i in range(n):
        if comp_id[i] != -1:
            continue
        q = collections.deque([i])
        comp_id[i] = n_comp
        while q:
            u = q.popleft()
            for v in adj[u]:
                if comp_id[v] == -1:
                    comp_id[v] = n_comp
                    q.append(v)
        n_comp += 1
    if n_comp <= 1:
        return {"solid_count": n, "component_count": 1, "disconnected": False, "min_component_gap_mm": 0.0}
    min_gap = float("inf")
    for i in range(n):
        for j in range(i + 1, n):
            if comp_id[i] == comp_id[j]:
                continue
            d_val = pair_gaps.get((i, j))
            if d_val is None:
                d_val, _, _ = backend.min_distance(solids[i], solids[j])
            if d_val < min_gap:
                min_gap = d_val
    return {
        "solid_count": n,
        "component_count": n_comp,
        "disconnected": True,
        "min_component_gap_mm": round(min_gap, 6) if math.isfinite(min_gap) else None,
    }


def _make_stepped_cylinder(
    backend: Any,
    origin: tuple[float, float, float],
    axis: tuple[float, float, float],
    segments: list[dict[str, Any]],
) -> Any:
    """Build coaxial stepped-cylinder probe (e.g. hex bit + socket + driver handle) sequentially along axis."""
    u = _unit_vec3(axis, "axis")
    offset = 0.0
    solid = None
    for seg in segments:
        r = float(seg["radius_mm"])
        ln = float(seg["length_mm"])
        seg_org = (origin[0] + u[0] * offset, origin[1] + u[1] * offset, origin[2] + u[2] * offset)
        cyl = backend.make_cylinder(seg_org, u, r, ln)
        solid = cyl if solid is None else backend.fuse(solid, cyl)
        offset += ln
    assert solid is not None
    return solid


def _make_line_segment_cylinder(
    backend: Any,
    start_mm: tuple[float, float, float],
    end_mm: tuple[float, float, float],
    radius_mm: float,
) -> Any:
    dx, dy, dz = end_mm[0] - start_mm[0], end_mm[1] - start_mm[1], end_mm[2] - start_mm[2]
    ln = math.hypot(dx, dy, dz)
    if ln <= 1e-9:
        raise ValueError("line_segment_cylinder requires distinct start_mm and end_mm")
    return backend.make_cylinder(start_mm, (dx / ln, dy / ln, dz / ln), radius_mm, ln)


def _parse_density_entry(val: Any, label: str) -> tuple[float, str]:
    if isinstance(val, dict):
        _check_keys(val, {"density_kg_m3", "provenance"}, label)
        rho = _finite_float(val.get("density_kg_m3"), f"{label}.density_kg_m3")
        prov = triad_c.validate_provenance_value(val.get("provenance", "confirmed_engineer"), f"{label}.provenance")
        return rho, prov
    return _finite_float(val, label), "confirmed_engineer"


def _match_density(part_name: str, densities: dict[str, Any]) -> tuple[float, str] | None:
    if part_name in densities:
        return _parse_density_entry(densities[part_name], f"densities[{part_name!r}]")
    for pat, val in densities.items():
        if _is_glob_pattern(pat) and fnmatch.fnmatchcase(part_name, pat):
            return _parse_density_entry(val, f"densities[{pat!r}]")
    if "default" in densities:
        return _parse_density_entry(densities["default"], "densities['default']")
    return None


EXTRACTION_SKIPPED_DFA_CHECKS = [
    "static_collisions",
    "trajectory_sweep",
    "tool_checks",
    "support_checks",
    "clearance_profiles",
]
EXTRACTION_ONLY_LIMITATION = (
    "Geometry extraction only — assembly DFA checks (static collisions, sweeps, tool access, "
    "support graph, clearance profiles) were not executed."
)


def export_mass_properties(
    shapes: dict[str, Any],
    backend: Any,
    densities_kg_m3: dict[str, Any] | None = None,
    disconnected_tol_mm: float = 0.05,
    *,
    step_sha256: str | None = None,
    densities_sha256: str | None = None,
    revision: str | None = None,
) -> dict[str, Any]:
    """Export exact B-Rep volume, centroid CoG, full-precision bbox, overall_dims_mm, solid count & optional mass_kg."""
    parts_out: dict[str, dict[str, Any]] = {}
    comp_lib: dict[str, dict[str, Any]] = {}
    total_vol = 0.0
    total_mass = 0.0
    all_have_mass = bool(densities_kg_m3)
    asm_bb: list[float] | None = None
    open_lims: list[str] = [EXTRACTION_ONLY_LIMITATION]
    assumed_params: list[str] = []
    for name in sorted(shapes):
        mp = backend.mass_properties(shapes[name])
        dc = _check_disconnected_solids(backend, shapes[name], disconnected_tol_mm)
        bb = [float(v) for v in mp["bbox_mm"]]
        dx = bb[3] - bb[0]
        dy = bb[4] - bb[1]
        dz = bb[5] - bb[2]
        dims_sorted = sorted((dx, dy, dz))
        if asm_bb is None:
            asm_bb = list(bb)
        else:
            asm_bb = [
                min(asm_bb[0], bb[0]), min(asm_bb[1], bb[1]), min(asm_bb[2], bb[2]),
                max(asm_bb[3], bb[3]), max(asm_bb[4], bb[4]), max(asm_bb[5], bb[5]),
            ]
        rec = dict(mp)
        rec["bbox_mm"] = bb
        rec["overall_dims_mm"] = [dx, dy, dz]
        rec["min_dim_mm"] = dims_sorted[0]
        rec["mid_dim_mm"] = dims_sorted[1]
        rec["max_dim_mm"] = dims_sorted[2]
        rec["disconnected"] = dc["disconnected"]
        rec["component_count"] = dc["component_count"]
        if dc["disconnected"]:
            open_lims.append(f"Part '{name}' has {dc['component_count']} disconnected solid components.")
        rec["provenance"] = {
            "bbox_mm": "measured_cad",
            "overall_dims_mm": "measured_cad",
            "volume_mm3": "measured_cad",
            "cog_mm": "measured_cad",
        }
        total_vol += mp["volume_mm3"]
        if densities_kg_m3 is not None:
            matched = _match_density(name, densities_kg_m3)
            if matched is not None:
                rho, rho_prov = matched
                if rho <= 0:
                    raise ValueError(f"Density for {name!r} must be > 0 kg/m^3")
                m_kg = round(mp["volume_mm3"] * rho * 1e-9, 6)
                rec["density_kg_m3"] = rho
                rec["mass_kg"] = m_kg
                rec["provenance"]["density_kg_m3"] = rho_prov
                rec["provenance"]["mass_kg"] = "agent_assumption" if rho_prov == "agent_assumption" else "computed_solver"
                if rho_prov == "agent_assumption":
                    assumed_params.append(f"{name}.density_kg_m3")
                comp_lib[name] = {"mass_kg": m_kg, "cog_mm": mp["cog_mm"]}
                total_mass += m_kg
            else:
                all_have_mass = False
        parts_out[name] = rec
    if assumed_params:
        open_lims.extend(triad_c.assumption_limitations(assumed_params))
    asm_dims = (
        [asm_bb[3] - asm_bb[0], asm_bb[4] - asm_bb[1], asm_bb[5] - asm_bb[2]]
        if asm_bb is not None
        else None
    )
    eff_dens_sha = densities_sha256 or (
        triad_c.hash_canonical_json(densities_kg_m3) if densities_kg_m3 is not None else None
    )
    in_sha = triad_c.hash_canonical_json({
        "mode": "export_mass_props",
        "step_sha256": step_sha256,
        "densities_sha256": eff_dens_sha,
        "parts": sorted(parts_out),
    })
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "mode": "export_mass_props",
        "backend": backend.name,
        "status": "DIAGNOSTIC",
        "part_count": len(parts_out),
        "total_volume_mm3": round(total_vol, 6),
        "total_mass_kg": round(total_mass, 6) if all_have_mass else None,
        "assembly_bbox_mm": asm_bb,
        "assembly_overall_dims_mm": asm_dims,
        "parts": parts_out,
        "ergonomics_component_library": comp_lib if comp_lib else None,
        "open_limitations": triad_c.dedupe_strings(open_lims),
    }
    if assumed_params:
        out["assumed_parameters"] = assumed_params
    if step_sha256 is not None:
        out["step_sha256"] = step_sha256
    return triad_c.attach_triad_envelope(
        out,
        check_type="cad_dfa",
        input_sha256=in_sha,
        cad_sha256=step_sha256,
        revision=revision,
        modes_checked=["cad_geometry"],
        checked_items=["mass_properties", "bounding_boxes", "disconnected_solids"],
        skipped_checks=list(EXTRACTION_SKIPPED_DFA_CHECKS),
        open_limitations=out["open_limitations"],
    )


def export_cad_facts(
    shapes: dict[str, Any],
    backend: Any,
    densities_kg_m3: dict[str, Any] | None = None,
    disconnected_tol_mm: float = 0.05,
    vol_tol_mm3: float = DEFAULT_VOL_TOL_MM3,
    *,
    step_sha256: str | None = None,
    densities_sha256: str | None = None,
    revision: str | None = None,
    max_clearance_parts: int = 50,
) -> dict[str, Any]:
    """Export full CAD B-Rep facts: exact overall dims, volumes, optional masses, CoG, and unrounded pairwise clearances."""
    base = export_mass_properties(
        shapes,
        backend,
        densities_kg_m3=densities_kg_m3,
        disconnected_tol_mm=disconnected_tol_mm,
        step_sha256=step_sha256,
        densities_sha256=densities_sha256,
        revision=revision,
    )
    base["mode"] = "export_cad_facts"
    part_names = sorted(shapes)
    clearances: list[dict[str, Any]] = []
    skipped: list[str] = list(EXTRACTION_SKIPPED_DFA_CHECKS)
    open_lims: list[str] = list(base.get("open_limitations", []))
    global_min_mm: float | None = None
    collision_count = 0

    if len(part_names) <= max_clearance_parts:
        for i in range(len(part_names)):
            for j in range(i + 1, len(part_names)):
                na, nb = part_names[i], part_names[j]
                ov = backend.common_volume(shapes[na], shapes[nb])
                if ov > vol_tol_mm3:
                    d_mm = 0.0
                    d_um = 0
                    coll = True
                    collision_count += 1
                    pts = None
                else:
                    d_val, p1, p2 = backend.min_distance(shapes[na], shapes[nb])
                    d_mm = float(d_val)
                    d_um = triad_c._conservative_mm_to_floor_um(d_mm, 0)
                    coll = False
                    pts = [[round(float(v), 4) for v in p1], [round(float(v), 4) for v in p2]]
                if global_min_mm is None or d_mm < global_min_mm:
                    global_min_mm = d_mm
                clearances.append({
                    "parts": [na, nb],
                    "min_distance_mm": d_mm,
                    "min_distance_um": d_um,
                    "collision": coll,
                    "closest_points_mm": pts,
                    "provenance": "measured_cad",
                })
    else:
        skipped.append("pairwise_min_clearances")
        open_lims.append(
            f"Pairwise clearance matrix skipped ({len(part_names)} parts > limit {max_clearance_parts}); "
            "use clearance_profiles or working-clearance-cad for targeted pairs."
        )

    if collision_count > 0:
        open_lims.append(f"Detected {collision_count} colliding part pair(s) during pairwise geometry extraction.")

    base["pairwise_min_clearances"] = clearances
    base["global_min_clearance_mm"] = global_min_mm
    base["collision_pair_count"] = collision_count
    base["open_limitations"] = triad_c.dedupe_strings(open_lims)
    checked = ["mass_properties", "bounding_boxes", "disconnected_solids"]
    if "pairwise_min_clearances" not in skipped:
        checked.append("pairwise_min_clearances")
    eff_dens_sha = densities_sha256 or (
        triad_c.hash_canonical_json(densities_kg_m3) if densities_kg_m3 is not None else None
    )
    in_sha = triad_c.hash_canonical_json({
        "mode": "export_cad_facts",
        "step_sha256": step_sha256,
        "densities_sha256": eff_dens_sha,
        "parts": part_names,
    })
    return triad_c.attach_triad_envelope(
        base,
        check_type="cad_dfa",
        input_sha256=in_sha,
        cad_sha256=step_sha256,
        revision=revision,
        modes_checked=["cad_geometry"],
        checked_items=checked,
        skipped_checks=skipped,
        open_limitations=base["open_limitations"],
    )


def audit_assembly(
    shapes: dict[str, Any],
    plan: dict[str, Any],
    backend: Any,
    *,
    step_sha256: str | None = None,
    cad_sha256: str | None = None,
    geometry_files_sha256: dict[str, str] | None = None,
    input_sha256: str | None = None,
    reporter: _PhaseReporter | None = None,
    skip_static_pairs: set[frozenset[str]] | None = None,
    validity_issues: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Run all deterministic 3D checks on loaded OCCT solid shapes + validated assembly plan."""
    validate_assembly_plan(plan)
    if not shapes:
        raise ValueError("No solid bodies loaded from STEP input")

    rep = reporter or _PhaseReporter()
    skip_pairs = skip_static_pairs or set()
    invalid_parts_list: list[dict[str, str]] = list(validity_issues or [])
    invalid_part_set: set[str] = {str(x["part"]) for x in invalid_parts_list if isinstance(x, dict) and x.get("part")}

    vol_tol = float(plan.get("vol_tol_mm3", DEFAULT_VOL_TOL_MM3))
    min_substep = float(plan.get("min_substep_mm", DEFAULT_MIN_SUBSTEP_MM))
    kernel_tol = float(plan.get("kernel_tol_mm", DEFAULT_KERNEL_TOL_MM))
    allow_static_only = bool(plan.get("allow_static_only", False))
    check_disc = bool(plan.get("check_disconnected_solids", True))
    disc_tol = float(plan.get("disconnected_tol_mm", 0.05))
    sliver_vol = min(1e-12, 0.01 * vol_tol)

    part_names = sorted(shapes)
    rep.emit("parts_loaded", parts=part_names, backend=backend.name)

    # Expand exact names & globs fail-closed before running geometry
    ground_parts = _expand_part_patterns(list(plan.get("ground_parts", [])), part_names, "ground_parts")
    allow_multisolid = set(
        _expand_part_patterns(list(plan.get("allow_multisolid_parts", [])), part_names, "allow_multisolid_parts")
    )

    exempt_map: dict[str, str] = {}
    for ex in plan.get("support_exempt_parts", []):
        for ep in _expand_part_patterns([ex["part"]], part_names, "support_exempt_parts"):
            exempt_map[ep] = ex["reason"]

    allowed_pairs: dict[frozenset[str], dict[str, Any]] = {}
    for ai in plan.get("allowed_interferences", []):
        p0_list = _expand_part_patterns([ai["parts"][0]], part_names, "allowed_interferences.parts[0]")
        p1_list = _expand_part_patterns([ai["parts"][1]], part_names, "allowed_interferences.parts[1]")
        for a in p0_list:
            for b in p1_list:
                if a != b:
                    allowed_pairs[frozenset((a, b))] = {
                        "reason": ai["reason"],
                        "allow_during_sweep": bool(ai.get("allow_during_sweep", False)),
                    }

    # Resolve assembly_steps (supporting single "part" or group "parts" + globs)
    resolved_steps: list[dict[str, Any]] = []
    seen_scheduled: set[str] = set()
    for si, st in enumerate(plan.get("assembly_steps", [])):
        raw_list = [st["part"]] if ("part" in st and st["part"] is not None) else list(st["parts"])
        expanded = _expand_part_patterns(raw_list, part_names, f"assembly_steps[{si}]")
        for p in expanded:
            if p in seen_scheduled:
                raise ValueError(f"Duplicate part '{p}' across assembly_steps after glob expansion")
            seen_scheduled.add(p)
        resolved_steps.append({
            "step_index": si,
            "id": st.get("id") or (expanded[0] if len(expanded) == 1 else f"group_{si}"),
            "parts": expanded,
            "distance_mm": float(st.get("distance_mm", 0.0)),
            "approach_vector": st.get("approach_vector"),
            "step_mm": float(st.get("step_mm", 2.0)),
            "preassembled": bool(st.get("preassembled", False)),
            "preassembled_ref": st.get("preassembled_ref"),
        })

    # Pre-validate tool_checks, support_checks, clearance_profiles names/globs
    step_id_set = {st["id"] for st in resolved_steps}
    resolved_tools: list[tuple[dict[str, Any], set[str]]] = []
    for ti, tc in enumerate(plan.get("tool_checks", [])):
        sp = tc.get("stage_after_part")
        if sp is not None and sp not in shapes and sp not in step_id_set:
            raise ValueError(f"tool_checks[{ti}].stage_after_part {sp!r} absent from STEP parts and step IDs")
        ign_set = set(_expand_part_patterns(list(tc.get("ignore_parts", [])), part_names, f"tool_checks[{ti}].ignore_parts"))
        resolved_tools.append((tc, ign_set))

    resolved_supports: list[tuple[dict[str, Any], list[str], list[str]]] = []
    for sci, sc in enumerate(plan.get("support_checks", [])):
        p_exp = _expand_part_patterns([sc["part"]], part_names, f"support_checks[{sci}].part")
        s_exp = _expand_part_patterns(list(sc["supported_by"]), part_names, f"support_checks[{sci}].supported_by")
        resolved_supports.append((sc, p_exp, s_exp))

    resolved_profiles: list[tuple[dict[str, Any], list[str], list[str]]] = []
    for cpi, cp in enumerate(plan.get("clearance_profiles", [])):
        ga = _expand_part_patterns(list(cp["group_a"]), part_names, f"clearance_profiles[{cpi}].group_a")
        gb = _expand_part_patterns(list(cp["group_b"]), part_names, f"clearance_profiles[{cpi}].group_b")
        overlap_ab = sorted(set(ga) & set(gb))
        if overlap_ab:
            raise ValueError(
                f"clearance_profiles[{cpi}] ('{cp['id']}'): group_a and group_b overlap on part(s) {overlap_ab}"
            )
        resolved_profiles.append((cp, ga, gb))

    bboxes = {name: backend.bbox(sh) for name, sh in shapes.items()}
    shape_tols = {name: (backend.max_tolerance(sh) if hasattr(backend, "max_tolerance") else 1e-7) for name, sh in shapes.items()}

    def pair_pad(na: str, nb: str) -> float:
        return max(1e-4, kernel_tol + shape_tols[na] + shape_tols[nb])

    checks_evaluated = ["static_collisions"]
    checks_not_configured: list[str] = []

    # ------------------------------------------------------------------
    # 0. Automatic fail-closed disconnected multisolid body check
    # ------------------------------------------------------------------
    rep.phase_start("detached", f"parts={len(part_names)}")
    disconnected_parts: list[dict[str, Any]] = []
    disc_status = "PASS"
    if check_disc and hasattr(backend, "extract_solids"):
        for pname in part_names:
            if pname in allow_multisolid or pname in invalid_part_set:
                continue
            rep.emit("item_start", phase="detached", item=pname)
            dc = _check_disconnected_solids(backend, shapes[pname], disc_tol)
            if dc["disconnected"]:
                d_rec = {
                    "part": pname,
                    "solid_count": dc["solid_count"],
                    "component_count": dc["component_count"],
                    "min_component_gap_mm": dc["min_component_gap_mm"],
                }
                disconnected_parts.append(d_rec)
                rep.emit("detached_defect", defect=d_rec)
        if disconnected_parts:
            disc_status = "FAIL"
    rep.phase_end("detached", f"defects={len(disconnected_parts)}")

    # ------------------------------------------------------------------
    # 1. Static final-state collision check
    # ------------------------------------------------------------------
    candidate_static_pairs: list[tuple[str, str]] = []
    unchecked_invalid_pairs: list[list[str]] = []
    for i in range(len(part_names)):
        for j in range(i + 1, len(part_names)):
            na, nb = part_names[i], part_names[j]
            if not _aabb_overlap(bboxes[na], bboxes[nb], pair_pad(na, nb)):
                continue
            if na in invalid_part_set or nb in invalid_part_set:
                unchecked_invalid_pairs.append([na, nb])
                continue
            candidate_static_pairs.append((na, nb))

    rep.phase_start("static_pairs", f"candidates={len(candidate_static_pairs)}")
    rep.emit("static_candidates", pairs=[[na, nb] for na, nb in candidate_static_pairs])
    static_collisions = []
    allowed_hits = []
    for na, nb in candidate_static_pairs:
        pair_key = frozenset((na, nb))
        if pair_key in skip_pairs:
            continue
        rep.emit("pair_start", pair=[na, nb])
        vol = backend.common_volume(shapes[na], shapes[nb])
        hit_rec: dict[str, Any] | None = None
        allow_rec: dict[str, Any] | None = None
        if vol > vol_tol:
            if pair_key in allowed_pairs:
                allow_rec = {
                    "parts": [na, nb],
                    "overlap_volume_mm3": vol,
                    "reason": allowed_pairs[pair_key]["reason"],
                }
                allowed_hits.append(allow_rec)
            else:
                hit_rec = {"parts": [na, nb], "overlap_volume_mm3": vol}
                static_collisions.append(hit_rec)
        rep.emit("pair_done", pair=[na, nb], collision=hit_rec, allowed=allow_rec)
    static_status = "FAIL" if static_collisions else ("INCONCLUSIVE" if (unchecked_invalid_pairs or skip_pairs) else "PASS")
    rep.phase_end("static_pairs", f"collisions={len(static_collisions)}")

    # ------------------------------------------------------------------
    # 2. Ordered linear trajectory sweep T_i(s) on FULL [0, distance_mm]
    #    Supports both single-part and subassembly group steps (parts: [...])
    # ------------------------------------------------------------------
    if resolved_steps:
        rep.phase_start("trajectory_sweep", f"steps={len(resolved_steps)}")
    installed: list[str] = [gp for gp in ground_parts if gp not in seen_scheduled]
    unscheduled_non_ground = sorted(
        p for p in part_names if resolved_steps and p not in seen_scheduled and p not in ground_parts
    )
    sweep_results = []
    sweep_statuses: list[str] = []
    if resolved_steps:
        checks_evaluated.append("trajectory_sweep")
        if unscheduled_non_ground:
            sweep_statuses.append("INCONCLUSIVE")
    else:
        checks_not_configured.append("trajectory_sweep")

    ground_set = set(ground_parts)
    all_parts_grounded = len(part_names) > 1 and len(ground_set) >= len(part_names) and not allow_static_only
    positive_sweep_count = 0
    zero_dist_unverified = all_parts_grounded
    if resolved_steps and all_parts_grounded:
        sweep_statuses.append("INCONCLUSIVE")
    for st in resolved_steps:
        step_idx = st["step_index"]
        step_parts = st["parts"]
        step_label = st["id"]
        dist_total = st["distance_mm"]
        is_pre = bool(st.get("preassembled", False))
        pre_ref = st.get("preassembled_ref")
        all_ground = all(p in ground_set for p in step_parts)

        # G2: prevent trivial distance_mm=0 / whole-assembly '*' / all-ground sweep bypasses!
        if dist_total == 0.0:
            was_empty = len(installed) == 0
            installed.extend(step_parts)
            if all_ground and not all_parts_grounded:
                st_st = "PASS"
                st_reason = None
            elif is_pre and pre_ref:
                st_st = "PASS"
                st_reason = None
            elif was_empty and len(step_parts) == 1 and not ground_set:
                # Single initial fixture part before subsequent positive-distance sweeps when ground_parts is omitted
                st_st = "PASS"
                st_reason = None
            else:
                st_st = "INCONCLUSIVE"
                zero_dist_unverified = True
                if all_parts_grounded:
                    st_reason = (
                        f"All {len(part_names)} assembly parts are declared in ground_parts without "
                        "allow_static_only=true; at least one non-ground part must be swept."
                    )
                else:
                    st_reason = (
                        f"Zero-distance step '{step_label}' covers non-ground part(s) without positive insertion "
                        "trajectory or explicit preassembled=true + preassembled_ref."
                    )
            rec: dict[str, Any] = {
                "step_index": step_idx,
                "part": step_parts[0] if len(step_parts) == 1 else step_label,
                "parts": step_parts,
                "status": st_st,
                "distance_mm": dist_total,
                "collisions": [],
                "unresolved_intervals": [],
            }
            if st_reason:
                rec["reason"] = st_reason
            sweep_results.append(rec)
            sweep_statuses.append(st_st)
            continue

        if not installed:
            installed.extend(step_parts)
            if len(step_parts) > 1 and not (is_pre and pre_ref):
                st_st = "INCONCLUSIVE"
                zero_dist_unverified = True
                st_reason = (
                    f"Initial step '{step_label}' installs {len(step_parts)} parts simultaneously against an "
                    "empty assembly without preassembled=true + preassembled_ref."
                )
            else:
                st_st = "PASS"
                st_reason = None
            rec = {
                "step_index": step_idx,
                "part": step_parts[0] if len(step_parts) == 1 else step_label,
                "parts": step_parts,
                "status": st_st,
                "distance_mm": dist_total,
                "collisions": [],
                "unresolved_intervals": [],
            }
            if st_reason:
                rec["reason"] = st_reason
            sweep_results.append(rec)
            sweep_statuses.append(st_st)
            continue

        positive_sweep_count += 1

        ax = _unit_vec3(_vec3(st["approach_vector"], "approach_vector"), "approach_vector")
        step_mm = st["step_mm"]
        step_collisions: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        total_samples = 0

        for pname in step_parts:
            base_shape = shapes[pname]
            base_bb = bboxes[pname]
            full_swept_bb = _swept_aabb(base_bb, ax, 0.0, dist_total)
            obstacles = [
                obs for obs in installed
                if not (frozenset((pname, obs)) in allowed_pairs and allowed_pairs[frozenset((pname, obs))]["allow_during_sweep"])
                and _aabb_overlap(full_swept_bb, bboxes[obs], pair_pad(pname, obs))
            ]

            n_steps = max(1, int(math.ceil(dist_total / step_mm)))
            stations = [0.0] + [dist_total * (k / n_steps) for k in range(1, n_steps + 1)]

            cache_dists: dict[float, dict[str, float]] = {}
            cache_shapes: dict[float, tuple[Any, tuple[float, float, float, float, float, float]]] = {}
            obs_evals: dict[str, int] = {obs: 0 for obs in obstacles}
            part_collisions: list[dict[str, Any]] = []

            def get_moved(s_val: float, _bs=base_shape, _bbb=base_bb, _cs=cache_shapes) -> tuple[Any, tuple[float, float, float, float, float, float]]:
                if s_val not in _cs:
                    if s_val == 0.0:
                        _cs[s_val] = (_bs, _bbb)
                    else:
                        dx, dy, dz = ax[0] * s_val, ax[1] * s_val, ax[2] * s_val
                        moved = backend.translate(_bs, dx, dy, dz)
                        _cs[s_val] = (moved, _translate_bb(_bbb, dx, dy, dz))
                return _cs[s_val]

            def eval_at(s_val: float, target_obs: list[str], _pn=pname, _cd=cache_dists, _oe=obs_evals) -> tuple[dict[str, float], list[dict[str, Any]]]:
                dists = _cd.setdefault(s_val, {})
                missing = [o for o in target_obs if o not in dists]
                hits: list[dict[str, Any]] = []
                if missing:
                    moved, m_bb = get_moved(s_val)
                    for obs in missing:
                        _oe[obs] = _oe.get(obs, 0) + 1
                        if _aabb_overlap(m_bb, bboxes[obs], pair_pad(_pn, obs)):
                            vol = backend.common_volume(moved, shapes[obs])
                            if vol > vol_tol:
                                hits.append({"part": _pn, "obstacle": obs, "s_mm": s_val, "overlap_volume_mm3": vol})
                                dists[obs] = 0.0
                                continue
                        d_val, _, _ = backend.min_distance(moved, shapes[obs])
                        dists[obs] = d_val
                return dists, hits

            if obstacles:
                for s_val in stations:
                    _, hits = eval_at(s_val, obstacles)
                    if s_val > 0.0 or hits:
                        part_collisions.extend(hits)

            if obstacles and not part_collisions:
                queue = collections.deque(
                    (stations[k], stations[k + 1], list(obstacles)) for k in range(len(stations) - 1)
                )
                while queue and not part_collisions:
                    s_lo, s_hi, active_obs = queue.popleft()
                    ds = s_hi - s_lo
                    sub_swept_bb = _swept_aabb(base_bb, ax, s_lo, s_hi)
                    d_lo_map = cache_dists[s_lo]
                    d_hi_map = cache_dists[s_hi]

                    uncertified_obs = []
                    for obs in active_obs:
                        if not _aabb_overlap(sub_swept_bb, bboxes[obs], pair_pad(pname, obs)):
                            continue
                        lip_margin = 2.0 * (kernel_tol + shape_tols[pname] + shape_tols[obs]) + 1e-7
                        if d_lo_map[obs] + d_hi_map[obs] > ds + lip_margin:
                            continue
                        uncertified_obs.append(obs)
                    if not uncertified_obs:
                        continue

                    to_subdivide = [o for o in uncertified_obs if ds > min_substep and obs_evals[o] < MAX_SWEEP_EVALS]
                    to_certify = [o for o in uncertified_obs if o not in to_subdivide]

                    if to_subdivide:
                        s_mid = 0.5 * (s_lo + s_hi)
                        _, hits = eval_at(s_mid, to_subdivide)
                        if hits:
                            part_collisions.extend(hits)
                            break
                        queue.append((s_lo, s_mid, to_subdivide))
                        queue.append((s_mid, s_hi, to_subdivide))

                    if to_certify and not part_collisions:
                        moved_lo, _ = get_moved(s_lo)
                        still_unresolved = []
                        for obs in to_certify:
                            ov = backend.exact_swept_common_volume(
                                moved_lo, shapes[obs], ax, ds, vol_tol,
                                obs_bb=bboxes[obs], pad=pair_pad(pname, obs),
                            )
                            if ov is None:
                                still_unresolved.append(obs)
                            elif ov > vol_tol:
                                part_collisions.append({
                                    "part": pname,
                                    "obstacle": obs,
                                    "s_mm": 0.5 * (s_lo + s_hi),
                                    "s_range_mm": [s_lo, s_hi],
                                    "overlap_volume_mm3": ov,
                                })
                        if still_unresolved and not part_collisions:
                            unresolved.append({
                                "part": pname,
                                "s_range_mm": [s_lo, s_hi],
                                "obstacles": still_unresolved,
                                "reason": (
                                    f"Interval [{s_lo:.6g}, {s_hi:.6g}] mm could not be Lipschitz-certified "
                                    f"or exact-swept-certified (non-planar curved face at min_substep={min_substep})."
                                ),
                            })
            total_samples += len(cache_dists)
            step_collisions.extend(part_collisions)

        if step_collisions:
            st_status = "FAIL"
        elif unresolved:
            st_status = "INCONCLUSIVE"
        else:
            st_status = "PASS"

        sweep_statuses.append(st_status)
        sweep_results.append({
            "step_index": step_idx,
            "part": step_parts[0] if len(step_parts) == 1 else step_label,
            "parts": step_parts,
            "status": st_status,
            "distance_mm": dist_total,
            "samples_evaluated": total_samples,
            "collisions": step_collisions,
            "unresolved_intervals": unresolved,
        })
        installed.extend(step_parts)

    if resolved_steps and positive_sweep_count == 0 and len(part_names) > len(ground_set):
        zero_dist_unverified = True
        sweep_statuses.append("INCONCLUSIVE")
    if resolved_steps:
        rep.phase_end("trajectory_sweep", f"steps={len(sweep_results)}")

    # ------------------------------------------------------------------
    # 3. 3D Tool-envelope clearance (cylinder, stepped_cylinder, line_segment_cylinder, wrench_arc, full_revolution)
    # ------------------------------------------------------------------
    rep.phase_start("tool_access", f"checks={len(resolved_tools)}")
    # G1: map each occurrence and step ID to its step_index (-1 for unscheduled ground_parts) so simultaneous
    # group steps include ALL group members identically regardless of member ordering!
    part_to_step: dict[str, int] = {}
    step_id_to_idx: dict[str, int] = {}
    for gp in ground_parts:
        if gp not in seen_scheduled:
            part_to_step[gp] = -1
    for st in resolved_steps:
        si = st["step_index"]
        step_id_to_idx[st["id"]] = si
        for p in st["parts"]:
            part_to_step[p] = si
    tool_results = []
    tool_statuses: list[str] = []
    if resolved_tools:
        checks_evaluated.append("tool_checks")
    else:
        checks_not_configured.append("tool_checks")

    for tc, ignore in resolved_tools:
        kind = tc["kind"]
        if kind == "cylinder":
            tool_shape = backend.make_cylinder(
                _vec3(tc["origin_mm"], "origin_mm"),
                _unit_vec3(_vec3(tc["axis"], "axis"), "axis"),
                float(tc["radius_mm"]),
                float(tc["length_mm"]),
            )
        elif kind == "stepped_cylinder":
            tool_shape = _make_stepped_cylinder(
                backend,
                _vec3(tc["origin_mm"], "origin_mm"),
                _unit_vec3(_vec3(tc["axis"], "axis"), "axis"),
                tc["segments"],
            )
        elif kind == "line_segment_cylinder":
            tool_shape = _make_line_segment_cylinder(
                backend,
                _vec3(tc["start_mm"], "start_mm"),
                _vec3(tc["end_mm"], "end_mm"),
                float(tc["radius_mm"]),
            )
        elif kind == "full_revolution":
            # P1-5a: pivot_mm is the tool-center start position; axial_travel_mm sweeps strictly along +axis
            ax = _unit_vec3(_vec3(tc["axis"], "axis"), "axis")
            if tc.get("ref_dir") is not None:
                ref = _vec3(tc["ref_dir"], "ref_dir")
            else:
                ref, _, _ = _orthonormal_basis(ax)
            piv = _vec3(tc["pivot_mm"], "pivot_mm")
            at_mm = float(tc.get("axial_travel_mm", 0.0))
            th = float(tc["thickness_mm"]) + at_mm
            shifted_piv = (piv[0] + 0.5 * at_mm * ax[0], piv[1] + 0.5 * at_mm * ax[1], piv[2] + 0.5 * at_mm * ax[2])
            tool_shape = backend.make_wrench_arc(
                shifted_piv,
                ax,
                ref,
                float(tc.get("inner_radius_mm", 0.0)),
                float(tc["outer_radius_mm"]),
                th,
                0.0,
                360.0,
                float(tc.get("handle_width_mm", 0.0)),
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
        if stage_part is not None and resolved_steps:
            if stage_part in part_to_step:
                stage_idx = part_to_step[stage_part]
            elif stage_part in step_id_to_idx:
                stage_idx = step_id_to_idx[stage_part]
            else:
                raise ValueError(
                    f"tool_checks['{tc['id']}'].stage_after_part {stage_part!r} is not scheduled in assembly_steps or ground_parts"
                )
            present = [p for p in part_names if p in part_to_step and part_to_step[p] <= stage_idx]
        else:
            present = part_names

        t_bb = backend.bbox(tool_shape)
        t_tol = backend.max_tolerance(tool_shape) if hasattr(backend, "max_tolerance") else 1e-7
        t_hits = []
        for pname in present:
            if pname in ignore:
                continue
            if not _aabb_overlap(t_bb, bboxes[pname], max(1e-4, kernel_tol + t_tol + shape_tols[pname])):
                continue
            vol = backend.common_volume(tool_shape, shapes[pname])
            if vol > vol_tol:
                t_hits.append({"obstacle": pname, "overlap_volume_mm3": vol})

        t_status = "PASS" if not t_hits else "FAIL"
        tool_statuses.append(t_status)
        tool_results.append({
            "id": tc["id"],
            "kind": kind,
            "status": t_status,
            "collisions": t_hits,
        })
    rep.phase_end("tool_access", f"checks={len(tool_results)}")

    # ------------------------------------------------------------------
    # 4. Grounded directed support graph + immediate directional bearing engagement
    # ------------------------------------------------------------------
    rep.phase_start("support_checks", f"checks={len(resolved_supports)}")
    support_results = []
    support_statuses: list[str] = []
    support_graph_summary: dict[str, Any] = {
        "ground_parts": ground_parts,
        "grounded_parts": [],
        "ungrounded_parts": [],
        "unverified_parts": [],
        "exempt_parts": sorted(exempt_map.keys()),
    }

    if resolved_supports:
        checks_evaluated.append("support_checks")
        adj: dict[str, list[str]] = {p: [] for p in part_names}
        checked_parts: set[str] = set()

        for sc, p_exp, s_exp in resolved_supports:
            tol = float(sc.get("contact_tol_mm", 0.05))
            d_ax = _unit_vec3(_vec3(sc.get("drop_axis", [0, 0, -1]), "drop_axis"), "drop_axis")
            max_settle = float(sc.get("max_settling_mm", max(2.0 * tol, 0.05)))
            bearing_mech = str(sc.get("bearing_mechanism", "contact"))
            verif_ref = sc.get("verification_ref")
            for pname in p_exp:
                checked_parts.add(pname)
                part_ext = _extent_along_axis(bboxes[pname], d_ax)
                reasons = []
                sup_details: dict[str, dict[str, Any]] = {}
                valid_supporters: list[str] = []

                for sup in s_exp:
                    if sup == pname:
                        reasons.append(f"Invalid self-support: '{pname}' cannot support itself.")
                        continue
                    d_val, _, _ = backend.min_distance(shapes[pname], shapes[sup])
                    sup_ext = _extent_along_axis(bboxes[sup], d_ax)
                    min_char = max(1e-4, min(part_ext, sup_ext))

                    # G3: check pre-existing interference v0 at s=0 — overlapping cylinders NEVER prove geometric
                    # contact bearing on their own!
                    v0 = 0.0
                    if d_val <= tol and _aabb_overlap(bboxes[pname], bboxes[sup], pair_pad(pname, sup)):
                        v0 = backend.common_volume(shapes[pname], shapes[sup])

                    engaged = False
                    first_engage_mm = None
                    if d_val <= tol:
                        if v0 > vol_tol:
                            if bearing_mech in ("threaded_fastener", "interference_fit") and verif_ref:
                                engaged = True
                                first_engage_mm = 0.0
                            else:
                                reasons.append(
                                    f"Pre-existing modeled interference ({v0:.4g} mm^3) between '{pname}' and '{sup}' "
                                    "does not prove geometric contact bearing; declare bearing_mechanism "
                                    "('threaded_fastener'|'interference_fit') with verified calculation verification_ref."
                                )
                        else:
                            # G4: dense gap-anchored probes prevent jumping over thin plates inside max_settling_mm
                            probe_set: set[float] = {
                                min(0.005, max_settle * 0.1, min_char * 0.25),
                                min(0.02, max_settle * 0.4, min_char * 0.4),
                                min(max_settle * 0.5, min_char * 0.5),
                                max_settle,
                            }
                            if d_val > 0.0:
                                for frac in (0.15, 0.5, 0.85):
                                    cand = d_val + frac * min_char
                                    if 1e-6 < cand <= max_settle:
                                        probe_set.add(cand)
                            step_p = max(max_settle / 32.0, min(0.5 * min_char, max_settle / 4.0))
                            if step_p > 1e-6:
                                cur_p = step_p
                                while cur_p < max_settle:
                                    probe_set.add(cur_p)
                                    cur_p += step_p
                            probes = sorted(p for p in probe_set if p > 1e-6)
                            for delta in probes:
                                dx, dy, dz = d_ax[0] * delta, d_ax[1] * delta, d_ax[2] * delta
                                m_bb = _translate_bb(bboxes[pname], dx, dy, dz)
                                if _aabb_overlap(m_bb, bboxes[sup], pair_pad(pname, sup)):
                                    moved = backend.translate(shapes[pname], dx, dy, dz)
                                    if backend.common_volume(moved, shapes[sup]) > vol_tol:
                                        engaged = True
                                        first_engage_mm = delta
                                        break
                            if not engaged:
                                # O1: continuous drop-prism fallback catches thin ledges missed between discrete probes
                                swept_ov = backend.exact_swept_common_volume(
                                    shapes[pname], shapes[sup], d_ax, max_settle, vol_tol
                                )
                                if swept_ov is not None and swept_ov > vol_tol:
                                    engaged = True
                                    first_engage_mm = min(max_settle, max(d_val, 0.0))

                    sup_details[sup] = {
                        "min_distance_mm": d_val,
                        "within_contact_tol": d_val <= tol,
                        "preexisting_overlap_mm3": v0,
                        "bearing_mechanism": bearing_mech,
                        "load_direction_engaged": engaged,
                        "first_engage_mm": first_engage_mm,
                    }
                    if d_val <= tol and engaged:
                        valid_supporters.append(sup)
                        adj[sup].append(pname)

                min_d = min((v["min_distance_mm"] for v in sup_details.values()), default=None)
                drop_blocked = bool(valid_supporters)
                if not valid_supporters and not reasons:
                    if min_d is not None and min_d > tol:
                        reasons.append(
                            f"Floating part '{pname}': min distance to {s_exp} is "
                            f"{min_d:.4f} mm > contact_tol_mm ({tol:.4f} mm)."
                        )
                    else:
                        reasons.append(
                            f"No immediate load-direction bearing contact for '{pname}' along {list(d_ax)} "
                            f"within max_settling_mm={max_settle:.4g} mm (bore drop-through or lateral-only proximity)."
                        )

                support_results.append({
                    "part": pname,
                    "supported_by": s_exp,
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
    rep.phase_end("support_checks", f"checks={len(support_results)}")

    # ------------------------------------------------------------------
    # 5. Full-axis clearance profile gap(z) (emits stations + conservative threshold + AABB prefilter)
    # ------------------------------------------------------------------
    rep.phase_start("clearance_profiles", f"profiles={len(resolved_profiles)}")
    profile_results = []
    profile_statuses: list[str] = []
    axis_map = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
    eps_fp = 1e-12

    if resolved_profiles:
        checks_evaluated.append("clearance_profiles")
    else:
        checks_not_configured.append("clearance_profiles")

    for cp, ga, gb in resolved_profiles:
        raw_ax = cp.get("axis", "z")
        ax = axis_map[raw_ax.lower()] if isinstance(raw_ax, str) and raw_ax.lower() in axis_map else _unit_vec3(
            _vec3(raw_ax, "axis"), "axis"
        )
        z_min = float(cp["z_min_mm"])
        z_max = float(cp["z_max_mm"])
        step_z = float(cp["step_mm"])
        req_gap = float(cp["min_required_gap_mm"])

        involved = ga + gb
        xmin = min(bboxes[n][0] for n in involved)
        ymin = min(bboxes[n][1] for n in involved)
        zmin_b = min(bboxes[n][2] for n in involved)
        xmax = max(bboxes[n][3] for n in involved)
        ymax = max(bboxes[n][4] for n in involved)
        zmax_b = max(bboxes[n][5] for n in involved)
        center = (0.5 * (xmin + xmax), 0.5 * (ymin + ymax), 0.5 * (zmin_b + zmax_b))
        half_ext = max(xmax - xmin, ymax - ymin, zmax_b - zmin_b) + 20.0

        def clip_group(group: list[str], slab: Any, slab_bb: tuple[float, float, float, float, float, float]) -> list[tuple[str, Any]]:
            out = []
            for n in group:
                if not _aabb_overlap(bboxes[n], slab_bb, max(1e-4, kernel_tol + shape_tols[n])):
                    continue
                sh = backend.common_shape(shapes[n], slab, min_vol=sliver_vol)
                if sh is not None:
                    out.append((n, sh))
            return out

        full_slab = backend.make_slab(ax, z_min, z_max, half_ext, center)
        full_slab_bb = backend.bbox(full_slab)
        win_a = clip_group(ga, full_slab, full_slab_bb)
        win_b = clip_group(gb, full_slab, full_slab_bb)

        global_min_gap = float("inf")
        global_min_info: dict[str, Any] | None = None
        has_collision = False
        pair_min_gaps: dict[str, float] = {}
        pair_collisions: dict[str, bool] = {}
        pair_closest_points: dict[str, list[list[float]] | None] = {}

        def _record_pair(
            a_name: str,
            b_name: str,
            d_mm: float,
            is_coll: bool,
            pts: list[list[float]] | None = None,
        ) -> None:
            pk = f"{a_name}||{b_name}" if a_name < b_name else f"{b_name}||{a_name}"
            if is_coll:
                pair_collisions[pk] = True
                pair_min_gaps[pk] = 0.0
                pair_closest_points[pk] = None
            else:
                pair_collisions.setdefault(pk, False)
                prev = pair_min_gaps.get(pk)
                if prev is None or d_mm < prev:
                    pair_min_gaps[pk] = d_mm
                    pair_closest_points[pk] = pts

        for na, sa in win_a:
            for nb, sb in win_b:
                ov = backend.common_volume(sa, sb)
                if ov > vol_tol:
                    _record_pair(na, nb, 0.0, True, None)
                    if not has_collision:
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
                    continue
                d_val, p1, p2 = backend.min_distance(sa, sb)
                _record_pair(na, nb, d_val, False, [list(p1), list(p2)])
                if not has_collision and d_val < global_min_gap:
                    global_min_gap = d_val
                    global_min_info = {
                        "z_range_mm": [z_min, z_max],
                        "gap_mm": d_val,
                        "collision": False,
                        "closest_pair": [na, nb],
                        "closest_points_mm": [list(p1), list(p2)],
                        "source": "full_window_3d",
                    }

        stations_out = []
        n_st = max(1, int(math.ceil((z_max - z_min) / step_z)))
        for k in range(n_st):
            z_cur = z_min + k * step_z
            z_next = min(z_min + (k + 1) * step_z, z_max)
            if z_next <= z_cur + 1e-9:
                continue
            slab = backend.make_slab(ax, z_cur, z_next, half_ext, center)
            slab_bb = backend.bbox(slab)
            slabs_a = clip_group(ga, slab, slab_bb)
            slabs_b = clip_group(gb, slab, slab_bb)
            if slabs_a and slabs_b:
                st_min = float("inf")
                st_pair = None
                st_pts = None
                st_coll = False
                for na, sa in slabs_a:
                    for nb, sb in slabs_b:
                        ov = backend.common_volume(sa, sb)
                        if ov > vol_tol:
                            _record_pair(na, nb, 0.0, True, None)
                            if not st_coll:
                                st_min = 0.0
                                st_pair = [na, nb]
                                st_pts = None
                                st_coll = True
                            has_collision = True
                            continue
                        d_val, p1, p2 = backend.min_distance(sa, sb)
                        _record_pair(na, nb, d_val, False, [list(p1), list(p2)])
                        if not st_coll and d_val < st_min:
                            st_min = d_val
                            st_pair = [na, nb]
                            st_pts = [list(p1), list(p2)]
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
        elif has_collision or global_min_gap < req_gap - eps_fp:
            p_status = "FAIL"
            p_reason = (
                f"Minimum gap {global_min_gap:.6f} mm at z={global_min_info['z_range_mm']} "
                f"(pair {global_min_info['closest_pair']}) < required {req_gap:.6f} mm."
            )
        elif kernel_tol > 0.0 and req_gap > 0.0 and global_min_gap < req_gap + kernel_tol:
            p_status = "WARN"
            p_reason = (
                f"Minimum gap {global_min_gap:.8f} mm lies within conservative kernel uncertainty band "
                f"[req_gap, req_gap + {kernel_tol:g} mm) above required {req_gap:.8f} mm."
            )
        else:
            p_status = "PASS"
            p_reason = None

        profile_statuses.append(p_status)
        profile_results.append({
            "id": cp["id"],
            "group_a_parts": sorted(set(ga)),
            "group_b_parts": sorted(set(gb)),
            "status": p_status,
            "min_gap_mm": None if global_min_info is None else global_min_gap,
            "min_required_gap_mm": req_gap,
            "kernel_tol_mm": kernel_tol,
            "worst_station": global_min_info,
            "station_count": len(stations_out),
            "stations_evaluated": len(stations_out),
            "stations": stations_out,
            "pair_min_gaps_mm": {k: pair_min_gaps[k] for k in sorted(pair_min_gaps)},
            "pair_collisions": {k: pair_collisions[k] for k in sorted(pair_collisions)},
            "pair_closest_points_mm": {k: pair_closest_points[k] for k in sorted(pair_closest_points)},
            "reason": p_reason,
        })
    rep.phase_end("clearance_profiles", f"profiles={len(profile_results)}")

    partial_audit = bool(checks_not_configured) or zero_dist_unverified or bool(invalid_parts_list)
    section_statuses = [disc_status, static_status, *sweep_statuses, *tool_statuses, *support_statuses, *profile_statuses]
    if invalid_parts_list:
        section_statuses.append("INCONCLUSIVE")
    if len(checks_evaluated) == 1 and not allow_static_only:
        section_statuses.append("INCONCLUSIVE")

    overall = _worst_status(section_statuses)
    open_lims: list[str] = []
    if invalid_parts_list:
        bad_names = [x["part"] for x in invalid_parts_list]
        open_lims.append(
            f"B-Rep validity failed on {len(invalid_parts_list)} solid(s): {bad_names}; affected Boolean pairs skipped."
        )
    if unchecked_invalid_pairs:
        open_lims.append(
            f"Skipped {len(unchecked_invalid_pairs)} static pair(s) involving invalid B-Rep solid(s)."
        )
    if unscheduled_non_ground:
        open_lims.append(f"Unscheduled non-ground parts omitted from assembly_steps: {unscheduled_non_ground}.")
    if zero_dist_unverified:
        open_lims.append("One or more non-ground assembly steps had zero insertion distance without preassembled_ref.")
    if support_graph_summary.get("reason"):
        open_lims.append(str(support_graph_summary["reason"]))
    if len(checks_evaluated) == 1 and not allow_static_only:
        open_lims.append("Static-only audit without allow_static_only=true; configure sweep/tool/support/clearance checks.")

    plan_prov = triad_c.validate_provenance_map(plan.get("provenance"), "assembly_plan.provenance")
    overall, assumed_params, open_lims = triad_c.apply_provenance_gate(
        overall, plan_prov, prefix="assembly_plan", open_limitations=open_lims
    )

    in_sha = input_sha256 or triad_c.hash_canonical_json(plan)
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "backend": backend.name,
        "status": overall,
        "partial_audit": partial_audit,
        "bop_warning_count": int(getattr(backend, "bop_warning_count", 0)),
        "checks_evaluated": checks_evaluated,
        "checks_not_configured": checks_not_configured,
        "unscheduled_parts": unscheduled_non_ground,
        "parts_loaded": part_names,
        "vol_tol_mm3": vol_tol,
        "phase_timings_s": dict(rep.timings),
        "open_limitations": open_lims,
        "disconnected_solids": {
            "status": disc_status,
            "enabled": check_disc,
            "tol_mm": disc_tol,
            "disconnected_parts": disconnected_parts,
        },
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
    if invalid_parts_list:
        out["validity_issues"] = invalid_parts_list
    if unchecked_invalid_pairs:
        out["unchecked_pairs"] = unchecked_invalid_pairs
    if assumed_params:
        out["assumed_parameters"] = assumed_params
    if step_sha256 is not None:
        out["step_sha256"] = step_sha256
    if geometry_files_sha256 is not None:
        out["geometry_files_sha256"] = geometry_files_sha256
    eff_cad_sha = cad_sha256 if cad_sha256 is not None else step_sha256
    return triad_c.attach_triad_envelope(
        out,
        check_type="cad_dfa",
        input_sha256=in_sha,
        cad_sha256=eff_cad_sha,
        revision=plan.get("revision"),
        modes_checked=["assembly"],
        checked_items=checks_evaluated,
        skipped_checks=checks_not_configured,
        open_limitations=open_lims,
    )


def load_shapes_for_plan(
    step_path: Path | None,
    plan: dict[str, Any],
    plan_dir: Path,
    backend: Any,
    *,
    validate: bool = True,
) -> dict[str, Any]:
    shapes: dict[str, Any] = {}
    if step_path is not None:
        shapes.update(backend.load_step(step_path, validate=validate))
    part_files = plan.get("part_files") or {}
    if not isinstance(part_files, dict):
        raise ValueError("part_files must be an object mapping part_name -> relative STEP path")
    for pname, rel in part_files.items():
        if pname in shapes:
            raise ValueError(f"Duplicate part name '{pname}' present in both --step and part_files")
        p = (plan_dir / rel).resolve()
        if not p.is_file():
            raise ValueError(f"part_files[{pname!r}] does not exist: {p}")
        shapes[pname] = backend.load_single_step_shape(p, validate=validate)
    return shapes


def _check_shapes_validity(
    shapes: dict[str, Any],
    backend: Any,
    reporter: _PhaseReporter,
) -> list[dict[str, str]]:
    """Phase 2 ('validity'): check B-Rep validity per loaded solid and report all invalid parts."""
    reporter.phase_start("validity", f"parts={len(shapes)}")
    issues: list[dict[str, str]] = []
    check_fn = getattr(backend, "is_valid_solid", None)
    for pname in sorted(shapes):
        reporter.emit("item_start", phase="validity", item=pname)
        if check_fn is not None:
            ok, why = check_fn(shapes[pname])
            if not ok:
                rec = {"part": pname, "reason": why or "invalid B-Rep topology"}
                issues.append(rec)
                reporter.emit("validity_defect", defect=rec)
    reporter.phase_end("validity", f"invalid={len(issues)}")
    return issues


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

    # 3. Grounded support check: 0.05 mm seated PASSES
    t1 = backend.make_box(10, 10, 0.05, (0, 0, 0))
    t2 = backend.make_box(10, 10, 0.05, (0, 0, 0.05))
    assert audit_assembly(
        {"t1": t1, "t2": t2},
        {"ground_parts": ["t1"], "support_checks": [{"part": "t2", "supported_by": ["t1"], "drop_axis": [0, 0, -1]}]},
        backend,
    )["status"] == "PASS"

    print(f"OK: cad_dfa_audit live 3D OCCT self-test passed (backend={backend.name}).")
    return 0


def _emit_error(
    as_json: bool, error_code: str, msg: str, status: str = "USAGE_ERROR", backend_name: str | None = None
) -> int:
    if as_json:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": status,
            "error_code": error_code,
            "error": msg,
        }
        if backend_name is not None:
            payload["backend"] = backend_name
        triad_c.attach_triad_envelope(
            payload,
            check_type="cad_dfa",
            input_sha256=triad_c.hash_canonical_json({"error_code": error_code, "error": msg}),
            open_limitations=[msg],
        )
        print(json.dumps(payload, indent=2, allow_nan=False))
    else:
        print(f"{status} [{error_code}]: {msg}", file=sys.stderr)
    return EXIT_CODES[status]


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    """Terminate a worker subprocess and its entire process group cleanly (SIGTERM -> SIGKILL)."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=1.0)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _build_timeout_payload(
    *,
    state: dict[str, Any],
    timeout_s: float | None,
    pair_timeout_s: float | None,
    step_sha: str | None,
    cad_sha: str | None,
    geom_manifest: dict[str, Any] | None,
    input_sha: str,
    revision: Any,
    reason_prefix: str,
) -> dict[str, Any]:
    timed_out_phase = str(state.get("current_phase") or "import")
    timed_out_item = state.get("current_item")
    parts_loaded = list(state.get("parts_loaded") or [])
    validity_issues = list(state.get("validity_issues") or [])
    detached_defects = list(state.get("detached_defects") or [])
    collisions = list(state.get("static_collisions") or [])
    allowed_hits = list(state.get("allowed_hits") or [])
    candidate_pairs: list[list[str]] = list(state.get("candidate_pairs") or [])
    checked_set: set[tuple[str, str]] = set(state.get("checked_pairs") or set())
    timed_out_pairs: list[list[str]] = list(state.get("timed_out_pairs") or [])
    timed_out_pair_set = {(p[0], p[1]) for p in timed_out_pairs}
    unchecked_pairs: list[list[str]] = []
    for p in timed_out_pairs:
        unchecked_pairs.append(p)
    for pair in candidate_pairs:
        key = (pair[0], pair[1])
        if key not in checked_set and key not in timed_out_pair_set:
            unchecked_pairs.append(pair)

    open_lims: list[str] = []
    item_note = f" on item {timed_out_item!r}" if timed_out_item is not None else ""
    open_lims.append(
        f"{reason_prefix}: timed_out_phase={timed_out_phase!r}{item_note} "
        f"(timeout_s={timeout_s}, pair_timeout_s={pair_timeout_s})."
    )
    if timed_out_pairs:
        open_lims.append(f"timed_out_pairs ({len(timed_out_pairs)}): {timed_out_pairs[:20]}")
    if unchecked_pairs:
        open_lims.append(
            f"unchecked_pairs ({len(unchecked_pairs)} static candidate pair(s) not completed): "
            f"{unchecked_pairs[:20]}"
        )
    if validity_issues:
        open_lims.append(f"B-Rep validity failed on {len(validity_issues)} solid(s): {[x['part'] for x in validity_issues]}")

    completed_phases = [ph for ph in AUDIT_PHASES if ph in (state.get("completed_phases") or set())]
    skipped_phases = [ph for ph in AUDIT_PHASES if ph not in (state.get("completed_phases") or set())]

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "backend": state.get("backend") or "unknown",
        "status": "INCONCLUSIVE",
        "partial_audit": True,
        "timed_out": True,
        "timed_out_phase": timed_out_phase,
        "timed_out_item": timed_out_item,
        "timeout_s": timeout_s,
        "pair_timeout_s": pair_timeout_s,
        "phase_timings_s": dict(state.get("phase_timings_s") or {}),
        "checks_evaluated": completed_phases,
        "checks_not_configured": skipped_phases,
        "unscheduled_parts": [],
        "parts_loaded": parts_loaded,
        "unchecked_pairs": unchecked_pairs,
        "timed_out_pairs": timed_out_pairs,
        "open_limitations": open_lims,
        "disconnected_solids": {
            "status": "FAIL" if detached_defects else ("PASS" if "detached" in (state.get("completed_phases") or set()) else "INCONCLUSIVE"),
            "enabled": True,
            "disconnected_parts": detached_defects,
        },
        "static_collisions": {
            "status": "FAIL" if collisions else "INCONCLUSIVE",
            "collisions": collisions,
            "allowed_interferences": allowed_hits,
        },
        "trajectory_sweep": [],
        "tool_checks": [],
        "support_graph": {"ground_parts": [], "grounded_parts": [], "ungrounded_parts": [], "unverified_parts": [], "exempt_parts": []},
        "support_checks": [],
        "clearance_profiles": [],
    }
    if validity_issues:
        payload["validity_issues"] = validity_issues
    if step_sha is not None:
        payload["step_sha256"] = step_sha
    if geom_manifest is not None:
        payload["geometry_files_sha256"] = geom_manifest
    return triad_c.attach_triad_envelope(
        payload,
        check_type="cad_dfa",
        input_sha256=input_sha,
        cad_sha256=cad_sha,
        revision=revision,
        modes_checked=["assembly"],
        checked_items=completed_phases,
        skipped_checks=skipped_phases,
        open_limitations=open_lims,
    )


def _ingest_progress_lines(
    progress_file: Path,
    offset: int,
    state: dict[str, Any],
    *,
    pair_timeout_s: float | None = None,
) -> int:
    if not progress_file.is_file():
        return offset
    try:
        with open(progress_file, "r", encoding="utf-8") as fh:
            fh.seek(offset)
            chunk = fh.read()
            new_offset = fh.tell()
    except OSError:
        return offset
    if not chunk:
        return new_offset
    for line in chunk.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("event")
        now_m = time.monotonic()
        ev_t = ev.get("t")
        if kind == "phase_start":
            state["current_phase"] = ev.get("phase")
            state["current_item"] = None
            state["current_pair"] = None
            state["current_pair_started_at"] = None
            state["current_pair_worker_t0"] = None
        elif kind == "phase_end":
            ph = ev.get("phase")
            if isinstance(ph, str):
                state["completed_phases"].add(ph)
                state["phase_timings_s"][ph] = ev.get("elapsed_s", 0.0)
            state["current_item"] = None
            state["current_pair"] = None
            state["current_pair_started_at"] = None
            state["current_pair_worker_t0"] = None
        elif kind == "parts_loaded":
            state["parts_loaded"] = ev.get("parts") or []
            if ev.get("backend"):
                state["backend"] = ev["backend"]
        elif kind == "item_start":
            state["current_phase"] = ev.get("phase") or state["current_phase"]
            state["current_item"] = ev.get("item")
        elif kind == "validity_defect":
            d = ev.get("defect")
            if isinstance(d, dict) and d not in state["validity_issues"]:
                state["validity_issues"].append(d)
        elif kind == "detached_defect":
            d = ev.get("defect")
            if isinstance(d, dict) and d not in state["detached_defects"]:
                state["detached_defects"].append(d)
        elif kind == "static_candidates":
            if not state["candidate_pairs"]:
                state["candidate_pairs"] = ev.get("pairs") or []
        elif kind == "pair_start":
            pair = ev.get("pair")
            if isinstance(pair, list) and len(pair) == 2:
                state["current_phase"] = "static_pairs"
                state["current_item"] = pair
                state["current_pair"] = (str(pair[0]), str(pair[1]))
                state["current_pair_started_at"] = now_m
                state["current_pair_worker_t0"] = float(ev_t) if isinstance(ev_t, (int, float)) else None
        elif kind == "pair_done":
            pair = ev.get("pair")
            w_t0 = state.get("current_pair_worker_t0")
            if isinstance(pair, list) and len(pair) == 2:
                pair_tup = (str(pair[0]), str(pair[1]))
                state["checked_pairs"].add(pair_tup)
                # M4: compute exact pair duration from worker monotonic timestamps (pair_done.t - pair_start.t)
                if w_t0 is not None and isinstance(ev_t, (int, float)):
                    dur_s = max(0.0, float(ev_t) - w_t0)
                    state["pair_durations_s"][f"{pair_tup[0]}||{pair_tup[1]}"] = round(dur_s, 6)
                    if pair_timeout_s is not None and dur_s > pair_timeout_s:
                        state["over_budget_pairs"].append({
                            "parts": [pair_tup[0], pair_tup[1]],
                            "duration_s": round(dur_s, 6),
                        })
            state["current_pair"] = None
            state["current_pair_started_at"] = None
            state["current_pair_worker_t0"] = None
            coll = ev.get("collision")
            if isinstance(coll, dict) and coll not in state["static_collisions"]:
                state["static_collisions"].append(coll)
            alw = ev.get("allowed")
            if isinstance(alw, dict) and alw not in state["allowed_hits"]:
                state["allowed_hits"].append(alw)
    return new_offset


def _run_guarded_audit(
    *,
    worker_base_args: list[str],
    timeout_s: float | None,
    pair_timeout_s: float | None,
    profile_phases: bool,
    step_sha: str | None,
    cad_sha: str | None,
    geom_manifest: dict[str, Any] | None,
    input_sha: str,
    revision: Any,
    as_json: bool,
) -> tuple[dict[str, Any], int]:
    """Run cad_dfa_audit in a parent-monitored worker subprocess with job-level & pair-stall timeout guards."""
    t_start = time.monotonic()
    state: dict[str, Any] = {
        "backend": None,
        "current_phase": "import",
        "current_item": None,
        "current_pair": None,
        "current_pair_started_at": None,
        "current_pair_worker_t0": None,
        "completed_phases": set(),
        "phase_timings_s": {},
        "parts_loaded": [],
        "validity_issues": [],
        "detached_defects": [],
        "candidate_pairs": [],
        "checked_pairs": set(),
        "timed_out_pairs": [],
        "over_budget_pairs": [],
        "pair_durations_s": {},
        "static_collisions": [],
        "allowed_hits": [],
    }
    script_path = str(Path(__file__).resolve())
    restarts = 0

    with tempfile.TemporaryDirectory(prefix="mechdfx_cad_guard_") as td:
        td_path = Path(td)
        while True:
            prog_file = td_path / f"progress_{restarts}.jsonl"
            res_file = td_path / f"result_{restarts}.json"
            skip_file = td_path / f"skip_{restarts}.json"

            cmd = [
                sys.executable,
                script_path,
                *worker_base_args,
                "--_worker-progress-file",
                str(prog_file),
                "--_worker-result-file",
                str(res_file),
            ]
            skip_all = [list(p) for p in sorted(state["checked_pairs"])] + list(state["timed_out_pairs"])
            if skip_all:
                skip_file.write_text(json.dumps(skip_all), encoding="utf-8")
                cmd += ["--_worker-skip-pairs-file", str(skip_file)]

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=None if profile_phases else subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            offset = 0
            pair_stalled = False
            overall_timed_out = False

            while True:
                offset = _ingest_progress_lines(prog_file, offset, state, pair_timeout_s=pair_timeout_s)
                rc = proc.poll()
                if rc is not None:
                    offset = _ingest_progress_lines(prog_file, offset, state, pair_timeout_s=pair_timeout_s)
                    break

                now_m = time.monotonic()
                elapsed = now_m - t_start
                if timeout_s is not None and elapsed >= timeout_s:
                    overall_timed_out = True
                    _kill_process_group(proc)
                    offset = _ingest_progress_lines(prog_file, offset, state, pair_timeout_s=pair_timeout_s)
                    break

                cur_pair = state.get("current_pair")
                cur_pair_t0 = state.get("current_pair_started_at")
                if pair_timeout_s is not None and cur_pair is not None and cur_pair_t0 is not None:
                    if (now_m - cur_pair_t0) >= pair_timeout_s:
                        pair_stalled = True
                        _kill_process_group(proc)
                        offset = _ingest_progress_lines(prog_file, offset, state, pair_timeout_s=pair_timeout_s)
                        pair_list = [cur_pair[0], cur_pair[1]]
                        if pair_list not in state["timed_out_pairs"]:
                            state["timed_out_pairs"].append(pair_list)
                        state["current_pair"] = None
                        state["current_pair_started_at"] = None
                        state["current_pair_worker_t0"] = None
                        break

                time.sleep(0.01)

            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

            if overall_timed_out:
                payload = _build_timeout_payload(
                    state=state,
                    timeout_s=timeout_s,
                    pair_timeout_s=pair_timeout_s,
                    step_sha=step_sha,
                    cad_sha=cad_sha,
                    geom_manifest=geom_manifest,
                    input_sha=input_sha,
                    revision=revision,
                    reason_prefix="OCCT audit exceeded wall-clock timeout",
                )
                return payload, EXIT_CODES["INCONCLUSIVE"]

            if pair_stalled:
                restarts += 1
                remaining_budget = (timeout_s - (time.monotonic() - t_start)) if timeout_s is not None else float("inf")
                timed_set = {(p[0], p[1]) for p in state["timed_out_pairs"]}
                remaining_pairs = [
                    p for p in state["candidate_pairs"]
                    if (p[0], p[1]) not in state["checked_pairs"] and (p[0], p[1]) not in timed_set
                ]
                if remaining_pairs and restarts <= MAX_PAIR_TIMEOUT_RESTARTS and remaining_budget > 2.0:
                    if profile_phases:
                        print(
                            f"[cad_dfa_audit] pair_timeout_s={pair_timeout_s}s triggered on {state['timed_out_pairs'][-1]}; "
                            f"resuming {len(remaining_pairs)} remaining pair(s) (restart {restarts}/{MAX_PAIR_TIMEOUT_RESTARTS})",
                            file=sys.stderr,
                            flush=True,
                        )
                    continue
                payload = _build_timeout_payload(
                    state=state,
                    timeout_s=timeout_s,
                    pair_timeout_s=pair_timeout_s,
                    step_sha=step_sha,
                    cad_sha=cad_sha,
                    geom_manifest=geom_manifest,
                    input_sha=input_sha,
                    revision=revision,
                    reason_prefix="OCCT pair timeout guard halted static pair sweep",
                )
                return payload, EXIT_CODES["INCONCLUSIVE"]

            # Worker exited cleanly (or errored/crashed)
            if res_file.is_file():
                worker_payload = json.loads(res_file.read_text(encoding="utf-8"))
                total_elapsed = time.monotonic() - t_start
                total_budget_exceeded = timeout_s is not None and total_elapsed > timeout_s
                over_budget_pairs = list(state["over_budget_pairs"])
                # Merge any collisions/allowed hits accumulated before a pair-timeout restart,
                # OR enforce M4 when completed pairs exceeded --pair-timeout-s or total elapsed exceeded --timeout-s!
                if state["timed_out_pairs"] or over_budget_pairs or total_budget_exceeded:
                    sc_block = worker_payload.setdefault("static_collisions", {"status": "INCONCLUSIVE", "collisions": [], "allowed_interferences": []})
                    for c_rec in state["static_collisions"]:
                        if c_rec not in sc_block["collisions"]:
                            sc_block["collisions"].append(c_rec)
                    for a_rec in state["allowed_hits"]:
                        if a_rec not in sc_block["allowed_interferences"]:
                            sc_block["allowed_interferences"].append(a_rec)
                    sc_block["status"] = "FAIL" if sc_block["collisions"] else "INCONCLUSIVE"
                    worker_payload["status"] = "INCONCLUSIVE"
                    worker_payload["timed_out"] = True
                    worker_payload["timed_out_phase"] = (
                        "static_pairs" if (state["timed_out_pairs"] or over_budget_pairs) else (state.get("current_phase") or "total_budget")
                    )
                    worker_payload["timeout_s"] = timeout_s
                    worker_payload["pair_timeout_s"] = pair_timeout_s
                    lims = list(worker_payload.get("open_limitations") or [])
                    if state["timed_out_pairs"]:
                        worker_payload["timed_out_pairs"] = list(state["timed_out_pairs"])
                        worker_payload["unchecked_pairs"] = list(state["timed_out_pairs"]) + list(worker_payload.get("unchecked_pairs") or [])
                        lims.append(
                            f"pair_timeout_s={pair_timeout_s}s triggered on {len(state['timed_out_pairs'])} static pair(s): "
                            f"{state['timed_out_pairs'][:20]}"
                        )
                    if over_budget_pairs:
                        worker_payload["over_budget_pairs"] = over_budget_pairs
                        worst_ob = max(over_budget_pairs, key=lambda x: x["duration_s"])
                        lims.append(
                            f"pair_timeout_s={pair_timeout_s}s exceeded on {len(over_budget_pairs)} completed static pair(s) "
                            f"(worst={worst_ob['parts']} at {worst_ob['duration_s']:.6f}s; M4 fail-closed)."
                        )
                    if total_budget_exceeded:
                        lims.append(
                            f"timeout_s={timeout_s}s exceeded on completion (elapsed={total_elapsed:.4f}s; M4 fail-closed)."
                        )
                    worker_payload["open_limitations"] = triad_c.dedupe_strings(lims)
                    if isinstance(worker_payload.get("triad_envelope"), dict):
                        worker_payload["triad_envelope"]["status"] = "INCONCLUSIVE"
                        worker_payload["triad_envelope"]["open_limitations"] = worker_payload["open_limitations"]
                    return worker_payload, EXIT_CODES["INCONCLUSIVE"]
                return worker_payload, EXIT_CODES.get(str(worker_payload.get("status")), int(proc.returncode or 1))

            # Worker crashed without writing a result (e.g. OCCT C++ segfault/abort) -> fail closed INCONCLUSIVE!
            payload = _build_timeout_payload(
                state=state,
                timeout_s=timeout_s,
                pair_timeout_s=pair_timeout_s,
                step_sha=step_sha,
                cad_sha=cad_sha,
                geom_manifest=geom_manifest,
                input_sha=input_sha,
                revision=revision,
                reason_prefix=f"OCCT worker exited abnormally (rc={proc.returncode})",
            )
            payload["timed_out"] = False
            payload["worker_returncode"] = int(proc.returncode)
            return payload, EXIT_CODES["INCONCLUSIVE"]


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        return _self_test()

    want_json = "--json" in args_list
    p = _SilentArgParser(description="Deterministic 3D CAD DfA, tool-envelope, support-graph & gap(z) audit.")
    p.add_argument("--step", type=Path, default=None, help="Multi-body STEP assembly file")
    p.add_argument("--plan", default=None, help="assembly_plan.json file (or '-' for stdin)")
    p.add_argument("--print-schema", action="store_true", help="Print the Draft 2020-12 JSON Schema and exit 0")
    p.add_argument("--list-parts", action="store_true", help="List loaded STEP part names, solid counts, volumes & bboxes")
    p.add_argument(
        "--export-mass-props",
        action="store_true",
        help="Export exact B-Rep volume, CoG, bbox, overall dims & optional mass_kg JSON for ergonomics/SSOT",
    )
    p.add_argument(
        "--export-cad-facts",
        action="store_true",
        help="Export full CAD B-Rep facts (overall dims, volumes, CoG, optional masses, pairwise min clearances)",
    )
    p.add_argument(
        "--densities-json",
        type=Path,
        default=None,
        help="Optional JSON mapping part name/glob (or 'default') -> density in kg/m^3 for --export-mass-props/--export-cad-facts",
    )
    p.add_argument("--backend", default="auto", choices=("auto", "freecad", "ocp"))
    p.add_argument(
        "--timeout-s",
        type=float,
        default=None,
        help="Parent-guarded whole-audit wall-clock timeout in seconds (emits valid INCONCLUSIVE JSON on timeout)",
    )
    p.add_argument(
        "--pair-timeout-s",
        type=float,
        default=None,
        help="Parent-guarded per-static-pair stall timeout in seconds (skips stalled pair into unchecked_pairs and resumes)",
    )
    p.add_argument(
        "--profile-phases",
        action="store_true",
        help="Emit flushed phase timing logs (import, validity, detached, static_pairs, ...) to stderr",
    )
    p.add_argument("--json", action="store_true", help="Emit strict JSON output")
    p.add_argument("--_worker-progress-file", type=Path, default=None, help=argparse.SUPPRESS)
    p.add_argument("--_worker-result-file", type=Path, default=None, help=argparse.SUPPRESS)
    p.add_argument("--_worker-skip-pairs-file", type=Path, default=None, help=argparse.SUPPRESS)
    try:
        ns = p.parse_args(args_list)
    except SystemExit as exc:
        return 0 if exc.code == 0 else _emit_error(want_json, "INVALID_ARGS", "Invalid CLI arguments")
    except _CLIUsageError as exc:
        return _emit_error(want_json, "INVALID_ARGS", str(exc))

    if ns.timeout_s is not None and (not math.isfinite(ns.timeout_s) or ns.timeout_s <= 0):
        return _emit_error(ns.json, "INVALID_ARGS", "--timeout-s must be a finite number > 0")
    if ns.pair_timeout_s is not None and (not math.isfinite(ns.pair_timeout_s) or ns.pair_timeout_s <= 0):
        return _emit_error(ns.json, "INVALID_ARGS", "--pair-timeout-s must be a finite number > 0")
    if ns.timeout_s is not None and ns.pair_timeout_s is not None and ns.pair_timeout_s > ns.timeout_s:
        return _emit_error(ns.json, "INVALID_ARGS", "--pair-timeout-s cannot exceed --timeout-s")

    if ns.print_schema:
        try:
            return _print_schema()
        except FileNotFoundError as exc:
            return _emit_error(ns.json, "MISSING_FILE", str(exc))

    extract_modes = [
        flag for flag, active in (
            ("--list-parts", ns.list_parts),
            ("--export-mass-props", ns.export_mass_props),
            ("--export-cad-facts", ns.export_cad_facts),
        )
        if active
    ]
    if len(extract_modes) > 1:
        return _emit_error(ns.json, "INVALID_ARGS", f"Mutually exclusive flags: {', '.join(extract_modes)}")
    if extract_modes and ns.plan is not None:
        return _emit_error(ns.json, "INVALID_ARGS", f"Cannot combine {extract_modes[0]} with --plan")
    if not extract_modes and ns.densities_json is not None:
        return _emit_error(ns.json, "INVALID_ARGS", "--densities-json applies only to --export-mass-props / --export-cad-facts")

    is_worker = ns._worker_result_file is not None

    if extract_modes:
        if ns.step is None:
            return _emit_error(
                ns.json, "INVALID_ARGS",
                "--list-parts / --export-mass-props / --export-cad-facts requires --step <assembly.step>",
            )
        if not ns.step.is_file():
            return _emit_error(ns.json, "MISSING_FILE", f"STEP file does not exist: {ns.step}")
        densities: dict[str, Any] | None = None
        densities_sha: str | None = None
        if ns.densities_json is not None:
            try:
                dens_bytes = ns.densities_json.read_bytes()
                densities_sha = hashlib.sha256(dens_bytes).hexdigest()
                densities = _loads_exact(dens_bytes.decode("utf-8"))
                if not isinstance(densities, dict):
                    raise ValueError("--densities-json must contain a JSON object mapping part/glob -> kg/m^3")
            except FileNotFoundError as exc:
                return _emit_error(ns.json, "MISSING_FILE", str(exc))
            except OSError as exc:
                return _emit_error(ns.json, "IO_ERROR", str(exc))
            except (_JSONFormatError, ValueError) as exc:
                return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))

        step_sha = hashlib.sha256(ns.step.read_bytes()).hexdigest()
        if not is_worker and (ns.timeout_s is not None or ns.pair_timeout_s is not None):
            w_args = ["--step", str(ns.step), extract_modes[0], "--backend", ns.backend, "--json"]
            if ns.densities_json is not None:
                w_args += ["--densities-json", str(ns.densities_json)]
            if ns.profile_phases:
                w_args.append("--profile-phases")
            in_sha = triad_c.hash_canonical_json({"step_sha256": step_sha, "mode": extract_modes[0], "densities_sha256": densities_sha})
            payload, rc = _run_guarded_audit(
                worker_base_args=w_args,
                timeout_s=ns.timeout_s,
                pair_timeout_s=ns.pair_timeout_s,
                profile_phases=bool(ns.profile_phases),
                step_sha=step_sha,
                cad_sha=step_sha,
                geom_manifest=None,
                input_sha=in_sha,
                revision=None,
                as_json=bool(ns.json or ns.export_mass_props or ns.export_cad_facts),
            )
            print(json.dumps(payload, indent=2, allow_nan=False))
            return rc

        backend = load_occt_backend(ns.backend)
        if backend is None:
            return _emit_error(
                ns.json, "OCCT_UNAVAILABLE",
                "No OCCT Python kernel found (tried OCP/build123d and FreeCAD Part).",
                status="INCONCLUSIVE",
            )
        reporter = _PhaseReporter(profile_phases=bool(ns.profile_phases), progress_file=ns._worker_progress_file)
        try:
            with _suppress_c_stdout(bool(ns.json or ns.export_mass_props or ns.export_cad_facts or is_worker)):
                reporter.phase_start("import", ns.step.name)
                shapes = backend.load_step(ns.step, validate=False)
                reporter.phase_end("import", f"parts={len(shapes)}")
                reporter.emit("parts_loaded", parts=sorted(shapes), backend=backend.name)
                val_issues = _check_shapes_validity(shapes, backend, reporter)
                if val_issues:
                    raise OCCTKernelError(f"Loaded part '{val_issues[0]['part']}' has {val_issues[0]['reason']}")
                if ns.export_cad_facts:
                    payload = export_cad_facts(
                        shapes, backend, densities_kg_m3=densities,
                        step_sha256=step_sha, densities_sha256=densities_sha,
                    )
                else:
                    payload = export_mass_properties(
                        shapes, backend, densities_kg_m3=densities,
                        step_sha256=step_sha, densities_sha256=densities_sha,
                    )
                payload["phase_timings_s"] = dict(reporter.timings)
        except OCCTKernelError as exc:
            return _emit_error(ns.json, "OCCT_KERNEL_ERROR", str(exc), status="INCONCLUSIVE", backend_name=backend.name)
        except OSError as exc:
            return _emit_error(ns.json, "IO_ERROR", str(exc))
        except ValueError as exc:
            return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))
        finally:
            reporter.close()
        if is_worker:
            ns._worker_result_file.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
            return 0
        if ns.json or ns.export_mass_props or ns.export_cad_facts:
            print(json.dumps(payload, indent=2, allow_nan=False))
        else:
            print(f"PARTS ({payload['part_count']}, backend={payload['backend']}):")
            for pname, info in payload["parts"].items():
                flag = " [DISCONNECTED!]" if info["disconnected"] else ""
                print(
                    f"  - {pname}: solids={info['solid_count']}, dims={info['overall_dims_mm']} mm, "
                    f"vol={info['volume_mm3']:.2f} mm^3, cog={info['cog_mm']}{flag}"
                )
        return 0

    if ns.plan is None:
        return _emit_error(
            ns.json, "INVALID_ARGS",
            "Provide --plan <assembly_plan.json|->, --list-parts, --export-mass-props, --export-cad-facts, or --print-schema",
        )

    try:
        if ns.plan == "-":
            plan_text = sys.stdin.read()
            plan_dir = Path.cwd()
        else:
            plan_path = Path(ns.plan)
            plan_text = plan_path.read_text(encoding="utf-8")
            plan_dir = plan_path.resolve().parent
        plan = _loads_exact(plan_text)
        validate_assembly_plan(plan)
    except FileNotFoundError as exc:
        return _emit_error(ns.json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(ns.json, "IO_ERROR", str(exc))
    except _JSONFormatError as exc:
        return _emit_error(ns.json, "INVALID_JSON", str(exc))
    except (ValueError, KeyError, TypeError) as exc:
        return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))

    if ns.step is None and not plan.get("part_files"):
        return _emit_error(ns.json, "INVALID_ARGS", "Provide --step <assembly.step> or 'part_files' inside assembly_plan.json")
    if ns.step is not None and not ns.step.is_file():
        return _emit_error(ns.json, "MISSING_FILE", f"STEP file does not exist: {ns.step}")

    step_sha = hashlib.sha256(ns.step.read_bytes()).hexdigest() if ns.step is not None else None
    part_file_shas: dict[str, str] = {}
    for pname, rel in sorted((plan.get("part_files") or {}).items()):
        pf = (plan_dir / rel).resolve()
        if pf.is_file():
            part_file_shas[str(pname)] = hashlib.sha256(pf.read_bytes()).hexdigest()
    has_part_files = bool(plan.get("part_files"))
    geom_manifest: dict[str, Any] = {
        "primary_step_sha256": step_sha,
        "part_files_sha256": part_file_shas,
    }
    eff_cad_sha = triad_c.hash_canonical_json(geom_manifest) if has_part_files else step_sha
    eff_in_sha = (
        triad_c.hash_canonical_json({"plan_sha256": triad_c.hash_text(plan_text), "geometry_manifest": geom_manifest})
        if has_part_files
        else triad_c.hash_text(plan_text)
    )

    if not is_worker and (ns.timeout_s is not None or ns.pair_timeout_s is not None):
        with tempfile.TemporaryDirectory(prefix="mechdfx_plan_stdin_") as p_td:
            worker_plan_arg = str(ns.plan)
            if ns.plan == "-":
                tmp_plan_p = Path(p_td) / "plan.json"
                tmp_plan_p.write_text(plan_text, encoding="utf-8")
                worker_plan_arg = str(tmp_plan_p)
            w_args = ["--plan", worker_plan_arg, "--backend", ns.backend, "--json"]
            if ns.step is not None:
                w_args += ["--step", str(ns.step)]
            if ns.profile_phases:
                w_args.append("--profile-phases")
            payload, rc = _run_guarded_audit(
                worker_base_args=w_args,
                timeout_s=ns.timeout_s,
                pair_timeout_s=ns.pair_timeout_s,
                profile_phases=bool(ns.profile_phases),
                step_sha=step_sha,
                cad_sha=eff_cad_sha,
                geom_manifest=geom_manifest if has_part_files else None,
                input_sha=eff_in_sha,
                revision=plan.get("revision"),
                as_json=bool(ns.json),
            )
        if ns.json:
            print(json.dumps(payload, indent=2, allow_nan=False))
        else:
            print(
                f"STATUS: {payload['status']} (backend={payload.get('backend')}, "
                f"parts={len(payload.get('parts_loaded') or [])}, timed_out={payload.get('timed_out', False)})"
            )
            for lim in payload.get("open_limitations") or []:
                print(f"  limitation: {lim}")
        return rc

    backend = load_occt_backend(ns.backend)
    if backend is None:
        return _emit_error(
            ns.json,
            "OCCT_UNAVAILABLE",
            (
                "No OCCT Python kernel found (tried FreeCAD Part and OCP/nanocct/build123d). "
                "Install FreeCAD or build123d/OCP to run 3D STEP geometric audits."
            ),
            status="INCONCLUSIVE",
        )

    skip_static_pairs: set[frozenset[str]] = set()
    if ns._worker_skip_pairs_file is not None and ns._worker_skip_pairs_file.is_file():
        raw_skip = json.loads(ns._worker_skip_pairs_file.read_text(encoding="utf-8"))
        for pair in raw_skip:
            if isinstance(pair, list) and len(pair) == 2:
                skip_static_pairs.add(frozenset((str(pair[0]), str(pair[1]))))

    reporter = _PhaseReporter(profile_phases=bool(ns.profile_phases), progress_file=ns._worker_progress_file)
    try:
        with _suppress_c_stdout(bool(ns.json or is_worker)):
            reporter.phase_start("import", ns.step.name if ns.step is not None else "part_files")
            shapes = load_shapes_for_plan(ns.step, plan, plan_dir, backend, validate=False)
            reporter.phase_end("import", f"parts={len(shapes)}")
            reporter.emit("parts_loaded", parts=sorted(shapes), backend=backend.name)
            val_issues = _check_shapes_validity(shapes, backend, reporter)
            payload = audit_assembly(
                shapes,
                plan,
                backend,
                step_sha256=step_sha,
                cad_sha256=eff_cad_sha,
                geometry_files_sha256=geom_manifest if has_part_files else None,
                input_sha256=eff_in_sha,
                reporter=reporter,
                skip_static_pairs=skip_static_pairs,
                validity_issues=val_issues,
            )
    except OCCTKernelError as exc:
        if is_worker:
            err_payload = {
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "backend": backend.name,
                "status": "INCONCLUSIVE",
                "error_code": "OCCT_KERNEL_ERROR",
                "error": str(exc),
                "phase_timings_s": dict(reporter.timings),
            }
            triad_c.attach_triad_envelope(
                err_payload,
                check_type="cad_dfa",
                input_sha256=eff_in_sha,
                cad_sha256=eff_cad_sha,
                revision=plan.get("revision"),
                open_limitations=[str(exc)],
            )
            ns._worker_result_file.write_text(json.dumps(err_payload, allow_nan=False), encoding="utf-8")
            return EXIT_CODES["INCONCLUSIVE"]
        return _emit_error(ns.json, "OCCT_KERNEL_ERROR", str(exc), status="INCONCLUSIVE", backend_name=backend.name)
    except FileNotFoundError as exc:
        return _emit_error(ns.json, "MISSING_FILE", str(exc))
    except OSError as exc:
        return _emit_error(ns.json, "IO_ERROR", str(exc))
    except (ValueError, KeyError, TypeError) as exc:
        return _emit_error(ns.json, "SCHEMA_ERROR", str(exc))
    finally:
        reporter.close()

    if is_worker:
        ns._worker_result_file.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        return EXIT_CODES[payload["status"]]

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
