"""Regression tests for the natural-format action parser."""

import unittest

from vibe_os.parser import parse_actions, strip_action_blocks


class ParserTests(unittest.TestCase):
    def test_bash_fence_becomes_shell_action(self):
        actions = parse_actions("Before\n```bash\nls -la /tmp\n```\nAfter")
        self.assertEqual(actions, [{"type": "shell", "command": "ls -la /tmp"}])

    def test_language_fence_with_path_becomes_file_action(self):
        actions = parse_actions(
            '```python\n# /tmp/hello.py\nprint("hello")\n```'
        )
        self.assertEqual(
            actions,
            [{"type": "write_file", "path": "/tmp/hello.py", "content": 'print("hello")'}],
        )

    def test_bash_path_comment_stays_a_shell_action(self):
        actions = parse_actions(
            "```bash\n# /tmp/script.sh\necho hello\n```"
        )
        self.assertEqual(actions[0]["type"], "shell")

    def test_bare_code_fence_is_ignored(self):
        self.assertEqual(parse_actions("```\nexample\n```"), [])

    def test_empty_code_fence_is_ignored(self):
        self.assertEqual(parse_actions("```python\n\n```"), [])

    def test_action_blocks_are_removed_from_spoken_prose(self):
        response = "Done.\n\n```bash\nls\n```"
        self.assertEqual(strip_action_blocks(response), "Done.")


if __name__ == "__main__":
    unittest.main()
