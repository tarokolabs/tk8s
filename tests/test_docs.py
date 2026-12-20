"""The documentation: English pages with a Traditional Chinese translation next to each
(<page>.zh-TW.md) and the same structure, links that resolve, a command table that is
tkctl --help and a phase tree that is --list-phases."""

import re
from pathlib import Path

import pytest

from tk8s import model
from tk8s.cli import USAGE
from tk8s.create import PHASES
from tk8s.phases import tree

ROOT = Path(__file__).resolve().parents[1]
ZH = ".zh-TW.md"
PAGES = [ROOT / "README.md", ROOT / "README.zh-TW.md", *sorted((ROOT / "docs").rglob("*.md"))]
ENGLISH = [p for p in PAGES if not p.name.endswith(ZH)]
FENCE = re.compile(r"^```.*?^```$", re.MULTILINE | re.DOTALL)


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT))


def translation(p: Path) -> Path:
    return p.with_name(p.name.removesuffix(".md") + ZH)


def links(p: Path) -> list[tuple[str, str]]:
    """(path, anchor) of every link to a file of the repo; the path is empty within the page."""
    prose = FENCE.sub("", p.read_text())
    found = re.findall(r"\]\(([^)\s]+)\)", prose)
    return [
        (path, anchor)
        for path, _, anchor in (x.partition("#") for x in found if not x.startswith("http"))
    ]


def target(p: Path, path: str) -> Path:
    return (p.parent / path).resolve() if path else p


def headings(p: Path) -> list[tuple[int, str]]:
    prose = FENCE.sub("", p.read_text())
    return [(len(m[0]), m[1]) for m in re.findall(r"^(#+) (.+)$", prose, re.MULTILINE)]


def slug(heading: str) -> str:
    """The anchor GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def verbs_in(block: str) -> set[str]:
    out: set[str] = set()
    for line in block.splitlines():
        m = re.match(r"\s*tkctl (\S+) (\S+)", line)
        if m and not m.group(1).startswith("-") and not m.group(2).startswith("<"):
            out.add(f"{m.group(1)} {m.group(2)}")
    return out


def test_every_page_has_its_translation() -> None:
    chinese = {p for p in PAGES if p.name.endswith(ZH)}
    assert {translation(p) for p in ENGLISH} == chinese


@pytest.mark.parametrize("page", ENGLISH, ids=rel)
def test_a_page_and_its_translation_match(page: Path) -> None:
    other = translation(page)
    assert f"({other.name})" in page.read_text().split("\n## ")[0]
    assert f"({page.name})" in other.read_text().split("\n## ")[0]
    assert [n for n, _ in headings(page)] == [n for n, _ in headings(other)]
    assert len(FENCE.findall(page.read_text())) == len(FENCE.findall(other.read_text()))


@pytest.mark.parametrize("page", PAGES, ids=rel)
def test_links_resolve(page: Path) -> None:
    for path, anchor in links(page):
        to = target(page, path)
        assert to.exists(), path
        if anchor:
            assert anchor in {slug(h) for _, h in headings(to)}, f"{path}#{anchor}"


@pytest.mark.parametrize("page", [p for p in PAGES if p.name.endswith(ZH)], ids=rel)
def test_a_translation_links_to_translations(page: Path) -> None:
    own = page.name.removesuffix(ZH) + ".md"
    english = [x for x, _ in links(page) if x.endswith(".md") and not x.endswith(ZH) and x != own]
    assert english == []


@pytest.mark.parametrize("name", ["README.md", "README.zh-TW.md"])
def test_readme_lists_every_page(name: str) -> None:
    readme = ROOT / name
    listed = {target(readme, x) for x, _ in links(readme) if x.startswith("docs/")}
    chinese = name.endswith(ZH)
    assert listed == {
        p for p in PAGES if p.is_relative_to(ROOT / "docs") and p.name.endswith(ZH) == chinese
    }


@pytest.mark.parametrize("name", ["cli.md", "cli.zh-TW.md"])
def test_command_table_matches_help(name: str) -> None:
    table = FENCE.findall((ROOT / "docs/reference" / name).read_text())[0]
    usage = USAGE.split("Usage:")[1].split("\n\n")[0]
    assert verbs_in(table) == verbs_in(usage)


@pytest.mark.parametrize("name", ["cli.md", "cli.zh-TW.md"])
def test_command_reference_has_every_create_flag_and_variable(name: str) -> None:
    page = (ROOT / "docs/reference" / name).read_text()
    create = USAGE.split("Usage:")[1].split("\n\n", 1)[1]
    flags = set(re.findall(r"^  (-{1,2}[a-z][a-z0-9-]*)", create, re.MULTILINE))
    variables = set(re.findall(r"^  (TK_[A-Z_]+)", create, re.MULTILINE))
    assert flags and variables
    assert {x for x in flags | variables if x not in page} == set()


@pytest.mark.parametrize("name", ["cluster-file.md", "cluster-file.zh-TW.md"])
def test_every_field_of_the_definition_file_is_documented(name: str) -> None:
    page = (ROOT / "docs/reference" / name).read_text()
    sections: dict[str, type[model.Strict]] = {
        "spec": model.UserSpec,
        "spec.nodes[]": model.NodeGroup,
        "spec.network": model.UserNetwork,
        "spec.hosts[]": model.UserHost,
    }
    for heading, cls in sections.items():
        table = page.split(f"### `{heading}`\n")[1].split("\n#")[0]
        assert set(re.findall(r"^\| `(\w+)`", table, re.MULTILINE)) == set(cls.model_fields), cls


@pytest.mark.parametrize("name", ["create-cluster.md", "create-cluster.zh-TW.md"])
def test_phase_tree_is_list_phases(name: str) -> None:
    page = (ROOT / "docs/guides" / name).read_text()
    marker = "$ tkctl create cluster --list-phases\n"
    start = page.index(marker) + len(marker)
    block = page[start : page.index("```", start)]
    assert block.rstrip("\n") == "\n".join(tree(PHASES))
