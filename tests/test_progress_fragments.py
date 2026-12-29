from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "progress_fragments.py"
SPEC = importlib.util.spec_from_file_location("progress_fragments", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def test_merge_fragments_inserts_under_anchor_and_deletes_sources(tmp_path: Path) -> None:
    progress = tmp_path / "PROGRESS.md"
    progress.write_text(
        "# 项目进度\n\n## 三、 近期里程碑记录\n\n- 旧记录 #100\n",
        encoding="utf-8",
    )
    frag_dir = tmp_path / "progress.d"
    frag_dir.mkdir()
    (frag_dir / "README.md").write_text("说明文件\n", encoding="utf-8")
    (frag_dir / "issue-112.md").write_text("- 里程碑 #112\n", encoding="utf-8")
    (frag_dir / "issue-115.md").write_text("- 里程碑 #115\n", encoding="utf-8")

    merged = MOD.merge_fragments(tmp_path)

    assert merged == 2
    assert (frag_dir / "README.md").exists()
    assert not (frag_dir / "issue-112.md").exists()
    assert not (frag_dir / "issue-115.md").exists()
    text = progress.read_text(encoding="utf-8")
    assert text.index("- 里程碑 #115") < text.index("- 里程碑 #112") < text.index("- 旧记录 #100")


def test_merge_fragments_creates_progress_when_missing(tmp_path: Path) -> None:
    frag_dir = tmp_path / "progress.d"
    frag_dir.mkdir()
    (frag_dir / "issue-201.md").write_text("- 首个里程碑 #201\n", encoding="utf-8")

    merged = MOD.merge_fragments(tmp_path)

    assert merged == 1
    assert not (frag_dir / "issue-201.md").exists()
    content = (tmp_path / "PROGRESS.md").read_text(encoding="utf-8")
    assert "## Recent Milestones" in content
    assert "- 首个里程碑 #201" in content


def test_merge_fragments_noop_when_empty(tmp_path: Path) -> None:
    assert MOD.merge_fragments(tmp_path) == 0
    frag_dir = tmp_path / "progress.d"
    frag_dir.mkdir()
    (frag_dir / "README.md").write_text("说明\n", encoding="utf-8")
    assert MOD.merge_fragments(tmp_path) == 0
