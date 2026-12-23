"""Review fix 19: README, docs index, and CONTEXT stay in sync with the code."""
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
DOCS = ROOT / "docs"
DOC_INDEX = DOCS / "README.md"
CONTEXT = ROOT / "CONTEXT.md"
PAGES_JS = ROOT / "desktop" / "ui" / "pages.js"

PAGE_PATTERN = re.compile(
    r"\{\s*id:\s*'([^']+)',\s*label:\s*'([^']+)',\s*number:\s*'([^']+)'"
)
LINK_PATTERN = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def _pages():
    source = PAGES_JS.read_text(encoding="utf-8")
    return [
        {"id": match.group(1), "label": match.group(2), "number": match.group(3)}
        for match in PAGE_PATTERN.finditer(source)
    ]


def _readme_rows(readme_text):
    return [
        (number, label.strip())
        for number, label in re.findall(r"^\| (\d{2}) ([^|]+?) \|", readme_text, re.MULTILINE)
    ]


def _local_links(path):
    text = path.read_text(encoding="utf-8")
    for raw in LINK_PATTERN.findall(text):
        target = raw.strip()
        if target.startswith(("#", "http://", "https://", "mailto:")):
            continue
        yield target.split("#", 1)[0]


class ReadmeDesktopTests(unittest.TestCase):
    def test_desktop_section_lists_exactly_the_pages_the_ui_mounts(self):
        pages = _pages()
        self.assertEqual(len(pages), 8, "pages.js must define the eight management pages")
        self.assertEqual(
            [(page["number"], page["label"]) for page in pages],
            [("01", "概览与测试"), ("02", "安装 CLI"), ("03", "Agent Skill"),
             ("04", "服务商"), ("05", "用量"), ("06", "搜索设置"),
             ("07", "抓取设置"), ("08", "Cookie 导入")],
        )
        readme = README.read_text(encoding="utf-8")
        self.assertIn("共 8 个页面", readme)
        rows = _readme_rows(readme)
        self.assertEqual(
            rows,
            [(page["number"], page["label"]) for page in pages],
            "README desktop table must match desktop/ui/pages.js in order and label",
        )

    def test_desktop_capabilities_are_described(self):
        readme = README.read_text(encoding="utf-8")
        for capability in (
            "安装 CLI",
            "Agent Skill",
            "服务商",
            "用量",
            "搜索设置",
            "Cookie 导入",
            "~/.multi-search/keys.json",
            "bundle 的信任锚",
            "Job Object",
        ):
            with self.subTest(capability=capability):
                self.assertIn(capability, readme)

    def test_stale_claims_are_gone(self):
        readme = README.read_text(encoding="utf-8")
        self.assertNotIn("尚不提供 UI 安装", readme)
        self.assertNotIn("doctor` tool", readme)
        self.assertNotIn("doctor tool", readme)


class ReadmeCredentialTests(unittest.TestCase):
    def test_credential_precedence_matches_the_core(self):
        readme = README.read_text(encoding="utf-8")
        self.assertIn("环境变量（`env`）> `~/.multi-search/keys.json`（`keys_file`）", readme)
        for gone in ("credential_store", "Windows 凭据库", "migrate-legacy", "旧配置迁移", "Cookie 托管"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, readme)

    def test_legacy_keys_file_copy_is_documented(self):
        readme = README.read_text(encoding="utf-8")
        self.assertIn("`~/.search-keys.json` 只在新文件不存在时被原样复制一次", readme)
        self.assertIn("DPAPI 加密条目不再读取", readme)

    def test_documented_subcommands_exist_in_the_cli(self):
        from multi_search_mcp.cli import build_parser

        parser = build_parser()
        subcommands = set(parser._subparsers._group_actions[0].choices)
        readme = README.read_text(encoding="utf-8")
        for name in subcommands:
            with self.subTest(subcommand=name):
                self.assertIn(f"`{name}", readme)


class DocsIndexTests(unittest.TestCase):
    def test_index_exists_and_covers_every_document(self):
        self.assertTrue(DOC_INDEX.is_file(), "docs/README.md index is missing")
        index = DOC_INDEX.read_text(encoding="utf-8")
        documents = sorted(
            path.name for path in DOCS.glob("*.md") if path.name != "README.md"
        )
        self.assertGreater(len(documents), 20)
        for name in documents:
            with self.subTest(document=name):
                self.assertIn(name, index, f"docs/README.md does not list {name}")

    def test_archived_architecture_lives_under_history_and_is_labelled(self):
        for name in ("architecture-simple.md", "mcp-dispatch.md"):
            with self.subTest(document=name):
                self.assertFalse((DOCS / name).exists(), f"{name} must be archived")
                archived = DOCS / "history" / name
                self.assertTrue(archived.is_file())
                self.assertIn("已归档", archived.read_text(encoding="utf-8"))
        for name in (
            "current-architecture.html",
            "current-architecture.mmd",
            "current-architecture.svg",
        ):
            with self.subTest(document=name):
                self.assertFalse((DOCS / name).exists(), f"{name} must be archived")
                self.assertTrue((DOCS / "history" / name).is_file())
        index = DOC_INDEX.read_text(encoding="utf-8")
        self.assertIn("历史架构（已归档）", index)
        for name in (
            "architecture-simple.md",
            "mcp-dispatch.md",
            "current-architecture.html",
            "current-architecture.mmd",
            "current-architecture.svg",
        ):
            with self.subTest(document=name):
                self.assertIn(name, index)

    def test_index_marks_historical_mcp_context(self):
        index = DOC_INDEX.read_text(encoding="utf-8")
        self.assertIn("server.py", index)
        self.assertIn("历史记录", index)


class ContextTests(unittest.TestCase):
    def test_context_covers_desktop_concepts(self):
        text = CONTEXT.read_text(encoding="utf-8")
        for term in (
            "受管 CLI",
            "bundle 锚点",
            "Key 文件（Keys file）",
            "受管 Skill",
            "skill_version",
            "Twitter Cookie 导入",
        ):
            with self.subTest(term=term):
                self.assertIn(term, text)
        self.assertIn("docs/README.md", text)

    def test_backup_retention_matches_install_behavior(self):
        text = CONTEXT.read_text(encoding="utf-8")
        self.assertNotIn("旧版本保留为可回滚的引用", text)
        self.assertIn("backup-*", text)
        self.assertIn("删除", text)

    def test_home_resolution_contract_is_documented(self):
        for path in (README, CONTEXT, ROOT / "docs" / "glossary.md"):
            with self.subTest(doc=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIn("USERPROFILE", text)
                self.assertIn("HOMEDRIVE", text)
                self.assertIn("HOMEPATH", text)
        cli_ref = (ROOT / "skills" / "multi-search" / "references" / "cli.md").read_text(encoding="utf-8")
        self.assertNotIn("`USERPROFILE` on Windows and `HOME` elsewhere", cli_ref)
        self.assertIn("HOMEDRIVE", cli_ref)


class DocContractSyncTests(unittest.TestCase):
    def test_route_timeout_doc_matches_code_bounds(self):
        from multi_search_mcp.src.search import resolve

        table = (DOCS / "route-capability-table.md").read_text(encoding="utf-8")
        expected = f"{resolve.TIMEOUT_MIN}–{resolve.TIMEOUT_MAX}"
        self.assertIn(f"否则须为 {expected} 的整数", table)
        self.assertNotIn("否则须为 1–60 的整数", table)
        self.assertIn("1–60 秒", table)

    def test_docs_match_package_version_without_claiming_online_release(self):
        import json

        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        pkg_version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject).group(1)
        desktop_pkg = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))["version"]
        tauri_conf = json.loads(
            (ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )["version"]
        cargo = (ROOT / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
        cargo_version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', cargo).group(1)
        self.assertEqual({pkg_version, desktop_pkg, tauri_conf, cargo_version}, {pkg_version})

        readme = README.read_text(encoding="utf-8")
        self.assertIn(f"**{pkg_version}**", readme)
        self.assertNotIn(f"**{pkg_version}**（已发布）", readme)
        self.assertNotIn("当前版本为 **0.4.1**", readme)

        cli_ref = (ROOT / "skills" / "multi-search" / "references" / "cli.md").read_text(encoding="utf-8")
        install = cli_ref.split("## Install", 1)[1].split("\n## ", 1)[0]
        self.assertIn(pkg_version, install)
        self.assertNotIn("is released", install.lower())

    def test_search_settings_page_number_is_06_not_05(self):
        readme = README.read_text(encoding="utf-8")
        cli_ref = (ROOT / "skills" / "multi-search" / "references" / "cli.md").read_text(encoding="utf-8")
        self.assertNotIn("05 搜索设置", readme)
        self.assertIn("06 搜索设置", readme)
        self.assertNotIn("搜索源与凭据", readme)
        self.assertNotIn("desktop page 05", cli_ref)
        self.assertIn("desktop page 06", cli_ref)

    def test_glossary_systemone_points_to_current_keys_file(self):
        glossary = (DOCS / "glossary.md").read_text(encoding="utf-8")
        line = next(row for row in glossary.splitlines() if "**reranker / 重排器**" in row)
        self.assertIn("`SYSTEMONE_API_KEY` → `~/.multi-search/keys.json`", line)
        self.assertNotIn("`SYSTEMONE_API_KEY` → `~/.search-keys.json`", line)
        self.assertIn("原样复制一次", line)

    def test_mark_exhausted_doc_avoids_plaintext_argv(self):
        readme = README.read_text(encoding="utf-8")
        self.assertNotIn("mark_exhausted <jina-key>", readme)
        self.assertIn("mark_exhausted --stdin", readme)
        self.assertIn("mark_exhausted --fingerprint", readme)
        self.assertIn("mark_exhausted --key-id", readme)

    def test_ci_workflow_comment_reflects_cross_platform_and_retired_dpapi(self):
        workflow = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
        self.assertNotIn("The desktop app targets Windows: credential store, DPAPI", workflow)
        self.assertIn("legacy SQLite DPAPI entries are no longer read", workflow)
        readme = README.read_text(encoding="utf-8")
        self.assertIn("desktop-linux", readme)
        self.assertIn("desktop-release.yml", readme)
        self.assertIn("prepare_desktop_release.py", readme)


class LocalLinkTests(unittest.TestCase):
    def test_readme_local_links_resolve(self):
        for target in _local_links(README):
            with self.subTest(link=target):
                self.assertTrue((ROOT / target).exists(), f"README link does not resolve: {target}")

    def test_docs_index_local_links_resolve(self):
        for target in _local_links(DOC_INDEX):
            with self.subTest(link=target):
                self.assertTrue(
                    (DOC_INDEX.parent / target).exists(),
                    f"docs/README.md link does not resolve: {target}",
                )

    def test_context_local_links_resolve(self):
        for target in _local_links(CONTEXT):
            with self.subTest(link=target):
                self.assertTrue(
                    (ROOT / target).exists(),
                    f"CONTEXT.md link does not resolve: {target}",
                )


if __name__ == "__main__":
    unittest.main()
