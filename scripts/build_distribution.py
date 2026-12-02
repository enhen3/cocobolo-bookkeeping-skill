#!/usr/bin/env python3
"""Build source distribution variants without changing the ledger implementation.

Variants:
  github-full   Full source allowlist (includes tests/ and .github/).
  redskill      RedSkill-compatible source package.
  skill-install Ready-to-install WorkBuddy / 豆包工作 skill zip with SKILL.md at
                the archive root, keeping runtime scripts, examples, references,
                LICENSE.txt, COPYRIGHT.txt and third-party notices, and excluding
                tests/, .github/, .gitattributes and .gitignore.
  skill-market  Same file set as skill-install, plus strict validation for the
                Tencent WorkBuddy open-platform skill upload rules (root SKILL.md,
                required frontmatter keys, <=3 examples per language, no unquoted
                ': ' values, <=3 MiB compressed & uncompressed, max directory
                depth <=2, no __MACOSX/.DS_Store/dot-dirs).

Examples (output must stay outside the git repo):
  python scripts/build_distribution.py --variant skill-install --output /tmp/household-ledger-skill.zip
  python scripts/build_distribution.py --variant skill-market --output /tmp/household-ledger-skill-market.zip
"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
import maintain

ROOT = Path(__file__).resolve().parents[1]
RED_SUFFIXES = frozenset(".md .txt .html .htm .css .js .py .java .cpp .c .h .php .sh .bat .ps1 .json .xml .sql .ini .cfg .log .db .sqlite .sqlite3 .mdb .accdb .sys".split())
RED_EXCLUDED = frozenset({
    ".gitattributes",
    ".github/workflows/verify.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".gitignore",
    "docs/images/cumulative.jpg",
    "docs/images/overview.jpg",
    "docs/images/share.jpg",
    "references/images/fava-income-statement.jpg",
})
SKILL_INSTALL_EXCLUDED = frozenset({
    ".gitattributes",
    ".gitignore",
})
SKILL_INSTALL_EXCLUDED_PREFIXES = (".github/", "tests/")
SKILL_MARKET_NAME = "household-ledger-skill"
SKILL_MARKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SKILL_MARKET_REQUIRED_KEYS = (
    "name",
    "display_name",
    "display_name_en",
    "description",
    "description_zh",
    "description_en",
    "version",
    "author",
)
SKILL_MARKET_MAX_EXAMPLES = 3
SKILL_MARKET_MAX_BYTES = 3 * 1024 * 1024
SKILL_MARKET_MAX_DIR_DEPTH = 2
MAX_FILE = 10 * 1024 * 1024
MAX_TOTAL = 30 * 1024 * 1024


def _is_skill_install_excluded(path: str) -> bool:
    return path in SKILL_INSTALL_EXCLUDED or path.startswith(SKILL_INSTALL_EXCLUDED_PREFIXES)


def _parse_scalar_value(raw: str, key: str) -> str:
    if raw.startswith('"'):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"SKILL.md frontmatter key '{key}' has invalid double-quoted string: {exc.msg}"
            ) from exc
        if not isinstance(value, str):
            raise ValueError(f"SKILL.md frontmatter key '{key}' must be a string")
        return value
    if raw.startswith("'"):
        if len(raw) < 2 or not raw.endswith("'"):
            raise ValueError(f"SKILL.md frontmatter key '{key}' has unclosed single-quoted string")
        inner = raw[1:-1]
        out = []
        i = 0
        while i < len(inner):
            if inner[i] == "'":
                if i + 1 < len(inner) and inner[i + 1] == "'":
                    out.append("'")
                    i += 2
                else:
                    raise ValueError(f"SKILL.md frontmatter key '{key}' has unescaped single quote")
            else:
                out.append(inner[i])
                i += 1
        return "".join(out)
    if ": " in raw or raw.endswith(":"):
        raise ValueError(
            f"SKILL.md frontmatter key '{key}' contains unquoted ': ' (mapping values are not allowed); quote it with double quotes"
        )
    return raw


def _parse_inline_list(raw: str, key: str) -> list[str]:
    inner = raw[1:-1].strip()
    if not inner:
        return []
    items = []
    buf = []
    quote = None
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote == '"':
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(inner[i])
            elif ch == '"':
                quote = None
        elif quote == "'":
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and inner[i + 1] == "'":
                    i += 1
                    buf.append(inner[i])
                else:
                    quote = None
        else:
            if ch in ('"', "'"):
                quote = ch
                buf.append(ch)
            elif ch == ",":
                token = "".join(buf).strip()
                if not token:
                    raise ValueError(f"SKILL.md frontmatter key '{key}' has empty item in inline list")
                items.append(_parse_scalar_value(token, key))
                buf = []
            else:
                buf.append(ch)
        i += 1
    if quote is not None:
        raise ValueError(f"SKILL.md frontmatter key '{key}' has unclosed quote in inline list")
    token = "".join(buf).strip()
    if not token:
        raise ValueError(f"SKILL.md frontmatter key '{key}' has trailing comma or empty item in inline list")
    items.append(_parse_scalar_value(token, key))
    return items


def parse_skill_frontmatter(text: str) -> dict:
    """Parse simple flat YAML frontmatter without external dependencies."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md must start with YAML frontmatter delimited by '---'")
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("SKILL.md YAML frontmatter is missing closing '---'")
    data = {}
    for line_no, raw_line in enumerate(lines[1:end_idx], start=2):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw_line[0].isspace():
            raise ValueError(
                f"SKILL.md frontmatter line {line_no} uses unsupported indentation; use flat key: value or inline [...] lists"
            )
        key, sep, rest = raw_line.partition(":")
        if not sep:
            raise ValueError(f"SKILL.md frontmatter line {line_no} is missing ':'")
        key = key.strip()
        if not key or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError(f"SKILL.md frontmatter line {line_no} has invalid key: {key!r}")
        if key in data:
            raise ValueError(f"SKILL.md frontmatter has duplicate key: {key}")
        if rest and not rest[0].isspace():
            raise ValueError(f"SKILL.md frontmatter line {line_no} missing space after ':' for key '{key}'")
        raw_val = rest.strip()
        if not raw_val:
            data[key] = ""
        elif raw_val.startswith("["):
            if not raw_val.endswith("]"):
                raise ValueError(f"SKILL.md frontmatter key '{key}' has unclosed inline list")
            data[key] = _parse_inline_list(raw_val, key)
        else:
            data[key] = _parse_scalar_value(raw_val, key)
    return data


def validate_skill_frontmatter(text: str) -> dict:
    frontmatter = parse_skill_frontmatter(text)
    for key in SKILL_MARKET_REQUIRED_KEYS:
        value = frontmatter.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"skill-market SKILL.md missing or empty required frontmatter key: {key}")
    name = frontmatter["name"]
    if not SKILL_MARKET_NAME_RE.fullmatch(name):
        raise ValueError(f"skill-market SKILL.md name must match ^[a-z0-9][a-z0-9-]*$: {name!r}")
    if name != SKILL_MARKET_NAME:
        raise ValueError(f"skill-market SKILL.md name must equal {SKILL_MARKET_NAME!r}: {name!r}")
    for key in ("examples_zh", "examples_en"):
        if key in frontmatter:
            items = frontmatter[key]
            if not isinstance(items, list):
                raise ValueError(f"skill-market SKILL.md {key} must be an inline list")
            if len(items) > SKILL_MARKET_MAX_EXAMPLES:
                raise ValueError(
                    f"skill-market SKILL.md {key} allows at most {SKILL_MARKET_MAX_EXAMPLES} items, got {len(items)}"
                )
            if any(not isinstance(item, str) or not item.strip() for item in items):
                raise ValueError(f"skill-market SKILL.md {key} items must be non-empty strings")
    return frontmatter


def _validate_skill_market_paths(paths) -> int:
    max_depth = 0
    for entry in paths:
        norm = entry.replace("\\", "/")
        parts = Path(norm).parts
        if not parts:
            raise ValueError("skill-market contains empty entry path")
        if norm.startswith("__MACOSX") or "__MACOSX" in parts or ".DS_Store" in norm:
            raise ValueError("skill-market contains forbidden macOS metadata entry: " + entry)
        if any(part.startswith(".") for part in parts[:-1]):
            raise ValueError("skill-market contains forbidden dot-directory: " + entry)
        if parts[-1].startswith("."):
            raise ValueError("skill-market contains forbidden dotfile: " + entry)
        dir_depth = len(parts) - 1
        if dir_depth > SKILL_MARKET_MAX_DIR_DEPTH:
            raise ValueError(
                f"skill-market directory depth exceeds {SKILL_MARKET_MAX_DIR_DEPTH}: {entry} (depth {dir_depth})"
            )
        if dir_depth > max_depth:
            max_depth = dir_depth
    return max_depth


def verify_core(root):
    metadata = json.loads((root / "distribution.json").read_text(encoding="utf-8"))
    for name, expected in metadata["core_files_sha256"].items():
        actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError("core differs from declared source: " + name)
    return metadata


def refresh_hashes(root) -> dict:
    """Recompute core_files_sha256 in distribution.json from the current files."""
    root = Path(root).resolve()
    dist_path = root / "distribution.json"
    metadata = json.loads(dist_path.read_text(encoding="utf-8"))
    old_map = dict(metadata.get("core_files_sha256") or {})
    names = set(old_map.keys())
    if (root / "constraints.txt").is_file():
        names.add("constraints.txt")
    updated: dict[str, str] = {}
    changed: list[str] = []
    for name in sorted(names):
        path = root / name
        if not path.is_file():
            raise ValueError("missing core file declared in distribution.json: " + name)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        updated[name] = digest
        if old_map.get(name) != digest:
            changed.append(name)
    metadata["core_files_sha256"] = updated
    dist_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {"refreshed": len(updated), "changed": changed}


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
    for required in ("SKILL.md", "LICENSE.txt", "COPYRIGHT.txt", "requirements.txt", "constraints.txt", "scripts/run_month.py"):
        if required not in paths:
            raise ValueError("skill-install requires " + required)
    disallowed = [p for p in paths if _is_skill_install_excluded(p) or "/__pycache__/" in p or p.startswith((".git/", ".venv/"))]
    if disallowed:
        raise ValueError("skill-install contains disallowed paths: " + ", ".join(disallowed))
    return {"files": len(paths), "root_skill_md": True}


def validate_skill_market(root, paths, archive_path=None):
    root = Path(root)
    if "SKILL.md" not in paths:
        raise ValueError("skill-market requires root SKILL.md")
    max_depth = _validate_skill_market_paths(paths)
    validate_skill_install(paths)
    frontmatter = validate_skill_frontmatter((root / "SKILL.md").read_text(encoding="utf-8"))
    uncompressed_bytes = sum((root / p).stat().st_size for p in paths)
    if uncompressed_bytes > SKILL_MARKET_MAX_BYTES:
        raise ValueError(
            f"skill-market uncompressed size exceeds 3 MiB ({SKILL_MARKET_MAX_BYTES} bytes): {uncompressed_bytes}"
        )
    compressed_bytes = None
    if archive_path is not None:
        archive_path = Path(archive_path)
        compressed_bytes = archive_path.stat().st_size
        if compressed_bytes > SKILL_MARKET_MAX_BYTES:
            raise ValueError(
                f"skill-market compressed zip size exceeds 3 MiB ({SKILL_MARKET_MAX_BYTES} bytes): {compressed_bytes}"
            )
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if "SKILL.md" not in names:
                raise ValueError("skill-market zip must contain SKILL.md at root")
            _validate_skill_market_paths(names)
            zip_uncompressed = sum(info.file_size for info in archive.infolist())
            if zip_uncompressed > SKILL_MARKET_MAX_BYTES:
                raise ValueError(
                    f"skill-market zip uncompressed size exceeds 3 MiB ({SKILL_MARKET_MAX_BYTES} bytes): {zip_uncompressed}"
                )
            uncompressed_bytes = zip_uncompressed
    return {
        "files": len(paths),
        "root_skill_md": True,
        "name": frontmatter["name"],
        "version": frontmatter["version"],
        "max_dir_depth": max_depth,
        "uncompressed_bytes": uncompressed_bytes,
        "compressed_bytes": compressed_bytes,
        "examples_zh_count": len(frontmatter.get("examples_zh", [])),
        "examples_en_count": len(frontmatter.get("examples_en", [])),
    }


def build(root, variant, output):
    root = Path(root).resolve()
    paths = maintain.check_files(root)
    metadata = verify_core(root)
    if variant not in {"github-full", "redskill", "skill-install", "skill-market"}:
        raise ValueError("unknown distribution variant")
    if variant == "github-full" and metadata["build_kind"] != "github-full":
        raise ValueError("full build requires the full source package; a reduced package cannot restore omitted files")
    if variant == "redskill" and metadata["build_kind"] in {"skill-install", "skill-market"}:
        raise ValueError("redskill build requires the full source package; a reduced skill package cannot restore omitted files")
    if variant == "redskill":
        included = sorted(p for p in paths if p not in RED_EXCLUDED)
    elif variant in {"skill-install", "skill-market"}:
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
        elif variant in {"skill-install", "skill-market"}:
            excluded = sorted(set(metadata.get("excluded_source_files") or []) | (set(paths) - included_set))
        else:
            excluded = []
        staged_core = (
            {k: v for k, v in metadata["core_files_sha256"].items() if k in included_set}
            if variant in {"skill-install", "skill-market"}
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
        if variant == "skill-market":
            validate_skill_market(stage, included)
        package = maintain.build_review_package(Path(output), root=stage)
        market_check = validate_skill_market(stage, included, archive_path=Path(output)) if variant == "skill-market" else None
    result = {"candidate_version": metadata["candidate_version"], "build_kind": variant,
              "core_source_commit": metadata["core_source_commit"], "license_status": metadata["license_status"],
              "private_review_only": metadata.get("repository_visibility") != "public", "files": len(included), "sha256": package["sha256"],
              "redskill_static_validation": red}
    if skill_check is not None:
        result["skill_install_validation"] = skill_check
    if market_check is not None:
        result["skill_market_validation"] = market_check
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--refresh-hashes",
        action="store_true",
        help="Recompute core_files_sha256 in distribution.json from the current files and exit.",
    )
    parser.add_argument(
        "--variant",
        choices=["github-full", "redskill", "skill-install", "skill-market"],
        required=False,
        help=(
            "github-full: full source; redskill: RedSkill package; "
            "skill-install: WorkBuddy / 豆包工作 install zip (SKILL.md at root, no tests/ or .github/); "
            "skill-market: WorkBuddy open-platform market upload zip (same files as skill-install + strict WorkBuddy validator)"
        ),
    )
    parser.add_argument("--output", type=Path, required=False)
    args = parser.parse_args()
    if args.refresh_hashes:
        print(json.dumps(refresh_hashes(ROOT), ensure_ascii=False))
        return
    if not args.variant or not args.output:
        parser.error("--variant and --output are required unless --refresh-hashes is set")
    print(json.dumps(build(ROOT, args.variant, args.output), ensure_ascii=False))


if __name__ == "__main__":
    import utf8io
    utf8io.ensure()
    main()
