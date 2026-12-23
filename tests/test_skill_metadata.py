"""Packaging, frontmatter, strict OpenAI Codex metadata, schemas, index sync, line-budget & anti-overfitting gates."""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

# Shared P0 anti-overfitting deny list (synchronized with .github/workflows/ci.yml)
ANTI_OVERFIT_PATTERNS = (
    r"\bcryostat\b",
    r"\bcryogenic\b",
    r"\bliquid\s+helium\b",
    r"\b4\s*k\s+stage\b",
    r"\baerospace\b",
    r"\bflight\s+qualified\b",
    r"\bautomotive\b",
    r"\bmedical\s+device\b",
    r"\bgost\b",
)


def test_skill_frontmatter_plugin_manifest_and_codex_openai_yaml():
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 230, f"SKILL.md has {len(lines)} lines (limit <= 230)"
    assert len(lines) <= 125, f"SKILL.md has {len(lines)} lines (target <= 125)"

    assert text.startswith("---\n")
    _, frontmatter, body = text.split("---", 2)
    data = yaml.safe_load(frontmatter)

    assert isinstance(data, dict)
    assert data["name"] == "mechdfx"
    assert data["license"] == "Apache-2.0"
    version = data["metadata"]["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)

    desc = str(data.get("description", "")).strip()
    assert desc and len(desc) <= 1024
    assert "Use when" in desc
    assert "Do NOT use" in desc
    assert ".step" in desc

    compat = str(data.get("compatibility", "")).strip()
    assert compat and len(compat) <= 500
    assert body.lstrip().startswith("# Mechanical Design & DfX")

    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    index = json.loads((ROOT / "skills_index.json").read_text(encoding="utf-8"))
    openai = yaml.safe_load((ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8"))

    assert plugin["name"] == "mechdfx"
    assert plugin["version"] == version
    assert isinstance(plugin.get("homepage"), str) and plugin["homepage"].startswith("https://")
    assert isinstance(plugin.get("repository"), str) and plugin["repository"].startswith("https://")
    assert index["version"] == version

    # Strict OpenAI Codex openai.yaml schema (interface + policy + optional dependencies only)
    assert isinstance(openai, dict)
    assert set(openai.keys()) <= {"interface", "policy", "dependencies"}
    iface = openai.get("interface")
    assert isinstance(iface, dict)
    assert isinstance(iface.get("display_name"), str) and iface["display_name"].strip()
    sd = str(iface.get("short_description", "")).strip()
    assert 25 <= len(sd) <= 64, f"short_description len={len(sd)} outside 25..64"
    dp = str(iface.get("default_prompt", "")).strip()
    assert "$mechdfx" in dp
    pol = openai.get("policy")
    assert isinstance(pol, dict) and isinstance(pol.get("allow_implicit_invocation"), bool)


def test_indexes_line_counts_schemas_and_router_links_match_tree():
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    ref_files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "references").glob("*.md"))
    script_files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "scripts").glob("*.py"))
    schema_files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "schemas").glob("*.schema.json"))

    ridx = json.loads((ROOT / "references_index.json").read_text(encoding="utf-8"))
    assert sorted(e["file"] for e in ridx["references"]) == ref_files
    for entry in ridx["references"]:
        actual_lines = (ROOT / entry["file"]).read_text(encoding="utf-8").splitlines()
        assert entry["lines"] == len(actual_lines), f"Stale line count in references_index.json for {entry['file']}"
        assert actual_lines[0].lstrip("# ").strip() == entry["title"]

    sidx = json.loads((ROOT / "skills_index.json").read_text(encoding="utf-8"))
    assert sorted(e["file"] for e in sidx["scripts"]) == script_files
    assert sorted(sidx["schemas"]) == schema_files
    assert sidx["reference_count"] == len(ref_files)

    for rel in ref_files + script_files:
        assert rel in skill, f"{rel} exists in repo but is not routed in SKILL.md"
    assert "schemas/*.schema.json" in skill


def test_anti_overfitting_zero_domain_lockin_in_skill_scripts_and_evals():
    targets = [
        ROOT / "SKILL.md",
        *sorted((ROOT / "scripts").glob("*.py")),
        *sorted((ROOT / "evals").glob("*.json")),
    ]
    for path in targets:
        low = path.read_text(encoding="utf-8").lower()
        for pat in ANTI_OVERFIT_PATTERNS:
            assert not re.search(pat, low), f"Domain-overfit pattern {pat!r} found in {path.relative_to(ROOT)}"
