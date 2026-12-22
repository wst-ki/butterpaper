"""Scaffold an Obsidian-friendly multi-chapter academic manuscript folder."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from butterpaper.profiles import DEFAULT_PROFILE

DEFAULT_CHAPTERS = [
    ("01-引言.md", "1 引言"),
    ("02-数据与方法.md", "2 数据与方法"),
    ("03-结果与分析.md", "3 结果与分析"),
    ("04-讨论.md", "4 讨论"),
    ("05-结论.md", "5 结论"),
]


def init_manuscript_folder(
    target_dir: Path,
    *,
    title: str = "论文主标题",
    subtitle: str = "",
    profile: str = DEFAULT_PROFILE,
    zotero_style: str = "butterpaper-gbt7714-numeric-superscript",
    collection: str = "",
    chapters: list[str] | None = None,
    force: bool = False,
) -> dict[str, object]:
    """Create a multi-chapter Obsidian paper folder ready for Butterpaper builds."""
    root = target_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / "assets").mkdir(exist_ok=True)
    (root / "outputs").mkdir(exist_ok=True)

    chapter_specs: list[tuple[str, str]]
    if chapters:
        chapter_specs = []
        for idx, raw_name in enumerate(chapters, 1):
            name = raw_name.strip()
            if not name.endswith(".md"):
                name += ".md"
            stem = Path(name).stem
            heading = re.sub(r"^\d+[-_.\s]+", "", stem) or stem
            chapter_specs.append((name, f"{idx} {heading}"))
    else:
        chapter_specs = list(DEFAULT_CHAPTERS)

    chapter_yaml = "\n".join(f"  - {name}" for name, _ in chapter_specs)
    subtitle_line = f"subtitle: {subtitle}\n" if subtitle else ""
    collection_line = (
        f"bp_zotero_collection: {collection}\n"
        if collection
        else "# bp_zotero_collection: 我的Zotero分类路径\n"
    )

    master_content = (
        "---\n"
        f"title: {title}\n"
        f"{subtitle_line}"
        f"bp_profile: {profile}\n"
        "bp_mode: plain\n"
        f"bp_zotero_style: {zotero_style}\n"
        f"{collection_line}"
        "bp_bibliography: references.bib\n"
        "bp_bib_dir: bib\n"
        "bp_literature_matrix: 00-文献规划表.md\n"
        "bp_chapters:\n"
        f"{chapter_yaml}\n"
        "bp_output: outputs/manuscript.docx\n"
        "bp_force: true\n"
        "---\n"
    )

    outline_content = (
        "# 论文三层框架（手写主线 → 细化标题 → 每段 1–2 句口语思路）\n\n"
        "## 1. 总体框架（作者手写）\n\n"
        "- 核心科学问题：\n"
        "- 核心方法与数据：\n"
        "- 主要发现与预期贡献：\n\n"
        "## 2. 章节标题与段落锚点（与 AI 讨论收敛后下沉到各章 .md）\n\n"
        + "\n".join(
            f"### {heading}（对应 `{name}`）\n\n"
            "- P1（口语思路）：写清楚这一段要讲什么，计划用哪篇文献支撑。\n"
            for name, heading in chapter_specs
        )
    )

    matrix_content = (
        "# 文献规划表\n\n"
        "> 双向维护：边读文献边入表，定框架后锚定到「章-节-段」。AI 补全证据并标明核验深度（`[全文]` 或 `[摘要]`），由作者拍板落位。\n"
        "> 运行 `bp matrix check 00-总控.md`（或 `uv run bp matrix check 00-总控.md`）即可核对规划表、各章正文 `[@citekey]` 与 Zotero 文库三方一致性。\n\n"
        "| citekey | 题名与年份 | 核心证据（全文/摘要） | 拟落位（章-节-段） | 引用角色 | Zotero状态 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| `@待填示例2024` | 示例文献 (2024) | [摘要] 在此处记录关键结论或数据 | 01-引言 / P1 | 背景佐证 | pending |\n"
    )

    bib_stub = (
        "% Managed by Butterpaper (`bp bib sync 00-总控.md`) from Zotero Local API\n"
        "% Run `bp bib dedup <incoming.bib>` before importing new items into Zotero to avoid duplicates.\n"
    )

    files_to_write: list[tuple[Path, str]] = [
        (root / "00-总控.md", master_content),
        (root / "00-框架.md", outline_content),
        (root / "00-文献规划表.md", matrix_content),
        (root / "references.bib", bib_stub),
        (root / "bib" / ".gitkeep", ""),
        (root / "assets" / ".gitkeep", ""),
        (root / "outputs" / ".gitkeep", ""),
    ]

    for name, heading in chapter_specs:
        chapter_path = root / name
        chapter_text = (
            "---\n"
            f"title: {heading}\n"
            f"bp_profile: {profile}\n"
            "bp_mode: plain\n"
            f"bp_output: outputs/{Path(name).stem}.docx\n"
            "bp_force: true\n"
            "---\n\n"
            f"# {heading}\n\n"
            "<!-- P1 口语思路：先写 1–2 句你想表达的核心意思，再与 AI 逐段打磨成文。 -->\n"
        )
        files_to_write.append((chapter_path, chapter_text))

    created: list[str] = []
    skipped: list[str] = []
    for path, content in files_to_write:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not force:
            skipped.append(path.relative_to(root).as_posix())
            continue
        path.write_text(content, encoding="utf-8")
        created.append(path.relative_to(root).as_posix())

    return {
        "root": str(root),
        "master": str(root / "00-总控.md"),
        "created": created,
        "skipped": skipped,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="butterpaper init",
        description="Initialize an Obsidian multi-chapter paper folder for Butterpaper.",
    )
    parser.add_argument("directory", type=Path, help="Target manuscript folder to initialize")
    parser.add_argument("--title", default="论文主标题", help="Manuscript title")
    parser.add_argument("--subtitle", default="", help="Optional manuscript subtitle")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help=f"Format profile (default: {DEFAULT_PROFILE})")
    parser.add_argument(
        "--zotero-style",
        default="butterpaper-gbt7714-numeric-superscript",
        help="Default Zotero CSL style ID in 00-总控.md",
    )
    parser.add_argument("--collection", default="", help="Default Zotero collection path in 00-总控.md")
    parser.add_argument(
        "--chapters",
        help="Comma-separated chapter filenames (default: 01-引言.md..05-结论.md)",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite existing scaffold files")
    args = parser.parse_args(argv)
    try:
        chapters = [c.strip() for c in args.chapters.split(",") if c.strip()] if args.chapters else None
        report = init_manuscript_folder(
            args.directory,
            title=args.title,
            subtitle=args.subtitle,
            profile=args.profile,
            zotero_style=args.zotero_style,
            collection=args.collection,
            chapters=chapters,
            force=args.force,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as error:
        print(f"Init failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
