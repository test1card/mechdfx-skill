"""Packaging, frontmatter, OpenAI interface metadata, index sync, line-budget & anti-overfitting gates."""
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


def test_skill_frontmatter_openai_interface_and_version_sync():
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 230, f"SKILL.md has {len(lines)} lines (limit <= 230)"

    assert text.startswith("---\n")
    _, frontmatter, body = text.split("---", 2)
    data = yaml.safe_load(frontmatter)

    assert isinstance(data, dict)
    assert data["name"] == "mechdfx"
    assert data["license"] == "Apache-2.0"
    version = data["metadata"]["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert data["description"].strip()
    assert len(data["description"]) <= 1024
    assert body.lstrip().startswith("# Mechanical Design & DfX")

    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    index = json.loads((ROOT / "skills_index.json").read_text(encoding="utf-8"))
    openai = yaml.safe_load((ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8"))

    assert plugin["name"] == "mechdfx"
    assert plugin["version"] == version
    assert index["version"] == version
    assert openai["version"] == version

    # B30: OpenAI Codex interface presentation schema
    iface = openai.get("interface")
    assert isinstance(iface, dict)
    assert isinstance(iface.get("display_name"), str) and iface["display_name"].strip()
    assert isinstance(iface.get("short_description"), str) and iface["short_description"].strip()


def test_indexes_line_counts_and_router_links_match_tree():
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    ref_files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "references").glob("*.md"))
    script_files = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "scripts").glob("*.py"))

    ridx = json.loads((ROOT / "references_index.json").read_text(encoding="utf-8"))
    assert sorted(e["file"] for e in ridx["references"]) == ref_files
    for entry in ridx["references"]:
        actual_lines = (ROOT / entry["file"]).read_text(encoding="utf-8").splitlines()
        assert entry["lines"] == len(actual_lines), f"Stale line count in references_index.json for {entry['file']}"
        assert actual_lines[0].lstrip("# ").strip() == entry["title"]

    sidx = json.loads((ROOT / "skills_index.json").read_text(encoding="utf-8"))
    assert sorted(e["file"] for e in sidx["scripts"]) == script_files
    assert sidx["reference_count"] == len(ref_files)

    for rel in ref_files + script_files:
        assert rel in skill, f"{rel} exists in repo but is not routed in SKILL.md"


def test_anti_overfitting_zero_domain_lockin_in_skill_and_scripts():
    targets = [ROOT / "SKILL.md", *sorted((ROOT / "scripts").glob("*.py"))]
    for path in targets:
        low = path.read_text(encoding="utf-8").lower()
        for pat in ANTI_OVERFIT_PATTERNS:
            assert not re.search(pat, low), f"Domain-overfit pattern {pat!r} found in {path.relative_to(ROOT)}"
