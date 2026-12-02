"""WebUI configuration localization tests."""

import importlib.util
import re
import unittest
from pathlib import Path

from maibot_sdk.config import generate_plugin_config_schema

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("media_parser_settings", ROOT / "settings.py")
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("无法加载 settings.py")
SETTINGS_MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SETTINGS_MODULE)

CJK_RE = re.compile(r"[\u3400-\u9fff]")


class WebUiLocalizationTests(unittest.TestCase):
    def test_all_section_and_field_labels_are_chinese(self):
        schema = generate_plugin_config_schema(SETTINGS_MODULE.Settings)
        sections = schema["sections"]

        self.assertEqual(
            sections["general"]["fields"]["adapter_mode"]["label"], "消息适配器"
        )
        self.assertEqual(sections["bilibili"]["fields"]["enable"]["label"], "启用 B 站解析")
        self.assertTrue(sections["plugin"]["fields"]["config_version"]["hidden"])

        for section_name, section in sections.items():
            with self.subTest(section=section_name):
                self.assertRegex(section["title"], CJK_RE)
                self.assertRegex(section["description"], CJK_RE)
                for field_name, field in section["fields"].items():
                    with self.subTest(section=section_name, field=field_name):
                        self.assertNotEqual(field["label"], field_name)
                        self.assertRegex(field["label"], CJK_RE)
                        self.assertRegex(field["description"], CJK_RE)


if __name__ == "__main__":
    unittest.main()
