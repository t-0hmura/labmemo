import os
import shutil
import unittest
from pathlib import Path

from helpers import harness_copy
from research_mem import sources
from research_mem.words import EN, JA


class HarnessLayout(unittest.TestCase):
    def setUp(self):
        self.root = harness_copy()
        self.addCleanup(shutil.rmtree, self.root)
        self.alpha = os.path.join(self.root, "projects", "alpha")

    def by_id(self, records):
        return {r["id"]: r for r in records}

    def test_project_map(self):
        ps = sources.harness_projects(os.path.join(self.root, "desk", "projects.tsv"))
        self.assertEqual([p[0] for p in ps], ["alpha", "beta"])
        self.assertEqual(ps[0][1], ["Alpha", "al"])
        self.assertEqual(ps[0][2], self.alpha)
        self.assertEqual(ps[0][3], "研究")

    def test_decisions_skip_the_index_and_keep_topics(self):
        rs = self.by_id(sources.decisions("alpha", os.path.join(self.alpha, "DECISIONS.md")))
        self.assertEqual(sorted(k for k in rs if ":D" in k), ["alpha:D2", "alpha:D3"])
        self.assertEqual(rs["alpha:D2"]["title"], "計算")
        self.assertEqual(rs["alpha:D2"]["date"], "2026-01-06")
        self.assertEqual(rs["alpha:D2"]["source"]["line"], 8)
        rejections = [r for r in rs.values() if r["kind"] == "rejection"]
        self.assertEqual(len(rejections), 1)
        self.assertIn("Embedding", rejections[0]["text"])

    def test_replaced_decisions_know_their_successor(self):
        rs = self.by_id(sources.replaced_decisions("alpha", os.path.join(self.alpha, "log", "decisions_replaced.md")))
        self.assertEqual(rs["alpha:D1"]["status"], "superseded")
        self.assertEqual(rs["alpha:D1"]["links"], {"replaced_by": "alpha:D3"})
        self.assertEqual(rs["alpha:D4"]["status"], "retracted")

    def test_decision_attribution_preserves_the_three_line_forms(self):
        path = Path(self.alpha) / "DECISIONS.md"
        for words, quote, marker, other_marker in [(EN, '"said this"', "(agent's choice)", "（agent が選択）"),
                                                   (JA, "「この通り」", "（agent が選択）", "(agent's choice)")]:
            with self.subTest(language=words.language):
                bodies = [f"Decision · {quote}", f"Choice · {marker}", "Legacy decision",
                          f"User quoted the marker · {words.quoted(marker)}", f"Choice · {other_marker}"]
                path.write_text("\n".join(f"D{n} 2026-11-28 · {body}" for n, body in enumerate(bodies, 1)), encoding="utf-8")
                for reader in (sources.decisions, sources.replaced_decisions):
                    records = reader("alpha", str(path), words)
                    self.assertEqual([r["by"] for r in records], ["user", "agent", "user", "user", "agent"])
                    self.assertEqual([r["text"] for r in records], bodies)
                    self.assertEqual([r["id"] for r in records], [f"alpha:D{n}" for n in range(1, 6)])

    def test_track_sections_and_constraints(self):
        rs = self.by_id(sources.track("alpha", os.path.join(self.alpha, "AGENTS.md")))
        self.assertEqual(rs["alpha:S1"]["kind"], "constraint")
        self.assertIn("角度拘束", rs["alpha:S1"]["text"])
        kinds = {r["title"]: r["kind"] for r in rs.values() if r["kind"] != "constraint"}
        self.assertEqual(kinds["今後の作業"], "todo")
        self.assertEqual(kinds["現状"], "state")

    def test_log_sections_and_incidents(self):
        rs = sources.log("alpha", os.path.join(self.alpha, "LOG.md"))
        self.assertEqual([r["kind"] for r in rs], ["incident", "log"])
        self.assertEqual(len({r["id"] for r in rs}), 2)
        self.assertEqual(rs[0]["date"], "2026-01-10")

    def test_shared_rules_skills_and_knowledge(self):
        rs = sources.harness_shared(self.root)
        must = [r for r in rs if r["kind"] == "rule" and r["title"].startswith("必ず守る")]
        self.assertEqual(sorted(r["scope"] for r in must), ["domain:研究", "domain:研究", "global"])
        self.assertTrue(any(r["id"].startswith("global:knowledge:tools/mdtool") for r in rs))
        self.assertTrue(any(r["id"] == "global:rules:原則" for r in rs))
        self.assertEqual(len({r["id"] for r in rs}), len(rs))

    def test_a_long_section_is_also_cut_at_its_subsections(self):
        path = Path(self.root, "long.md")
        filler = "word " * 1700                             # about 8,500 characters
        path.write_text("# Long\n\n## The author\nOpening.\n\n### README\nOne screen.\n%s\n\n### 必ず守る\n- A rule.\n\n"
                        "## Short\nKept whole.\n### Inside\nStays in Short.\n" % filler, encoding="utf-8")
        rs = {r["id"]: r for r in sources.markdown_sections(str(path), "global", "knowledge", "k", skip_must=True)}
        self.assertEqual(sorted(rs), ["k:README", "k:Short", "k:The-author"])
        self.assertEqual((rs["k:README"]["title"], rs["k:README"]["source"]["line"]), ("README (The author)", 6))      # the heading line, as for a ## section
        self.assertTrue(rs["k:README"]["text"].startswith("One screen."))
        self.assertEqual(rs["k:The-author"]["text"], "Opening.")
        self.assertIn("Stays in Short.", rs["k:Short"]["text"])

    def test_skill_description_keeps_section_records_and_uses_the_skill_path(self):
        skills = Path(self.root, "skills")
        directory = Path(self.root, "draft-helper")
        directory.mkdir()
        path = directory / "SKILL.md"
        path.write_text("---\nname: draft-helper\ndescription: >-\n  Revise a manuscript\n  for submission.\n"
                        "metadata:\n  version: 1\n---\n# Heading\n\nFirst paragraph.\n\n## Steps\nCheck references.\n",
                        encoding="utf-8")
        (skills / "draft-helper").symlink_to(directory, target_is_directory=True)
        records = self.by_id(sources.harness_shared(self.root))
        summary = records["global:skill:draft-helper"]
        self.assertEqual((summary["title"], summary["kind"], summary["scope"], summary["text"]),
                         ("draft-helper", "skill", "global", "Revise a manuscript for submission."))
        self.assertEqual(summary["source"], {"path": str(skills / "draft-helper" / "SKILL.md"), "line": 3, "end_line": 5})
        self.assertEqual(records["global:skill:draft-helper:Steps"]["text"], "Check references.")

        refs = directory / "references"                     # the other Markdown files of a linked skill
        refs.mkdir()
        (refs / "preferences.md").write_text("# Preferences\n\n## Words\nWrite memo, not note.\n", encoding="utf-8")
        (refs / "loop").symlink_to(directory, target_is_directory=True)     # a link back is read once
        records = self.by_id(sources.harness_shared(self.root))
        prefs = [r for i, r in records.items() if i.startswith("global:skill:draft-helper/references/preferences")]
        self.assertIn("Write memo, not note.", " ".join(r["text"] for r in prefs))
        self.assertFalse(any("/loop/" in i for i in records))

        path.write_text("---\nname: draft-helper\n---\n# Heading\n\nFirst paragraph.\nContinued.\n\nSecond.\n",
                        encoding="utf-8")
        summary, = sources.skill_summary(path)
        self.assertEqual(summary["text"], "First paragraph.\nContinued.")
        self.assertEqual(summary["source"]["line"], 6)

    def test_missing_files_give_nothing(self):
        self.assertEqual(sources.project_records("ghost", os.path.join(self.root, "nowhere")), [])


if __name__ == "__main__":
    unittest.main()
