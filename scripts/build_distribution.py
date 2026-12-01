#!/usr/bin/env python3
"""Build source distribution variants without changing the ledger implementation.

Variants:
  github-full   Full source allowlist (includes tests/ and .github/).
  redskill      RedSkill-compatible source package.
  skill-install Ready-to-install WorkBuddy / 豆包工作 skill zip with SKILL.md at
                the archive root, keeping runtime scripts, examples, references,
                LICENSE.txt, COPYRIGHT.txt and third-party notices, and excluding
                tests/, .github/, .gitattributes and .gitignore.

Example (skill-install zip outside the repo):
  python scripts/build_distribution.py --variant skill-install --output /tmp/household-ledger-skill.zip
"""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
import maintain

ROOT = Path(__file__).resolve().parents[1]
RED_SUFFIXES = frozenset(".md .txt .html .htm .css .js .py .java .cpp .c .h .php .sh .bat .ps1 .json .xml .sql .ini .cfg .log .db .sqlite .sqlite3 .mdb .accdb .sys".split())
RED_EXCLUDED = frozenset({
    ".gitattributes",
    ".github/workflows/verify.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".gitignore",
    "references/images/fava-income-statement.jpg",
})
SKILL_INSTALL_EXCLUDED = frozenset({
    ".gitattributes",
    ".gitignore",
})
SKILL_INSTALL_EXCLUDED_PREFIXES = (".github/", "tests/")
MAX_FILE = 10 * 1024 * 1024
MAX_TOTAL = 30 * 1024 * 1024


def _is_skill_install_excluded(path: str) -> bool:
    return path in SKILL_INSTALL_EXCLUDED or path.startswith(SKILL_INSTALL_EXCLUDED_PREFIXES)


def verify_core(root):
    metadata = json.loads((root / "distribution.json").read_text(encoding="utf-8"))
    for name, expected in metadata["core_files_sha256"].items():
        actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError("core differs from declared source: " + name)
    return metadata


def validate_redskill(root, paths):
    if "SKILL.md" not in paths:
        raise ValueError("RedSkill requires root SKILL.md")
    unsupported = [p for p in paths if Path(p).suffix.lower() not in RED_SUFFIXES]
    if unsupported:
        raise ValueError("unsupported RedSkill suffix: " + ", ".join(unsupported))
    sizes = [(p, (root / p).stat().st_size) for p in paths]
    oversized = [p for p, size in sizes if size > MAX_FILE]
    if oversized or sum(size for _, size in sizes) > MAX_TOTAL:
        raise ValueError("RedSkill size limit exceeded")
    return {"files": len(paths), "total_bytes": sum(s for _, s in sizes),
            "max_file_bytes": max((s for _, s in sizes), default=0),
            "unsupported": [], "filter_would_drop": []}


def validate_skill_install(paths):
    for required in ("SKILL.md", "LICENSE.txt", "COPYRIGHT.txt", "requirements.txt", "scripts/run_month.py"):
        if required not in paths:
            raise ValueError("skill-install requires " + required)
    disallowed = [p for p in paths if _is_skill_install_excluded(p) or "/__pycache__/" in p or p.startswith((".git/", ".venv/"))]
    if disallowed:
        raise ValueError("skill-install contains disallowed paths: " + ", ".join(disallowed))
    return {"files": len(paths), "root_skill_md": True}


def build(root, variant, output):
    root = Path(root).resolve()
    paths = maintain.check_files(root)
    metadata = verify_core(root)
    if variant not in {"github-full", "redskill", "skill-install"}:
        raise ValueError("unknown distribution variant")
    if variant == "github-full" and metadata["build_kind"] != "github-full":
        raise ValueError("full build requires the full source package; a reduced package cannot restore omitted files")
    if variant == "redskill" and metadata["build_kind"] == "skill-install":
        raise ValueError("redskill build requires the full source package; a skill-install package cannot restore omitted files")
    if variant == "redskill":
        included = sorted(p for p in paths if p not in RED_EXCLUDED)
    elif variant == "skill-install":
        included = sorted(p for p in paths if not _is_skill_install_excluded(p))
    else:
        included = sorted(paths)
    included_set = set(included)
    with tempfile.TemporaryDirectory(prefix="ledger-distribution-stage-") as directory:
        stage = Path(directory)
        for name in included:
            destination = stage / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, destination)
        if variant == "redskill":
            excluded = sorted(RED_EXCLUDED)
        elif variant == "skill-install":
            excluded = sorted(set(metadata.get("excluded_source_files") or []) | (set(paths) - included_set))
        else:
            excluded = []
        staged_core = (
            {k: v for k, v in metadata["core_files_sha256"].items() if k in included_set}
            if variant == "skill-install"
            else dict(metadata["core_files_sha256"])
        )
        metadata = dict(metadata, build_kind=variant, excluded_source_files=excluded, core_files_sha256=staged_core)
        (stage / "distribution.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        release_manifest = json.loads((root / "release-files.json").read_text(encoding="utf-8"))
        release_manifest["files"] = included
        if "reviewed_images" in release_manifest:
            release_manifest["reviewed_images"] = {name: proof for name, proof in release_manifest["reviewed_images"].items() if name in included_set}
        (stage / "release-files.json").write_text(
            json.dumps(release_manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        verify_core(stage)
        red = validate_redskill(stage, included) if variant == "redskill" else None
        skill_check = validate_skill_install(included) if variant == "skill-install" else None
        package = maintain.build_review_package(Path(output), root=stage)
    result = {"candidate_version": metadata["candidate_version"], "build_kind": variant,
              "core_source_commit": metadata["core_source_commit"], "license_status": metadata["license_status"],
              "private_review_only": metadata.get("repository_visibility") != "public", "files": len(included), "sha256": package["sha256"],
              "redskill_static_validation": red}
    if skill_check is not None:
        result["skill_install_validation"] = skill_check
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--variant",
        choices=["github-full", "redskill", "skill-install"],
        required=True,
        help="github-full: full source; redskill: RedSkill package; skill-install: WorkBuddy / 豆包工作 install zip (SKILL.md at root, no tests/ or .github/)",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(ROOT, args.variant, args.output), ensure_ascii=False))


if __name__ == "__main__":
    import utf8io
    utf8io.ensure()
    main()
