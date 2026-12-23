"""The Skill documents links-only searches and the current package CLI version."""
from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "multi-search"


def _read(name: str) -> str:
    return (SKILL_DIR / name).read_text(encoding="utf-8")


def _package_version() -> str:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    assert match is not None
    return match.group(1)


class SkillCompatCheckTests(unittest.TestCase):
    def test_executor_uses_no_fetch_for_links_only_requests(self):
        executor = _read("references/executor.md")
        normalized = re.sub(r"\s+", " ", executor)
        self.assertRegex(
            normalized,
            r"(?i)links-only[^.]{0,200}--no-fetch",
            "executor.md must tell the executor to use --no-fetch for links-only requests",
        )

    def test_cli_install_section_matches_package_version_without_claiming_online_release(self):
        cli = _read("references/cli.md")
        install = cli.split("## Install", 1)[1].split("\n## ", 1)[0]
        self.assertIn(_package_version(), install)
        self.assertNotIn("is released", install.lower())
        self.assertNotIn("local candidate", cli.lower())
        self.assertNotIn("0.4.0", cli)


if __name__ == "__main__":
    unittest.main()
