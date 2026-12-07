"""The operation and step columns of a scene, and the one string of a tool call that they match (mem-tree D113)."""

import unittest

from memo_cross import hook as H


def scene(**kw):
    s = {"name": "deliver", "prompt": "", "command": "", "paths": [], "projects": "*", "file": "/x/SKILL.md",
         "section": "", "operation": "", "step": ""}
    s.update(kw)
    return s


class OperationText(unittest.TestCase):
    def test_shell_command(self):
        self.assertEqual(H.operation_text("Bash", {"command": "git push origin main"}), "Bash git push origin main")
        self.assertEqual(H.operation_text("exec_command", {"command": ["git", "push"]}), "exec_command git push")
        self.assertEqual(H.operation_text("exec_command", {"cmd": "qsub -N j1 a.pbs"}), "exec_command qsub -N j1 a.pbs")

    def test_files(self):
        self.assertEqual(H.operation_text("Write", {"file_path": "/p/README.md", "content": "x"}), "Write /p/README.md")
        self.assertEqual(H.operation_text("NotebookEdit", {"notebook_path": "/p/a.ipynb"}), "NotebookEdit /p/a.ipynb")
        out = H.operation_text("mcp__claude-artifacts__publish_files",
                               {"files": [{"as": "index.html", "path": "/w/out.html"}], "title": "T"})
        self.assertEqual(out, "mcp__claude-artifacts__publish_files /w/out.html index.html")
        self.assertEqual(H.operation_text("mcp__claude-artifacts__publish_version", {"content": "<!DOCTYPE html>"}),
                         "mcp__claude-artifacts__publish_version")

    def test_patch(self):
        patch = "*** Begin Patch\n*** Update File: /p/docs/a.md\n@@\n-x\n+y\n*** Add File: /p/b.html\n+z\n*** End Patch\n"
        self.assertEqual(H.operation_text("apply_patch", patch), "apply_patch /p/docs/a.md /p/b.html")
        self.assertEqual(H.operation_text("apply_patch", {"input": patch}), "apply_patch /p/docs/a.md /p/b.html")

    def test_agent_skill_fetch(self):
        self.assertEqual(H.operation_text("Agent", {"subagent_type": "fork", "description": "draw fig", "prompt": "..."}),
                         "Agent fork draw fig")
        self.assertEqual(H.operation_text("Skill", {"skill": "dataviz", "args": ""}), "Skill dataviz")
        self.assertEqual(H.operation_text("WebFetch", {"url": "https://e.org", "prompt": "q"}), "WebFetch https://e.org")
        self.assertEqual(H.operation_text("Read", None), "Read")


class Columns(unittest.TestCase):
    def test_rules_and_mode(self):
        s, = H.compile_scenes([scene(operation="2, 8: ^Bash .*qsub", step="each: nodeuse")])
        self.assertEqual(s["op_rules"], (2, 8))
        self.assertEqual(s["step_mode"], "each")
        self.assertTrue(s["_op"].search("Bash cd /w &&\nqsub -N j1 a.pbs"))   # a command of several lines
        self.assertFalse(s["_op"].search("Read /w/qsub.md"))
        self.assertTrue(s["_step"].search("Bash nodeuse node01"))

    def test_defaults(self):
        s, = H.compile_scenes([scene(operation="^mcp__claude-artifacts__publish_", step="check\\.py scan")])
        self.assertIsNone(s["op_rules"])
        self.assertEqual(s["step_mode"], "context")
        t, = H.compile_scenes([scene()])
        self.assertIsNone(t["_op"])
        self.assertIsNone(t["_step"])

    def test_bad_pattern_drops_the_row(self):
        self.assertEqual(H.compile_scenes([scene(operation="5: (")]), [])

    def test_table_columns(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "scenes.tsv"), "w", encoding="utf-8") as f:
                f.write("scene\tprompt words\tcommand\tpath\tproject\toperation\tstep\tsource\n"
                        "deliver\t\t\t*.html\t*\t5: ^Write .*\\.html$\teach: check\\.py\tskills/p/SKILL.md\n")
            from memo_cross.words import EN
            row, = H.harness_scenes(d, EN)
            self.assertEqual(row["operation"], "5: ^Write .*\\.html$")
            self.assertEqual(row["step"], "each: check\\.py")
            self.assertEqual(row["file"], os.path.join(d, "skills/p/SKILL.md"))

if __name__ == "__main__":
    unittest.main()
