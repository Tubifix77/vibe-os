"""Guard the existing user-facing application defaults against accidental drift."""

import unittest

from vibe_os.config import Config


class ConfigDefaultsTests(unittest.TestCase):
    def test_existing_llm_and_sandbox_defaults_are_preserved(self):
        config = Config()
        self.assertEqual(config.ollama_base, "http://localhost:11434")
        self.assertEqual(config.ollama_model, "qwen3:8b")
        self.assertEqual(config.container_image, "python:3.11-slim")
        self.assertEqual(config.container_lang, "python")
        self.assertEqual(config.container_network, "bridge")
        self.assertEqual(config.command_timeout, 30)

    def test_existing_agent_limits_are_preserved(self):
        config = Config()
        self.assertEqual(config.max_history, 10)
        self.assertEqual(config.max_retries, 3)
        self.assertEqual(config.max_loops, 15)
        self.assertEqual(config.max_output_lines, 50)


if __name__ == "__main__":
    unittest.main()
