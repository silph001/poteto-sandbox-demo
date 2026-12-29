#!/usr/bin/env python3
"""Merge progress.d/*.md fragments into PROGRESS.md."""
from __future__ import annotations

import re
from pathlib import Path

ANCHORS = (
    "<!-- PROGRESS_FRAGMENTS_ANCHOR -->",
    "## 三、 近期里程碑记录",
    "## Recent Milestones",
)


def _fragment_sort_key(path: Path) -> tuple[int, str]:
    match = re.search(r"(\d+)", path.stem)
    return (int(match.group(1)) if match else -1, path.name)


def merge_fragments(root: Path) -> int:
    frag_dir = root / "progress.d"
    progress_file = root / "PROGRESS.md"
    if not frag_dir.is_dir():
        return 0
    fragments = sorted(
        (p for p in frag_dir.glob("*.md") if p.name.lower() != "readme.md"),
        key=_fragment_sort_key,
        reverse=True,
    )
    if not fragments:
        return 0

    blocks: list[str] = []
    for path in fragments:
        body = path.read_text(encoding="utf-8").strip()
        if body:
            blocks.append(body)
    if not blocks:
        return 0

    merged_chunk = "\n".join(blocks) + "\n"
    if progress_file.is_file():
        content = progress_file.read_text(encoding="utf-8")
    else:
        content = "# PROGRESS\n\n## Recent Milestones\n\n"

    inserted = False
    for anchor in ANCHORS:
        idx = content.find(anchor)
        if idx != -1:
            line_end = content.find("\n", idx)
            pos = len(content) if line_end == -1 else line_end + 1
            while pos < len(content) and content[pos : pos + 1] == "\n":
                pos += 1
            content = content[:pos] + merged_chunk + content[pos:]
            inserted = True
            break
    if not inserted:
        content = merged_chunk + "\n" + content

    progress_file.write_text(content, encoding="utf-8")
    for path in fragments:
        path.unlink()
    return len(fragments)


def main() -> int:
    count = merge_fragments(Path.cwd())
    print(f"merged_fragments={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
