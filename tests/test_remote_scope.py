from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from desk import remote_scope, routing


class RemoteScope(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def catalog(self, rows):
        skills = []
        for ident, path, terms in rows:
            skills.append({
                "id": ident,
                "spaces": ["one"],
                "terms": terms,
                "path": str(path),
            })
        return routing.Catalog({
            "version": 1,
            "spaces": {"one": [str(self.root)]},
            "skills": skills,
            "cases": [],
        })

    def test_route_uses_catalog_and_caps_matches(self):
        rows = []
        for ident in ("a", "b", "c", "d", "e"):
            path = self.root / f"{ident}.md"
            path.write_text("private body", encoding="utf-8")
            rows.append((ident, path, ["summary"]))
        catalog = self.catalog(rows)
        with patch.object(remote_scope.routing, "load", return_value=catalog):
            result = remote_scope.scope(self.root, "route", ["summary task"])
        self.assertEqual([item["id"] for item in result["matches"]], ["a", "b", "c"])
        self.assertNotIn("private body", str(result))

    def test_skill_requires_current_match_and_returns_utf8_data(self):
        path = self.root / "guide.md"
        path.write_text("说明：数据正文", encoding="utf-8")
        catalog = self.catalog([("guide", path, ["summary"])])
        with patch.object(remote_scope.routing, "load", return_value=catalog):
            result = remote_scope.scope(self.root, "skill", ["summary", "guide"])
            self.assertEqual(result, {"id": "guide", "body": "说明：数据正文"})
            with self.assertRaises(ValueError):
                remote_scope.scope(self.root, "skill", ["unrelated", "guide"])

    def test_skill_rejects_symlink_large_and_invalid_utf8(self):
        target = self.root / "target.md"
        target.write_text("safe", encoding="utf-8")
        linked = self.root / "linked.md"
        linked.symlink_to(target)
        large = self.root / "large.md"
        large.write_bytes(b"x" * (64 * 1024 + 1))
        invalid = self.root / "invalid.md"
        invalid.write_bytes(b"\xff")

        for ident, path in (("linked", linked), ("large", large), ("invalid", invalid)):
            with self.subTest(ident=ident):
                catalog = self.catalog([(ident, path, ["summary"])])
                with patch.object(remote_scope.routing, "load", return_value=catalog):
                    with self.assertRaises(ValueError):
                        remote_scope.scope(self.root, "skill", ["summary", ident])

    def test_skill_rejects_non_markdown_and_non_regular_files(self):
        directory = self.root / "folder.md"
        directory.mkdir()
        plain = self.root / "guide.txt"
        plain.write_text("body", encoding="utf-8")
        for ident, path in (("folder", directory), ("plain", plain)):
            with self.subTest(ident=ident):
                catalog = self.catalog([(ident, path, ["summary"])])
                with patch.object(remote_scope.routing, "load", return_value=catalog):
                    with self.assertRaises(ValueError):
                        remote_scope.scope(self.root, "skill", ["summary", ident])

    def test_rules_lists_only_project_root_files_and_reads_named_file(self):
        (self.root / "AGENTS.md").write_text("root rule", encoding="utf-8")
        nested = self.root / "nested"
        nested.mkdir()
        (nested / "CLAUDE.md").write_text("nested rule", encoding="utf-8")
        with patch.object(remote_scope.routing, "load") as load:
            self.assertEqual(
                remote_scope.scope(self.root, "rules", []),
                {"files": ["AGENTS.md"]},
            )
            self.assertEqual(
                remote_scope.scope(self.root, "rules", ["AGENTS.md"]),
                {"name": "AGENTS.md", "body": "root rule"},
            )
            load.assert_not_called()
        with self.assertRaises(ValueError):
            remote_scope.scope(self.root, "rules", ["nested/CLAUDE.md"])

    def test_rules_reject_symlink_and_oversized_file(self):
        outside = self.root / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        (self.root / "AGENTS.md").symlink_to(outside)
        with self.assertRaises(ValueError):
            remote_scope.scope(self.root, "rules", ["AGENTS.md"])
        (self.root / "AGENTS.md").unlink()
        (self.root / "CLAUDE.md").write_bytes(b"x" * (64 * 1024 + 1))
        with self.assertRaises(ValueError):
            remote_scope.scope(self.root, "rules", ["CLAUDE.md"])

    def test_info_reports_local_metadata_without_remote_url(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "branch", "-M", "scope-test"], check=True
        )
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.name", "Scope Test"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.root), "config", "user.email", "scope@example.test"],
            check=True,
        )
        private_url = "https://example.test/private/repo.git"
        subprocess.run(
            ["git", "-C", str(self.root), "remote", "add", "origin", private_url],
            check=True,
        )
        tracked = self.root / "tracked.txt"
        tracked.write_text("initial", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "tracked.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "commit", "-qm", "initial"], check=True
        )

        result = remote_scope.scope(self.root, "info", [])
        self.assertEqual(result["git"]["branch"], "scope-test")
        self.assertTrue(result["git"]["head"])
        self.assertFalse(result["git"]["dirty"])
        self.assertGreater(result["disk_available_bytes"], 0)
        self.assertNotIn(private_url, str(result))
        tracked.write_text("changed", encoding="utf-8")
        result = remote_scope.scope(self.root, "info", [])
        self.assertTrue(result["git"]["dirty"])

    def test_bad_actions_and_argument_shapes_raise_value_error(self):
        for action, args in (
            ("other", []),
            ("info", ["extra"]),
            ("route", []),
            ("skill", ["only-query"]),
            ("rules", ["README.md"]),
            ("rules", ["AGENTS.md", "CLAUDE.md"]),
            ("route", [1]),
        ):
            with self.subTest(action=action, args=args):
                with self.assertRaises(ValueError):
                    remote_scope.scope(self.root, action, args)
        with self.assertRaises(ValueError):
            remote_scope.scope(self.root, "info", None)
        with self.assertRaises(ValueError):
            remote_scope.scope(Path("relative"), "info", [])


if __name__ == "__main__":
    unittest.main()
