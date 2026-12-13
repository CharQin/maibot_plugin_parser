"""Plugin package and automatic dependency declaration tests."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_PACKAGES = {
    "aiofiles",
    "aiohttp",
    "apilmoji",
    "apscheduler",
    "beautifulsoup4",
    "bilibili-api-python",
    "curl-cffi",
    "gallery-dl",
    "imageio-ffmpeg",
    "json5",
    "msgspec",
    "pillow",
    "qrcode",
    "tqdm",
    "typing-extensions",
    "tzdata",
    "yarl",
    "yt-dlp",
}


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_name(line: str) -> str | None:
    value = line.split("#", 1)[0].strip()
    if not value or value.startswith("-"):
        return None
    match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", value)
    return normalized(match.group(1)) if match else None


class PackagingTests(unittest.TestCase):
    def test_manifest_declares_all_runtime_packages(self):
        manifest = json.loads((ROOT / "_manifest.json").read_text(encoding="utf-8"))
        declared = {
            normalized(item["name"])
            for item in manifest["dependencies"]
            if item.get("type") == "python_package"
        }
        self.assertEqual(declared, EXPECTED_PACKAGES)
        self.assertNotIn("maibot-plugin-sdk", declared)
        self.assertNotIn("httpx", declared)

    def test_requirements_match_manifest(self):
        manifest = json.loads((ROOT / "_manifest.json").read_text(encoding="utf-8"))
        declared = {
            normalized(item["name"])
            for item in manifest["dependencies"]
            if item.get("type") == "python_package"
        }
        requirements = {
            name
            for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if (name := requirement_name(line)) is not None
        }
        self.assertEqual(requirements, declared)

    def test_manifest_declares_api_call_capability(self):
        manifest = json.loads((ROOT / "_manifest.json").read_text(encoding="utf-8"))
        self.assertIn("api.call", manifest.get("capabilities", []))


if __name__ == "__main__":
    unittest.main()
