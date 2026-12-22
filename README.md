# Butterpaper

Butterpaper (`bp`) 是面向学术写作的**确定性 `Markdown → DOCX` 出版管线**：固定流程 + 固定格式模板皮肤（非内容模板）+ 固定 Zotero 活动引文域。

> **Early Preview (`v0.7.1`)**：本项目由真实中文/双语及英文期刊论文工作流驱动；核心格式契约、通用 `.dotx`/`.docx` 模板编译器（`bp template`）、统一书目与元数据存储（`bp bib`）、原生 Zotero 活动引文域（`--zotero-live-backend manifest`）、公式/图表 `SEQ`/`REF` 域及离线管线均已覆盖单元测试，活动引文域（`--zotero-live` 与 `Zotero → Refresh`）与原生修订对比（`bp compare`）当前主要在 **macOS Word + Zotero** 环境下实测验证（Linux 支持无头离线排版与结构自检）。

- **统一由 `uv` 管理，零第三方 Python 依赖**：本项目统一使用 **`uv`** 运行（`uv run bp ...` / `uv run butterpaper ...`，或通过 `uv tool install --editable .` 全局安装后在任意目录直接执行 `bp ...`），无需裸调 `python3`。仅需 `uv` + `pandoc` 即可离线完成基础学术排版。
- **Obsidian 分章论文工作台**：支持 `bp init` 生成分章文件夹、`bp_chapters` 自动合并多章、Obsidian 正文直插图（`![[fig1.png]]`）/三线表（含表下 `注：/Note:` 表注）与整数 `\tag{N}` 公式自动转为 Word `SEQ`/`REF` 交叉引用、以及 `bp matrix check` 四方核验（`00-文献规划表.md ↔ references.bib ↔ 正文 [@citekey] ↔ 可选 Zotero`）。
- **统一书目与元数据存储（Zotero → `.bib` → Word 活动域闭环）**：项目内统一沉淀 `references.bib` + `bib/`（`zotero-items.csl.json`、`manifest.json`、可选 `overrides.json`）。支持 `bp bib sync` 从 Zotero Local API 自动去重并构建干净 `.bib` 与元数据索引，`bp build --zotero-live` 可直接基于 `bib/zotero-items.csl.json` 生成原生 Zotero Word 活动引文域（无需构建时调用 `zotero.lua`；同时完整兼容旧的 `--zotero-live-backend bbt` / `zotero.lua` 路径）。
- **真 Zotero 活动引文域**：支持 Markdown `[@citekey]` 审核、数字引用迁移、`--zotero-live`（内置 manifest 后端或 SHA256 校验的 Better BibTeX `zotero.lua` + 可选 `citeproc.js` 可见缓存）、以及 `--zotero-restore` 离线活动域还原。生成的 DOCX 可在 Mac Word 中直接由 Zotero 官方插件编辑（`Add/Edit Citation`）和刷新（`Refresh`）。

## 安装与运行（统一使用 `uv`）

```bash
# 方式 1：直接从 GitHub 一行全局安装（无需手动 clone）
uv tool install git+https://github.com/wst-ki/butterpaper.git

# 方式 2（本地开发）：clone 后可编辑安装，之后在任意 Obsidian 论文目录可直接敲 `bp` / `butterpaper`
uv tool install --editable .

# 方式 3：在仓库目录内通过 uv run 直接执行（自动使用 .venv 与 uv.lock）
uv sync
uv run bp --version
```

## 10 秒试跑内置示例

仓库内置了一个多章离线可运行最小示例 [examples/minimal-paper/00-总控.md](examples/minimal-paper/00-总控.md)：

```bash
uv run bp matrix check examples/minimal-paper/00-总控.md
uv run bp build examples/minimal-paper/00-总控.md
uv run bp inspect examples/minimal-paper/outputs/demo.docx
```

## 快速开始

```bash
# 0. 一键初始化 Obsidian 分章论文文件夹（00-总控 / 00-框架 / 00-文献规划表 / 分章 .md）
bp init /path/to/my-paper --title "我的论文标题"

# 1. 在 Obsidian 里分章写作（正文直接插 ![[fig1.png]] + 图1/表1双语题注与 [@citekey]）后，一键零参数合并渲染 Word
bp build /path/to/my-paper/00-总控.md
# 单章快速预览，或 YAML 设了 bp_mode: live 但没开 Zotero 时加 --plain：
bp build /path/to/my-paper/01-引言.md --plain

# 2. 文献规划表三方联动核验（00-文献规划表.md ↔ 各章正文 [@citekey] ↔ 可选 --zotero）
bp matrix check /path/to/my-paper/00-总控.md
# 开启 Zotero 时追加 --zotero（并可同步导出 .csl.json 缓存）：
# bp matrix check /path/to/my-paper/00-总控.md --zotero --csl-output runs/items.csl.json

# 3. 校验或获取 SHA256 锁定的 Better BibTeX zotero.lua
bp filter info
bp filter fetch          # 下载并校验到 ~/.local/share/butterpaper/filters/zotero.lua
# 或导入本机既有文件：
# bp filter fetch --from-file /path/to/zotero.lua

# 4. Zotero Local API 只读审校（支持 [@citekey] 稿件与旧式数字编号稿件）
bp audit /path/to/my-paper/00-总控.md \
  --citekeys \
  --output runs/audit.json \
  --csl-output runs/items.csl.json

# 5. 生成带真实 Zotero 活动域的 DOCX（需在 Mac 开启 Zotero + Better BibTeX）
bp build /path/to/my-paper/00-总控.md \
  --zotero-live \
  --zotero-style butterpaper-gbt7714-numeric-superscript \
  --zotero-cache-csl butterpaper/styles/gbt7714-numeric-superscript.csl \
  --zotero-cache-items runs/items.csl.json

# 6. 结构自检（Zotero 引文域、文献表域、文档偏好、图/表 SEQ/REF 域、公式表）
bp inspect /path/to/my-paper/outputs/manuscript.docx

# 7. 活动域归档与离线还原
bp archive runs/manuscript-live.docx --output runs/manuscript.archived.md
bp build runs/manuscript.archived.md --zotero-restore --output runs/manuscript-restored.docx

# 8. 导入任意期刊 Word 模板（.dotx / .docx）并编译为 Butterpaper 格式皮肤
bp template inspect /path/to/journal-template.dotx
bp template adapt /path/to/journal-template.dotx --out /path/to/my-paper/templates/ijgis --name ijgis
bp build /path/to/my-paper/00-总控.md --profile /path/to/my-paper/templates/ijgis

# 9. Word 原生修订对比（v1 → v2，macOS Microsoft Word）
bp compare /path/to/paper_v1.docx /path/to/paper_v2.docx -o /path/to/paper_v1_to_v2_tracked.docx --force
# 批量对比两个文件夹内同名 .docx：
bp compare /path/to/v1_dir /path/to/v2_dir -o /path/to/tracked_dir --force
# 一步完成重渲染与原生修订对比：
bp build /path/to/my-paper/00-总控.md --compare-with /path/to/paper_v1.docx --force

# 10. 统一书目构建与元数据存储（Zotero → references.bib + bib/ → Word 活动域）
# 从 Zotero 专题集合只读构建去重后的 references.bib + bib/zotero-items.csl.json + bib/manifest.json：
bp bib sync /path/to/my-paper/00-总控.md --collection "MyPaper" --recursive
# 离线根据 bib/overrides.json 或 --cited-only 重建 references.bib（不连 Zotero）：
bp bib sync /path/to/my-paper/00-总控.md --offline
# 直接基于 bib/zotero-items.csl.json 生成原生 Zotero Word 活动引文域（无需 zotero.lua）：
bp build /path/to/my-paper/00-总控.md --zotero-live --zotero-live-backend manifest
# 导出投稿纯净子集 .bib（与正文 [@citekey] 严格双射）：
bp bib subset /path/to/my-paper/00-总控.md -o outputs/submitted.bib --csl-out outputs/submitted.csl.json
# 按 dedup 报告或别名表批量改写草稿与文献规划表里的 [@oldKey] -> [@newKey]（默认 dry-run）：
bp bib rewrite /path/to/my-paper/00-总控.md --map dedup.json --apply

# 11. .bib 导入 Zotero 前防重过滤 & Zotero 只读查重体检（零写入）
bp bib dedup incoming.bib --out-new new_only.bib --out-review review.bib --report dedup.json
# 离线对比既有 .bib（或仅做批内去重加 --no-zotero）：
bp bib dedup incoming.bib --against existing.bib --out-new new_only.bib
# 只读扫描 Zotero 重复条目并给出 recommended_master（优先保留带 citekey / DOI / 字段更全 / 更早入库条目）：
bp bib duplicates --limit 50 --report dups.json
# 查看或幂等创建 Zotero 条目组（基于官方 Local Write API v3，首次写入弹出 Zotero 桌面授权框）：
bp bib collection list --filter project
bp bib collection create "Parent/Child" [--parents] [--dry-run]
bp bib auth status   # 查看本地授权状态（bp bib auth forget 可清除缓存令牌）
```

*(如未全局安装，将以上命令中的 `bp` 替换为 `uv run bp` 或 `uv run --project /path/to/butterpaper bp` 即可。)*

## 文档、测试与隐私护栏

- 固定输入格式契约、端到端工作流与跨平台验收边界：见 [docs/markdown-contract.md](docs/markdown-contract.md)
- 版本变更记录：见 [CHANGELOG.md](CHANGELOG.md)
- 运行单元测试与公开仓库卫生检查（统一用 `uv`）：

```bash
uv run python -m unittest discover -s tests -v
uv run python scripts/check_public_hygiene.py
```

*(本地私有笔记与自定义黑名单可放在已被 `.gitignore` 忽略的 `private/`、`plan/`、`docs/讨论/` 目录中；建议配合本地 Git `pre-commit` / `pre-push` 钩子自动拦截误提交。)*

## 开源协议

- 本仓库的 Python 代码、脚本与默认 `academic-zh` 格式模板基于 **MIT License** 开源（见 [LICENSE](LICENSE)）。
- 内置 CSL 样式 [butterpaper/styles/gbt7714-numeric-superscript.csl](butterpaper/styles/gbt7714-numeric-superscript.csl) 派生自上游 `china-national-standard-gb-t-7714-2015-numeric`，沿用原样式 `<rights>` 声明的 **CC BY-SA 3.0** 协议。
- 上游 Better BibTeX `zotero.lua` 过滤器未在本仓库直接分发；[butterpaper/filters/filter-origin.json](butterpaper/filters/filter-origin.json) 仅锁定上游 URL 与 SHA-256 校验值，供用户通过 `bp filter fetch` 按需下载并校验。
