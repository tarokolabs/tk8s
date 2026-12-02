"""Both READMEs (English, the default, and the Traditional Chinese README.zh-TW.md) carry the
same command table and phase tree: the command table is tkctl --help, the phase tree is
--list-phases, and each links the other and every doc."""

import re
from pathlib import Path

import pytest

from tk8s.cli import USAGE
from tk8s.create import PHASES
from tk8s.phases import tree

ROOT = Path(__file__).resolve().parents[1]
READMES = {
    "README.md": "## Commands",
    "README.zh-TW.md": "## 指令",
}


def verbs_in(block: str) -> set[str]:
    out: set[str] = set()
    for line in block.splitlines():
        m = re.match(r"\s*tkctl (\S+) (\S+)", line)
        if m and not m.group(1).startswith("-") and not m.group(2).startswith("<"):
            out.add(f"{m.group(1)} {m.group(2)}")
    return out


def block_under(readme: str, heading: str) -> str:
    """The first fenced code block after a heading."""
    start = readme.index(heading)
    open_ = readme.index("```\n", start) + 4
    return readme[open_ : readme.index("```", open_)]


@pytest.mark.parametrize("name", READMES)
def test_readme_command_table_matches_help(name: str) -> None:
    readme = (ROOT / name).read_text()
    usage = USAGE.split("Usage:")[1].split("\n\n")[0]
    assert verbs_in(block_under(readme, READMES[name])) == verbs_in(usage)


@pytest.mark.parametrize("name", READMES)
def test_readme_phase_tree_is_list_phases(name: str) -> None:
    readme = (ROOT / name).read_text()
    marker = "$ tkctl create cluster --list-phases\n"
    start = readme.index(marker) + len(marker)
    block = readme[start : readme.index("```", start)]
    assert block.rstrip("\n") == "\n".join(tree(PHASES))


@pytest.mark.parametrize("name", READMES)
def test_readme_links_every_doc_and_the_docs_exist(name: str) -> None:
    readme = (ROOT / name).read_text()
    linked = set(re.findall(r"\]\((docs/[a-z-]+\.md)\)", readme))
    assert linked == {"docs/architecture.md", "docs/node-image.md", "docs/development.md"}
    for rel in linked:
        assert (ROOT / rel).is_file(), rel


def test_readmes_link_each_other() -> None:
    english = (ROOT / "README.md").read_text()
    chinese = (ROOT / "README.zh-TW.md").read_text()
    assert "(README.zh-TW.md)" in english.split("\n## ")[0]
    assert "(README.md)" in chinese.split("\n## ")[0]
