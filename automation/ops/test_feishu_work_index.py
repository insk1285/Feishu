import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import feishu_work_index as index


class ChangedTopicTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = self.root / "automation/ops/feishu_work_index.py"
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(index.__file__, self.script)
        self.notes = self.root / "automation/feishu/WORK_INDEX.md"
        self.notes.parent.mkdir()
        self.source = self.root / "automation/alpha.py"
        self.source.write_text("initial\n", encoding="utf-8")
        self.git("init", "--quiet")
        self.git("config", "user.email", "index-test@example.invalid")
        self.git("config", "user.name", "Work index test")
        self.commit()
        self.before_index = self.git("rev-parse", "HEAD")
        self.sections = ("## P0.1 Alpha\n검색어 A\n인계 first\n`automation/alpha.py`\n"
                         "## P0.2 Beta\n검색어 B\n인계 second\n")
        self.notes.write_text(self.sections, encoding="utf-8")
        self.commit()
        self.base = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", "fixture")

    def query(self, revision, *topics):
        return subprocess.check_output(
            [sys.executable, self.script, "--changed-only", "--since", revision, *topics],
            cwd=self.root, encoding="utf-8").splitlines()

    def test_existing_topic_with_deleted_path_and_changed_handoff(self):
        self.source.unlink()
        self.notes.write_text(self.sections.replace("second", "updated"), encoding="utf-8")
        self.commit()
        self.notes.write_text(self.sections, encoding="utf-8")  # uncommitted change
        self.assertEqual(self.query(self.base), ["P0.1  Alpha | first", "P0.2  Beta | updated"])
        self.assertEqual(self.query(self.base, "P0.2"), ["P0.2  Beta | updated"])

    def test_intro_and_unrelated_changes_do_not_select_topics(self):
        self.notes.write_text("New preface\n" + self.sections, encoding="utf-8")
        (self.root / "other").touch()
        self.commit()
        self.assertEqual(self.query(self.base), ["No selected topic changed."])

    def test_base_predating_index_and_identical_revision(self):
        self.assertEqual(len(self.query(self.before_index)), 2)
        self.assertEqual(self.query("HEAD"), ["No selected topic changed."])


if __name__ == "__main__":
    unittest.main()
