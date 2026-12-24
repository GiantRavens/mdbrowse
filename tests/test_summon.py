"""LLM calls: plain `claude -p` by default, an optional helper when configured."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from mdb import assist, summon

HELPER = '''
from pathlib import Path
NEUTRAL = Path(__file__).parent / "neutral"
def run_claude(prompt, **kw):
    return dict(kw, prompt=prompt)
'''


class SummonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"MDBROWSE_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MDB_LLM_HELPER", None)
        os.environ.pop("MDB_CLAUDE_MODEL", None)

    def test_plain_claude_without_a_helper(self):
        with mock.patch("mdb.summon.subprocess.run") as run:
            summon.run("hi", purpose="ask", timeout=5, input_text="body")
        self.assertEqual(run.call_args.args[0], ["claude", "-p", "hi"])
        self.assertEqual(run.call_args.kwargs["input"], "body")

    def test_plain_claude_passes_tool_flags_and_model(self):
        os.environ["MDB_CLAUDE_MODEL"] = "haiku"
        with mock.patch("mdb.summon.subprocess.run") as run:
            summon.run("hi", purpose="oracle", timeout=5,
                       args=["--allowedTools", "Read"])
        self.assertEqual(run.call_args.args[0],
                         ["claude", "-p", "hi", "--allowedTools", "Read",
                          "--model", "haiku"])

    def test_helper_in_data_folder_is_used(self):
        with open(os.path.join(self.tmp.name, "llm_receipt.py"), "w") as f:
            f.write(HELPER)
        got = summon.run("hi", purpose="ask", timeout=5)
        self.assertEqual(got["caller"], "mdbrowse.ask")
        self.assertEqual(got["args"], summon.LEAN)

    def test_assist_run_reaches_claude(self):
        with mock.patch("mdb.summon.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="ok\n", stderr="")
            self.assertEqual(assist._run("do", "body", "watch-digest").strip(), "ok")


if __name__ == "__main__":
    unittest.main()
