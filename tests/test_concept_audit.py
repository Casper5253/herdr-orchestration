"""Behavior tests for tools/concept_audit.py (unittest, stdlib only)."""

from __future__ import annotations

import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import concept_audit as ca  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "concept_audit"
CHECK_IDS = [check.id for check in ca.REGISTRY]

_NESTED_MARKERS = {
    "discovery/nested/checkout/.git": "gitdir: ../.git/worktrees/checkout\n",
    "discovery/nested-repo/.git/HEAD": "ref: refs/heads/main\n",
    "container/first/.git/HEAD": "ref: refs/heads/main\n",
    "container/second/nested/.git/HEAD": "ref: refs/heads/main\n",
    "container/deep/one/three/.git/HEAD": "ref: refs/heads/main\n",
    "container/node_modules/pkg/.git/HEAD": "ref: refs/heads/main\n",
    "container/too/deep/one/two/.git/HEAD": "ref: refs/heads/main\n",
    "container_with_files/nested/.git/HEAD": "ref: refs/heads/main\n",
}

for _rel, _text in _NESTED_MARKERS.items():
    _path = FIXTURES / _rel
    _path.parent.mkdir(parents=True, exist_ok=True)
    if not _path.exists():
        _path.write_text(_text, encoding="utf-8")


def scan_check(check_id: str, variant: str) -> dict:
    result = ca.scan_repo(FIXTURES / check_id / variant, checks=[ca._CHECK_BY_ID[check_id]])
    return result["checks"][check_id]


class FixtureCoverage(unittest.TestCase):
    def test_every_check_has_a_positive_and_a_near_miss(self) -> None:
        for check_id in CHECK_IDS:
            with self.subTest(check=check_id):
                self.assertTrue((FIXTURES / check_id / "positive").is_dir())
                self.assertTrue((FIXTURES / check_id / "negative").is_dir())

    def test_positive_fixture_is_flagged(self) -> None:
        for check_id in CHECK_IDS:
            with self.subTest(check=check_id):
                self.assertGreaterEqual(
                    scan_check(check_id, "positive")["count"],
                    1,
                    f"{check_id} found nothing in its positive fixture",
                )

    def test_near_miss_is_not_flagged(self) -> None:
        for check_id in CHECK_IDS:
            with self.subTest(check=check_id):
                result = scan_check(check_id, "negative")
                self.assertEqual(result["count"], 0, f"{check_id} flagged its near-miss: {result}")


class ScanContract(unittest.TestCase):
    def test_scan_is_independent_of_file_order(self) -> None:
        root = FIXTURES / "ssot" / "positive"
        paths = ca._collect_paths(root)
        base = ca.scan_paths("fixture", root, paths)
        for seed in range(5):
            shuffled = list(paths)
            random.Random(seed).shuffle(shuffled)
            self.assertEqual(ca.scan_paths("fixture", root, shuffled), base)

    def test_result_shape_carries_counts_and_examples(self) -> None:
        result = ca.scan_repo(FIXTURES / "ssot" / "positive", checks=[ca._CHECK_BY_ID["ssot"]])
        self.assertTrue({"repo", "files_scanned", "lines_by_kind", "checks"} <= set(result))
        entry = result["checks"]["ssot"]
        self.assertEqual(entry["count"], 1)
        self.assertEqual(len(entry["examples"]), 1)
        self.assertEqual(set(entry["examples"][0]), {"file", "line", "detail"})

    def test_main_writes_both_scorecard_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            code = ca.main(["--out", str(out), str(FIXTURES / "grid8" / "positive")])
            self.assertEqual(code, 0)
            scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
            self.assertEqual(scorecard["repos"][0]["repo"], "positive")
            self.assertIn("checks_meta", scorecard)
            self.assertTrue((out / "scorecard.html").is_file())


class SelfCheck(unittest.TestCase):
    def test_rendered_page_passes_its_own_checks(self) -> None:
        payload = ca.build_payload(
            [
                {
                    "repo": "sample",
                    "files_scanned": 1,
                    "lines_by_kind": {"html": 1},
                    "checks": {
                        "accent": {
                            "count": 1,
                            "examples": [{"file": "x.css", "line": 1, "detail": "#ff0000 used 9x"}],
                        },
                        "loading": {
                            "count": 1,
                            "examples": [
                                {"file": "App.jsx", "line": 1, "detail": "3 spinner/Loading markers, 0 skeleton/shimmer"}
                            ],
                        },
                    },
                }
            ]
        )
        page = ca.render_html(payload)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "scorecard.html").write_text(page, encoding="utf-8")
            for check_id in ("grid8", "typescale", "contrast", "accent", "loading"):
                with self.subTest(check=check_id):
                    result = ca.scan_repo(Path(tmp), checks=[ca._CHECK_BY_ID[check_id]])
                    self.assertEqual(
                        result["checks"][check_id]["count"],
                        0,
                        f"page fails its own {check_id}: {result['checks'][check_id]}",
                    )


class RegressionFixes(unittest.TestCase):
    def test_discovery_skips_archived_and_nested_checkouts(self) -> None:
        result = ca.scan_repo(FIXTURES / "discovery")
        self.assertEqual(result["files_scanned"], 1)
        self.assertGreaterEqual(result["skipped_dirs"], 10)

    def test_long_line_html_is_scored_but_minified_css_is_skipped(self) -> None:
        result = ca.scan_repo(FIXTURES / "longline", checks=[ca._CHECK_BY_ID["grid8"]])
        self.assertEqual(result["files_scanned"], 1)
        self.assertGreaterEqual(result["checks"]["grid8"]["count"], 1)

    def test_typescale_keeps_surfaces_separate(self) -> None:
        self.assertEqual(scan_check("typescale", "negative_surfaces")["count"], 0)

    def test_typescale_skips_downloaded_documents(self) -> None:
        self.assertEqual(scan_check("typescale", "negative_download")["count"], 0)

    def test_backoff_ignores_string_literal_payload(self) -> None:
        self.assertEqual(scan_check("backoff", "negative_string")["count"], 0)

    def test_vacuous_requires_a_parsable_test_definition(self) -> None:
        self.assertEqual(scan_check("vacuous", "negative_no_def")["count"], 0)

    def test_ssot_ignores_tool_flags(self) -> None:
        self.assertEqual(scan_check("ssot", "negative_platform")["count"], 0)

    def test_golden_property_recognises_seeded_rng(self) -> None:
        self.assertEqual(scan_check("golden_property", "negative_seeded")["count"], 0)

    def test_loading_ignores_internal_review_tooling(self) -> None:
        self.assertEqual(scan_check("loading", "negative_art")["count"], 0)

    def test_shallow_ignores_added_keyword_arguments(self) -> None:
        self.assertEqual(scan_check("shallow", "negative_kwargs")["count"], 0)

    def test_accent_ignores_fillstyle_assignment(self) -> None:
        self.assertEqual(scan_check("accent", "negative_fillstyle")["count"], 0)

    def test_grid8_reports_the_full_property_name(self) -> None:
        result = scan_check("grid8", "property")
        self.assertGreaterEqual(result["count"], 1)
        self.assertIn("padding-left", result["examples"][0]["detail"])

    def test_review_checks_do_not_count_toward_headline(self) -> None:
        result = ca.scan_repo(FIXTURES / "comments" / "positive")
        self.assertGreaterEqual(result["review_total"], 1)
        self.assertEqual(result["scored_total"], 0)

    def test_empty_repo_is_flagged_not_scored_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = ca.scan_repo(Path(tmp))
        self.assertEqual(result["files_scanned"], 0)
        self.assertTrue(result["empty"])


class Q1393Fixes(unittest.TestCase):
    def test_git_root_detection(self) -> None:
        self.assertTrue(ca._is_git_root(ROOT))
        self.assertFalse(ca._is_git_root(FIXTURES))

    @mock.patch.object(ca, "_is_git_root", return_value=True)
    @mock.patch.object(ca, "_git_ls_files", return_value=["tracked.py"])
    def test_git_mode_uses_tracked_files(self, _ls, _is_git) -> None:
        root = FIXTURES / "gitmode"
        paths, _skipped = ca._collect_paths_report(root)
        rels = sorted(p.relative_to(root).as_posix() for p in paths)
        self.assertEqual(rels, ["tracked.py"])

    def test_nested_repo_directory_is_skipped(self) -> None:
        result = ca.scan_repo(FIXTURES / "discovery")
        self.assertEqual(result["files_scanned"], 1)

    def test_ssot_is_a_review_signal(self) -> None:
        result = ca.scan_repo(FIXTURES / "ssot" / "positive")
        self.assertEqual(result["scored_total"], 0)
        self.assertGreaterEqual(result["review_total"], 1)

    def test_conditional_skips_are_not_vacuous(self) -> None:
        self.assertEqual(scan_check("vacuous", "negative_conditional")["count"], 0)

    def test_unconditional_skips_still_count(self) -> None:
        self.assertGreaterEqual(scan_check("vacuous", "positive_unconditional")["count"], 1)


class Q1395NestedContainers(unittest.TestCase):
    def _run_main(self, path: Path) -> list[dict]:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            code = ca.main(["--out", str(out), str(path)])
            self.assertEqual(code, 0)
            return json.loads((out / "scorecard.json").read_text(encoding="utf-8"))["repos"]

    @staticmethod
    def _fake_is_git(path) -> bool:
        return (Path(path) / ".git").exists()

    @staticmethod
    def _fake_ls(path) -> list[str]:
        return [f.name for f in sorted(Path(path).iterdir()) if f.is_file() and f.suffix == ".py"]

    def test_container_with_no_own_files_scores_each_nested_repo(self) -> None:
        with mock.patch.object(ca, "_is_git_root", side_effect=self._fake_is_git), mock.patch.object(
            ca, "_git_ls_files", side_effect=self._fake_ls
        ):
            repos = self._run_main(FIXTURES / "container")
        names = {r["repo"]: r["files_scanned"] for r in repos}
        self.assertEqual(
            names,
            {
                "container/first": 1,
                "container/second/nested": 1,
                "container/deep/one/three": 1,
            },
        )

    def test_container_with_own_files_is_not_expanded(self) -> None:
        with mock.patch.object(ca, "_is_git_root", side_effect=self._fake_is_git), mock.patch.object(
            ca, "_git_ls_files", side_effect=self._fake_ls
        ):
            repos = self._run_main(FIXTURES / "container_with_files")
        self.assertEqual([(r["repo"], r["files_scanned"]) for r in repos], [("container_with_files", 1)])


if __name__ == "__main__":
    unittest.main()
