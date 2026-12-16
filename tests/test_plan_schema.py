"""The coding plan schema makes each mode carry the fields it needs.

Ollama turns the schema into a decoding grammar, so a branch the schema
rejects is one the model cannot generate. A tiny checker stands in for that
grammar here (jsonschema is not a dependency).
"""

import json
import unittest

from app.coding.coworker import WorkspaceCoworker


def _fits(item, branch):
    props = branch["properties"]
    if set(item) - set(props) or any(key not in item for key in branch["required"]):
        return False
    for key, value in item.items():
        rule = props[key]
        if not isinstance(value, str) or ("enum" in rule and value not in rule["enum"]):
            return False
        if len(value) < rule.get("minLength", 0):
            return False
    return True


def allowed(item):
    branches = WorkspaceCoworker.PLAN_SCHEMA["properties"]["files"]["items"]["anyOf"]
    return any(_fits(item, branch) for branch in branches)


class PlanSchemaTests(unittest.TestCase):
    def test_patch_must_carry_old_and_new_text(self):
        self.assertTrue(allowed({"path": "calc.py", "mode": "patch", "old_text": "def add", "new_text": "def add"}))
        self.assertTrue(allowed({"path": "calc.py", "mode": "patch", "old_text": "x = 1\n", "new_text": ""}))
        # The MiniCPM5 failure: a patch that names the change but writes no code.
        self.assertFalse(allowed({"path": "calc.py", "mode": "patch", "old_text": "def add",
                                  "purpose": "add sub"}))
        self.assertFalse(allowed({"path": "calc.py", "mode": "patch", "old_text": "", "new_text": "y"}))

    def test_whole_file_modes_must_carry_content(self):
        for mode in ("create", "replace", "append"):
            with self.subTest(mode=mode):
                self.assertTrue(allowed({"path": "a.py", "mode": mode, "content": "print(1)\n"}))
                self.assertFalse(allowed({"path": "a.py", "mode": mode}))
                self.assertFalse(allowed({"path": "a.py", "mode": mode, "content": ""}))
        self.assertFalse(allowed({"path": "a.py", "mode": "create", "old_text": "a", "new_text": "b"}))
        self.assertFalse(allowed({"path": "", "mode": "create", "content": "x"}))
        self.assertFalse(allowed({"path": "a.py", "mode": "delete", "content": "x"}))

    def test_schema_is_plain_json_for_ollama(self):
        schema = json.loads(json.dumps(WorkspaceCoworker.PLAN_SCHEMA))
        self.assertEqual(schema["required"], ["files", "summary"])
        self.assertEqual(len(schema["properties"]["files"]["items"]["anyOf"]), 2)


if __name__ == "__main__":
    unittest.main()
