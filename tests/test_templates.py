import json
from pathlib import Path
import unittest

import memory_reel

TEMPLATES = Path(memory_reel.__file__).with_name("templates.json")


class TemplatesTest(unittest.TestCase):
    def test_every_template_lists_tools_results_examples_and_what_to_say(self):
        templates = json.loads(TEMPLATES.read_text(encoding="utf-8"))["templates"]
        self.assertEqual(templates[0]["id"], "family-timecapsule")
        for template in templates:
            self.assertTrue(template["title"] and template["summary"] and template["ask"])
            self.assertTrue(template["results"] and template["steps"] and template["examples"])
            for result in template["results"]:
                self.assertTrue(all(result[key] for key in ("name", "ratio", "length", "quality", "music")))
            for step in template["steps"]:
                self.assertTrue(step["name"] and step["tool"])


if __name__ == "__main__":
    unittest.main()
