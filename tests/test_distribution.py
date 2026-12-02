"""Packaging regression tests using temporary, synthetic artifacts only."""
import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_distribution as dist
import maintain


class DistributionTests(unittest.TestCase):
    def test_unreviewed_or_changed_image_is_rejected(self):
        for name in ("references/images/example.jpg", "docs/images/example.jpg"):
            raw = b"\xff\xd8\xff" + b"synthetic-test-image" + b"\xff\xd9"
            proof = {"reviewed_images": {name: {"sha256": hashlib.sha256(raw).hexdigest(), "format": "JPEG", "synthetic": True}}}
            self.assertEqual(maintain.scan_content(name, raw, proof), [])
            self.assertIn("unverified_documentation_image", maintain.scan_content(name, raw + b"changed", proof))
            with self.assertRaises(UnicodeDecodeError):
                maintain.scan_content(name, raw, {})

    def test_readme_download_contract_and_preview_images(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(
            "https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip",
            text,
        )
        self.assertIn("https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest", text)
        self.assertIn("Code → Download ZIP", text)
        manifest = json.loads((ROOT / "release-files.json").read_text(encoding="utf-8"))
        for img in ("docs/images/overview.jpg", "docs/images/cumulative.jpg", "docs/images/share.jpg"):
            self.assertIn(img, text)
            self.assertIn(img, manifest["files"])
            self.assertIn(img, manifest["reviewed_images"])
            self.assertTrue((ROOT / img).is_file())

    def test_install_for_ai_doc_and_readme_prompt(self):
        manifest = json.loads((ROOT / "release-files.json").read_text(encoding="utf-8"))
        self.assertIn("INSTALL_FOR_AI.md", manifest["files"])
        install_path = ROOT / "INSTALL_FOR_AI.md"
        self.assertTrue(install_path.is_file())

        readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
        raw_url = "https://raw.githubusercontent.com/enhen3/cocobolo-bookkeeping-skill/main/INSTALL_FOR_AI.md"
        copy_prompt = f"请按 {raw_url} 的说明，帮我安装 Cocobolo 记账技能，装好后告诉我下一步。"
        self.assertIn(raw_url, readme_text)
        self.assertIn(copy_prompt, readme_text)

        install_text = install_path.read_text(encoding="utf-8")
        self.assertIn(
            "https://github.com/enhen3/cocobolo-bookkeeping-skill/releases/latest/download/household-ledger-skill-preview.zip",
            install_text,
        )
        self.assertIn("不需要 `sudo`", install_text)
        self.assertIn("~/.claude/skills/household-ledger-skill/", install_text)
        self.assertIn("%USERPROFILE%\\.claude\\skills\\household-ledger-skill\\", install_text)
        self.assertIn("~/.agents/skills/household-ledger-skill/", install_text)
        self.assertIn("%USERPROFILE%\\.agents\\skills\\household-ledger-skill\\", install_text)
        self.assertIn("WorkBuddy", install_text)
        self.assertIn("豆包工作", install_text)
        self.assertIn("导入技能", install_text)

    def test_image_review_cannot_hide_text_or_non_documentation_files(self):
        raw = b"synthetic secret text"
        for name in ("scripts/hidden.jpg", "references/images/example.jpg"):
            proof = {"reviewed_images": {name: {"sha256": hashlib.sha256(raw).hexdigest(), "format": "JPEG", "synthetic": True}}}
            self.assertIn("unverified_documentation_image", maintain.scan_content(name, raw, proof))

    def test_variant_manifest_and_repacking_are_consistent(self):
        metadata = json.loads((ROOT / "distribution.json").read_text(encoding="utf-8"))
        variants = ["redskill"]
        if metadata["build_kind"] == "github-full":
            variants.insert(0, "github-full")
        with tempfile.TemporaryDirectory(prefix="ledger-package-test-") as directory:
            tmp = Path(directory)
            for variant in variants:
                first = tmp / (variant + ".zip")
                receipt = dist.build(ROOT, variant, first)
                expected_private = metadata.get("repository_visibility") != "public"
                self.assertEqual(receipt["private_review_only"], expected_private)
                manifest = json.loads(first.with_suffix(".manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["private_review_only"], expected_private)
                extracted = tmp / variant
                with zipfile.ZipFile(first) as archive:
                    archive.extractall(extracted)
                    paths = archive.namelist()
                declared = json.loads((extracted / "release-files.json").read_text(encoding="utf-8"))["files"]
                self.assertEqual(paths, declared)
                self.assertEqual(dist.verify_core(extracted)["candidate_version"], metadata["candidate_version"])
                if variant == "redskill":
                    self.assertTrue(dist.RED_EXCLUDED.isdisjoint(paths))
                    self.assertEqual(dist.validate_redskill(extracted, paths)["filter_would_drop"], [])
                    with self.assertRaisesRegex(ValueError, "full build requires"):
                        dist.build(extracted, "github-full", tmp / "impossible.zip")
                second = tmp / (variant + "-repacked.zip")
                dist.build(extracted, variant, second)
                self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(),
                                 hashlib.sha256(second.read_bytes()).hexdigest())

    def test_skill_install_zip_has_root_skill_md_and_no_dev_or_test_files(self):
        metadata = json.loads((ROOT / "distribution.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="ledger-skill-install-test-") as directory:
            tmp = Path(directory)
            archive_path = tmp / "skill-install.zip"
            receipt = dist.build(ROOT, "skill-install", archive_path)
            self.assertEqual(receipt["build_kind"], "skill-install")
            self.assertTrue(receipt["skill_install_validation"]["root_skill_md"])
            extracted = tmp / "unpacked"
            with zipfile.ZipFile(archive_path) as archive:
                archive.extractall(extracted)
                paths = archive.namelist()
            self.assertIn("SKILL.md", paths)
            self.assertIn("README.md", paths)
            self.assertIn("INSTALL_FOR_AI.md", paths)
            self.assertIn("LICENSE.txt", paths)
            self.assertIn("COPYRIGHT.txt", paths)
            self.assertIn("requirements.txt", paths)
            self.assertIn("scripts/run_month.py", paths)
            self.assertIn("examples/demo_2026_11.json", paths)
            self.assertIn("references/third-party-licenses.md", paths)
            self.assertTrue(any(p.startswith("references/third-party-notices/") for p in paths))
            self.assertFalse(any(p.startswith("tests/") for p in paths))
            self.assertFalse(any(p.startswith(".github/") for p in paths))
            self.assertNotIn(".gitignore", paths)
            self.assertNotIn(".gitattributes", paths)
            self.assertEqual(dist.verify_core(extracted)["candidate_version"], metadata["candidate_version"])
            # Repacking skill-install is deterministic and cannot escalate back to github-full
            repacked = tmp / "skill-install-repacked.zip"
            dist.build(extracted, "skill-install", repacked)
            self.assertEqual(hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                             hashlib.sha256(repacked.read_bytes()).hexdigest())
            with self.assertRaisesRegex(ValueError, "full build requires"):
                dist.build(extracted, "github-full", tmp / "impossible-full.zip")
            with self.assertRaisesRegex(ValueError, "redskill build requires"):
                dist.build(extracted, "redskill", tmp / "impossible-red.zip")

    def test_skill_market_zip_builds_from_repo_and_passes_validator(self):
        metadata = json.loads((ROOT / "distribution.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="ledger-skill-market-test-") as directory:
            tmp = Path(directory)
            install_zip = tmp / "skill-install.zip"
            market_zip = tmp / "skill-market.zip"
            dist.build(ROOT, "skill-install", install_zip)
            receipt = dist.build(ROOT, "skill-market", market_zip)
            self.assertEqual(receipt["build_kind"], "skill-market")
            validation = receipt["skill_market_validation"]
            self.assertTrue(validation["root_skill_md"])
            self.assertEqual(validation["name"], "household-ledger-skill")
            self.assertEqual(validation["examples_zh_count"], 3)
            self.assertEqual(validation["examples_en_count"], 3)
            self.assertLessEqual(validation["max_dir_depth"], 2)
            self.assertLessEqual(validation["uncompressed_bytes"], 3 * 1024 * 1024)
            self.assertLessEqual(validation["compressed_bytes"], 3 * 1024 * 1024)

            with zipfile.ZipFile(install_zip) as inst_arc, zipfile.ZipFile(market_zip) as mkt_arc:
                self.assertEqual(mkt_arc.namelist(), inst_arc.namelist())
                paths = mkt_arc.namelist()
                extracted = tmp / "unpacked"
                mkt_arc.extractall(extracted)

            self.assertIn("SKILL.md", paths)
            self.assertFalse(any(p.startswith("__MACOSX") or ".DS_Store" in p for p in paths))
            self.assertEqual(dist.verify_core(extracted)["candidate_version"], metadata["candidate_version"])
            post_check = dist.validate_skill_market(extracted, paths, archive_path=market_zip)
            self.assertEqual(post_check["name"], "household-ledger-skill")

            # Repacking skill-market is deterministic and cannot escalate
            repacked = tmp / "skill-market-repacked.zip"
            dist.build(extracted, "skill-market", repacked)
            self.assertEqual(hashlib.sha256(market_zip.read_bytes()).hexdigest(),
                             hashlib.sha256(repacked.read_bytes()).hexdigest())
            with self.assertRaisesRegex(ValueError, "full build requires"):
                dist.build(extracted, "github-full", tmp / "impossible-full.zip")
            with self.assertRaisesRegex(ValueError, "redskill build requires"):
                dist.build(extracted, "redskill", tmp / "impossible-red.zip")

    def _make_synthetic_market_dir(self, root: Path, skill_md: str, extra_files=()):
        base_files = {
            "SKILL.md": skill_md,
            "LICENSE.txt": "GPL-2.0-only",
            "COPYRIGHT.txt": "Copyright",
            "requirements.txt": "openpyxl==3.1.5\n",
            "constraints.txt": "openpyxl==3.1.5\n",
            "scripts/run_month.py": "# stub\n",
        }
        for rel, content in base_files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
        paths = list(base_files.keys())
        for rel in extra_files:
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("synthetic\n", encoding="utf-8", newline="\n")
            paths.append(rel)
        return sorted(paths)

    @staticmethod
    def _valid_synthetic_skill_md(**overrides) -> str:
        fields = {
            "name": "household-ledger-skill",
            "display_name": '"Cocobolo_AI记账skill"',
            "display_name_en": '"Cocobolo AI Bookkeeping"',
            "description": '"Synthetic description"',
            "description_zh": '"合成中文简介"',
            "description_en": '"Synthetic English description"',
            "version": '"1.0.0-preview.20261202"',
            "author": '"Cocobolo（Soren）"',
            "examples_zh": '["示例一", "示例二", "示例三"]',
            "examples_en": '["Example one", "Example two", "Example three"]',
        }
        for key, value in overrides.items():
            if value is None:
                fields.pop(key, None)
            else:
                fields[key] = value
        lines = ["---"] + [f"{k}: {v}" for k, v in fields.items()] + ["---", "", "# Body", ""]
        return "\n".join(lines)

    def test_skill_market_validator_rejects_invalid_frontmatter_and_paths(self):
        with tempfile.TemporaryDirectory(prefix="ledger-market-neg-") as directory:
            tmp = Path(directory)

            # Baseline valid synthetic package (including depth-2 path) passes
            ok_root = tmp / "ok"
            ok_paths = self._make_synthetic_market_dir(
                ok_root,
                self._valid_synthetic_skill_md(),
                extra_files=("references/third-party-notices/x.txt",),
            )
            checked = dist.validate_skill_market(ok_root, ok_paths)
            self.assertEqual(checked["max_dir_depth"], 2)

            # Missing required key
            missing_root = tmp / "missing-key"
            missing_paths = self._make_synthetic_market_dir(
                missing_root, self._valid_synthetic_skill_md(author=None)
            )
            with self.assertRaisesRegex(ValueError, "missing or empty required frontmatter key: author"):
                dist.validate_skill_market(missing_root, missing_paths)

            # 4 examples (> 3)
            four_root = tmp / "four-examples"
            four_paths = self._make_synthetic_market_dir(
                four_root,
                self._valid_synthetic_skill_md(examples_zh='["一", "二", "三", "四"]'),
            )
            with self.assertRaisesRegex(ValueError, "examples_zh allows at most 3"):
                dist.validate_skill_market(four_root, four_paths)

            # Uppercase name
            upper_root = tmp / "upper-name"
            upper_paths = self._make_synthetic_market_dir(
                upper_root,
                self._valid_synthetic_skill_md(name="Household-Ledger-Skill"),
            )
            with self.assertRaisesRegex(ValueError, "name must match"):
                dist.validate_skill_market(upper_root, upper_paths)

            # Wrong lowercase name
            wrong_name_root = tmp / "wrong-name"
            wrong_name_paths = self._make_synthetic_market_dir(
                wrong_name_root,
                self._valid_synthetic_skill_md(name="other-skill"),
            )
            with self.assertRaisesRegex(ValueError, "name must equal"):
                dist.validate_skill_market(wrong_name_root, wrong_name_paths)

            # Unquoted colon-space value
            colon_root = tmp / "unquoted-colon"
            colon_paths = self._make_synthetic_market_dir(
                colon_root,
                self._valid_synthetic_skill_md(description="Note: unquoted colon breaks YAML"),
            )
            with self.assertRaisesRegex(ValueError, "unquoted ': '"):
                dist.validate_skill_market(colon_root, colon_paths)

            # Quoted colon-space value is accepted
            quoted_colon_root = tmp / "quoted-colon"
            quoted_colon_paths = self._make_synthetic_market_dir(
                quoted_colon_root,
                self._valid_synthetic_skill_md(description='"Note: quoted colon is fine"'),
            )
            self.assertEqual(
                dist.validate_skill_market(quoted_colon_root, quoted_colon_paths)["name"],
                "household-ledger-skill",
            )

            # Depth 3 path rejected
            deep_root = tmp / "depth-3"
            deep_paths = self._make_synthetic_market_dir(
                deep_root,
                self._valid_synthetic_skill_md(),
                extra_files=("a/b/c/x.txt",),
            )
            with self.assertRaisesRegex(ValueError, "directory depth exceeds 2"):
                dist.validate_skill_market(deep_root, deep_paths)

            # __MACOSX and .DS_Store entries rejected
            mac_root = tmp / "macosx"
            mac_paths = self._make_synthetic_market_dir(
                mac_root,
                self._valid_synthetic_skill_md(),
                extra_files=("__MACOSX/SKILL.md",),
            )
            with self.assertRaisesRegex(ValueError, "macOS metadata"):
                dist.validate_skill_market(mac_root, mac_paths)

            ds_root = tmp / "ds-store"
            ds_paths = self._make_synthetic_market_dir(
                ds_root,
                self._valid_synthetic_skill_md(),
                extra_files=("scripts/.DS_Store",),
            )
            with self.assertRaisesRegex(ValueError, "macOS metadata"):
                dist.validate_skill_market(ds_root, ds_paths)

    def test_redskill_rejects_unsupported_file_instead_of_silently_dropping(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "SKILL.md").write_text("synthetic skill")
            (root / "fixture.csv").write_text("synthetic")
            with self.assertRaisesRegex(ValueError, "unsupported RedSkill suffix"):
                dist.validate_redskill(root, ["SKILL.md", "fixture.csv"])

    def test_core_drift_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "example.py").write_text("changed")
            (root / "distribution.json").write_text(json.dumps({
                "core_files_sha256": {"example.py": hashlib.sha256(b"original").hexdigest()}}))
            with self.assertRaisesRegex(ValueError, "core differs"):
                dist.verify_core(root)
            refreshed = dist.refresh_hashes(root)
            self.assertEqual(refreshed["refreshed"], 1)
            self.assertEqual(refreshed["changed"], ["example.py"])
            dist.verify_core(root)


if __name__ == "__main__":
    unittest.main()
