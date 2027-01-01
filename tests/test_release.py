"""Protect release metadata without requiring Docker or network access."""

import re
import tomllib
import unittest
from pathlib import Path


@unittest.skipUnless(Path("compose.yaml").exists(), "requires host checkout")
class Release(unittest.TestCase):
    def test_release_metadata_agrees(self):
        version = tomllib.loads(Path("pyproject.toml").read_text())["project"][
            "version"
        ]
        packages = tomllib.loads(Path("uv.lock").read_text())["package"]
        self.assertEqual(
            [p["version"] for p in packages if p["name"] == "ro-cano"], [version]
        )
        images = re.findall(
            r"^\s*image:\s*ro-cano:(\S+)", Path("compose.yaml").read_text(), re.M
        )
        self.assertTrue(images)
        self.assertEqual(set(images), {version})
        self.assertEqual(
            Path("README.md").read_text().splitlines()[0], f"# Ro Cano · v{version}"
        )
        self.assertEqual(
            re.search(r"^## (\S+)", Path("CHANGELOG.md").read_text(), re.M)[1], version
        )
