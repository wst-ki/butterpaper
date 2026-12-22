# Butterpaper Markdown 输入格式契约与固定出版流程

本文档定义 Butterpaper (`bp`) 唯一支持的**固定 Markdown 输入格式契约**、**默认格式模板皮肤 (`academic-zh`) 规范**、**端到端固定流程**及**跨机验收边界**。

---

## 一、固定 Markdown 输入格式契约

### 1. 文档元信息、YAML 驱动配置与标题层级

使用 YAML Front Matter 声明文档主副标题与可选 Butterpaper 构建配置（在 Obsidian 中会原生显示为文档属性，**扁平的 `bp_*` 键最适配 Obsidian Properties UI**，同时也支持嵌套 `butterpaper:` 块）：

```markdown
---
title: 论文主标题
subtitle: 可选副标题
bp_profile: academic-zh
bp_mode: live                    # plain | live | restore（默认 plain）
bp_zotero_style: butterpaper-gbt7714-numeric-superscript
bp_zotero_collection: 我的论文分类路径
bp_literature_matrix: 00-文献规划表.md
bp_bibliography: references.bib
bp_csl: builtin                    # 或指定外部 .csl（offline --plain 生效，--zotero-live 自动忽略）
bp_asset_dirs:                     # 可选附加图件目录（Obsidian 附件库回退查找）
  - assets
bp_figure_manifest: figures.json
bp_table_manifest: tables.json
bp_output: outputs/paper.docx
bp_force: true
---

# 1 一级标题
## 1.1 二级标题
### 1.1.1 三级标题
#### 四级标题
```

YAML 驱动规则：
- **一键构建**：配置好 `bp_*` 后，只需运行 `bp build paper.md`（或 `uv run bp build paper.md`；审校只需 `bp audit paper.md --citekeys --output audit.json`）。
- **路径解析**：`bp_bibliography`、`bp_csl`（支持 `builtin`）、`bp_asset_dirs`、`bp_figure_manifest`、`bp_table_manifest`、`bp_output`、`bp_reference_doc`、`bp_zotero_cache_csl`（支持填 `builtin` 指向内置样式）、`bp_zotero_cache_items` 的相对路径统一相对于**当前 `.md` 文件所在目录**解析。
- **双模式兼容**：在 `00-总控.md` 中配置的 `bp_bibliography` 与 `bp_csl` 会在 `--plain` 离线编译时自动生效（生成完整静态参考文献表）；切换到 `--zotero-live` 或 `--zotero-restore` 时会自动忽略这两项 YAML，不产生参数冲突。
- **优先级**：命令行显式参数 > YAML `bp_*` 配置 > 默认值。若 YAML 写了 `bp_mode: live`，不开 Zotero 想快速预览 Word 排版时直接加 `--plain` 即可临时切回离线模式。
- **注意**：不要把 `[@citekey]` 写在 YAML 的 `abstract:` 字段里；含引文的摘要请写在正文的 `# 摘要` 段落中。

默认 `academic-zh` 格式模板（[reference.docx](../butterpaper/profiles/academic-zh/reference.docx)）固化了清晰递减的字号与字体层级（A4、上下边距 25.4 mm / 左右边距 31.75 mm、版心宽 146.51 mm、西文 `Times New Roman` + 东亚 `宋体`）：

| 样式 ID | 字号 | 样式与缩进 | 说明 |
| --- | --- | --- | --- |
| `Title` | 18 pt | 加粗、黑色、居中、无缩进 | 主标题（严格大于 `Heading1`） |
| `Subtitle` | 14 pt | 常规、黑色、居中、无缩进 | 副标题 |
| `Heading1` | 16 pt | 加粗、黑色、左对齐、无缩进、`keepNext` | 一级标题 |
| `Heading2` | 14 pt | 加粗、黑色、左对齐、无缩进、`keepNext` | 二级标题 |
| `Heading3` | 13 pt | 加粗、黑色、左对齐、无缩进、`keepNext` | 三级标题（与 `Heading2` 拉开层级） |
| `Heading4` | 12 pt | 加粗、非斜体、黑色、左对齐、无缩进、`keepNext` | 四级标题（显式字号字体） |
| `BodyText` / `FirstParagraph` | 12 pt | 1.5 倍行距、两端对齐、首行缩进 2 字（480 twips） | 正文与标题后首段缩进一致 |
| `TableCaption` | 10.5 pt | 加粗、非斜体、居中、`keepNext` | 表题紧贴三线表上方 |
| `TableNote` | 9.5 pt | 常规、左对齐、无首行缩进 | 三线表下方紧邻的 `注：`/`Note:` 表注 |
| `ImageCaption` | 10 pt | 常规、左对齐、无缩进 | 图注位于图下方 |
| `Bibliography` | 10.5 pt | 1.25 倍行距、两端对齐、**悬挂缩进 420 twips** | Zotero 活动参考文献表 |

需要适配外部期刊 Word 模板（`.dotx` / `.docx`）时，可使用模板编译器自动生成独立的本地格式皮肤目录（包含转换清理后的 `reference.docx`、样式映射 `profile.json` 与写作骨架 `starter.md`）：

```bash
bp template inspect /path/to/journal.dotx
bp template adapt /path/to/journal.dotx --out ./templates/ijgis --name ijgis
bp build paper.md --profile ./templates/ijgis
```

也支持在 YAML Front Matter 中写 `bp_profile: ./templates/ijgis`（相对当前 `.md` 目录）或安装到用户全局 `~/.config/butterpaper/profiles/<name>` 后按名称引用；仅临时替换参考模板时仍可使用 `--reference-doc <path.docx>`。

### 2. 居中编号公式（`\tag{N}`）

独立行间公式使用 `$$ ... $$` 块，并在块内末尾添加 `\tag{N}`（显示为 `(N)`）或 `\tag*{A.1}`（按原样显示）：

```markdown
$$
S(t) = \alpha \cdot X(t) + \beta \cdot Z(t) + \varepsilon_t \tag{1}
$$
```

转换器会将带 `\tag` 的独立公式转换为等宽无框三列表格（公式严格居中保持原生可编辑 OMML、编号右对齐垂直居中），且不会与正文内容表格冲突：
- 纯整数标签 `\tag{N}` 默认在右列写入 `_BPEquation{N}` 书签与 `SEQ Equation \* ARABIC` 域；正文带显式前缀的引用（如 `式（1）`、`公式 (1)`、`Eq. (1)`、`Equation 1`）自动转为 `REF _BPEquation{N}` 域（保留前缀与括号，且不会误改普通的 `(1)` 列表编号）。
- 非纯整数或带星号标签（如 `\tag*{A.1}`）保持静态原文显示，不覆盖为连续 `SEQ`。

### 3. 图件与 `SEQ` / `REF` 交叉引用（Obsidian 正文直插优先，兼容 `--figure-manifest`）

#### 方式 A：Obsidian 正文直插（推荐，零 JSON，边看图边写）
在章节 `.md` 里直接贴图并紧跟中英图题，默认自动转为 Word `SEQ`/`REF` 域（可按 `--no-auto-refs` 或 YAML `bp_auto_refs: false` 关闭）：

```markdown
空间格局演化如图1所示（见 Fig. 1）。

![[fig1.png|120mm]]
图1：研究区空间演化格局
Fig. 1. Spatial evolution pattern of the study area
```

或使用标准 Markdown 图片语法：

```markdown
![图1 研究区空间演化格局](assets/fig1.png){width=120mm}
Fig. 1. Spatial evolution pattern of the study area
```

- `![[fig1.png]]` 会自动按同目录 → `assets/` → `figures/` → `images/` → 项目内唯一文件名解析；不带编号图注的 `![[sketch.png]]` 也会自动转为标准 Markdown 图片嵌入 Word。
- 图下方生成中文图注（书签 `_BPFigure{N}` + `SEQ Figure \* ARABIC`）及可选英文图注（`REF _BPFigure{N}`）；正文所有 `图1`/`Fig. 1`/`Figure 1` 保留前缀，仅将编号转为 `REF` 域。

#### 方式 B：独立 JSON 清单（`--figure-manifest`，严格校验模式）
正文段落直接自然书写 `图1`、`Fig. 1` 或 `Figure 1`。图件元数据通过独立 JSON 清单声明：

```json
{
  "figures": [
    {
      "number": 1,
      "image": "figures/fig1.png",
      "caption": "中文图题与说明文字",
      "title_en": "English figure caption (optional)",
      "width_mm": 130,
      "caption_label": "图",
      "english_caption_label": "Fig.",
      "reference_prefixes": ["图", "Fig.", "Figure"],
      "sequence": "Figure"
    }
  ]
}
```

确定性行为：
- 图像自动插在**正文首次提及该图号的段落之后**，原 Markdown 不被修改；`width_mm` 自动限制不超过当前模板版心宽度（纯标准库 XML 计算，无需 `python-docx`）。
- 图下方生成中文图注（书签 `_BPFigure{N}` + `SEQ Figure \* ARABIC`）及可选英文图注（`REF _BPFigure{N}`）。
- 正文中的所有 `图1` / `Fig. 1` / `Figure 1` 保留原有前缀和空格，仅将数字编号转为指向 `_BPFigure{N}` 的 Word `REF` 域，且跳过已有 Word 域（不会误改 Zotero 引文内部文本）。

### 4. 三线表与表格 `SEQ` / `REF` 交叉引用（Obsidian 正文直写优先，兼容 `--table-manifest`）

#### 方式 A：Obsidian 正文直写双语表题（推荐，零 JSON）
在标准 Pipe Table 正上方直接写编号表题（可选紧跟英文表题），渲染 Word 时自动套用 `TableCaption`（10.5 pt 加粗居中 `keepNext`）并生成 `_BPTable{N}`、`SEQ Table` 与正文 `REF` 域：

```markdown
核心指标汇总见表1（Table 1）。

表1 2000–2020年核心指标统计
Table 1. Summary of core indicators (2000–2020)

| 指标 | 数值 |
| --- | ---: |
| A | 1.0 |
```

#### 方式 B：独立 JSON 清单（`--table-manifest`，严格校验模式）
使用标准 Pandoc Pipe Table，默认自动套用三线表样式。配套 JSON 清单与图件完全对称：

```json
{
  "tables": [
    {
      "number": 1,
      "caption": "核心指标统计结果",
      "title_en": "Summary of core statistical indicators (optional)",
      "caption_label": "表",
      "english_caption_label": "Table",
      "reference_prefixes": ["表", "Table", "Tab."],
      "sequence": "Table"
    }
  ]
}
```

表格绑定支持两种确定性写法：
1. **显式锚点（推荐）**：在三线表上方空一行处写 `Table: [table:1]`（或 `: [table:1]`）：
   ```markdown
   Table: [table:1]

   | 指标 | 数值 |
   | --- | ---: |
   | A | 1.0 |
   ```
2. **顺序绑定**：若 Markdown 未写任何 `[table:N]` 锚点，且顶层内容表格数量与清单严格一致，则按 `1..N` 顺序自动在每张表上方插入表题（数量不一致时直接报错，不猜测）。

确定性行为：
- 表上方生成 `TableCaption` 样式（带 `keepNext`）的中文表题（书签 `_BPTable{N}` + `SEQ Table \* ARABIC`）及可选英文表题（`REF _BPTable{N}`）。
- 紧接三线表下方以 `注：`、`说明：`、`资料来源：`、`数据来源：`、`Note:`、`Source:` 开头的段落（每表最多连续 2 段）自动套用 `TableNote` 样式（9.5 pt、左对齐、无首行缩进）。
- 正文中的 `表1` / `Table 1` / `Tab. 1`（含中英混排括号如 `（Table 1）`）保留前缀与空格，仅将数字转为指向 `_BPTable{N}` 的 Word `REF` 域。
- 增删图表公式后，在 macOS Word 按 `Command+A` → `F9`（或 `Fn+F9`）即可刷新全部图/表/公式编号（与 `Zotero → Refresh` 独立）。

### 5. 引文语法（`[@citekey]` 与旧式数字引用迁移）

- **推荐日常写法（Markdown 原生）**：正文直接写 Pandoc 引文键，如 `[@smith2024]`、`[@key1; @key2]`、`[@smith2024, p. 12]`。可配合 Obsidian Git 直接审阅 AI 修改前后的 diff。
- **旧式手写数字引用迁移**：若底稿含 `[7,13–14]` 与文末 `# 参考文献`，先跑 `butterpaper audit`（匹配 Zotero 分类）再跑 `butterpaper prepare` 生成 `[@citekey]` 稿件与 `.csl.json`（代码、公式、链接中的 `[1]` 受保护不改写）。

### 6. 分章论文组织与文献规划表（`butterpaper init` / `butterpaper matrix check`）

一文一文件夹模式下，主控文件 `00-总控.md` 通过 `bp_chapters` 声明章节顺序与 `bp_literature_matrix` 声明规划表路径：

```yaml
---
title: 论文主标题
bp_profile: academic-zh
bp_mode: plain
bp_literature_matrix: 00-文献规划表.md
bp_chapters:
  - 01-引言.md
  - 02-数据与方法.md
  - 03-结果与分析.md
bp_output: outputs/manuscript.docx
bp_force: true
---
```

- 每个章节 `.md` 可保留自己的轻量 YAML 方便单章预览（`butterpaper build 01-引言.md`）；从 `00-总控.md` 编译整篇时自动剥离各章 YAML 并重写子目录相对图片路径。
- `00-文献规划表.md` 使用标准 Markdown 表格（仅强制包含 `citekey` 列），配合确定性书目文件 `references.bib`，运行 `bp matrix check 00-总控.md [--zotero] [--strict]`（或 `uv run bp matrix check ...`）即可一键完成规划表、`references.bib`、各章正文 `[@citekey]` 与可选 Zotero 文库的四方一致性核对（若存在 `bib/manifest.json`，还会附带 `bib_manifest` 链接核验摘要）。
- **统一项目书目与元数据存储约定**：
  ```text
  <manuscript>/
  ├── references.bib               # 由 `bp bib sync` 从 Zotero 自动去重构建的干净标准 BibTeX
  └── bib/
      ├── zotero-items.csl.json    # 规范化 CSL-JSON（含 id=citekey、custom.zotero_uri、custom.zotero_key）
      ├── manifest.json            # 可移植溯源锁文件（schema="butterpaper-bib/v1"，仅存相对路径）
      └── overrides.json           # 可选人工覆盖（protect_terms / citekey_aliases / field_overrides，sync 不覆盖）
  ```
- **统一命令流**：
  - 导入 Zotero 前防重过滤：`bp bib dedup incoming.bib --out-new new_only.bib --out-review review.bib --report dedup.json`（离线可加 `--against existing.bib` 或 `--no-zotero`）；存量库只读查重：`bp bib duplicates`。
  - 查询或幂等创建 Zotero 条目组：`bp bib collection list [--filter <text>]` / `bp bib collection create "Parent/Child" [--parents] [--dry-run]`（仅限 `127.0.0.1`/`localhost`，首次写入走官方 `/api/local/authorize` 弹窗授权；令牌以 `0600` 存于 `~/.config/butterpaper/zotero-local-auth.json`，可用 `bp bib auth status|forget` 管理）。
  - 从 Zotero 同步构建项目 `.bib` 与元数据：`bp bib sync 00-总控.md [--collection <path> --recursive | --all-library | --offline] [--cited-only]`。
  - 投稿纯净子集提取：`bp bib subset 00-总控.md -o outputs/submitted.bib [--csl-out ...]`。
  - 安全重映射草稿引用键：`bp bib rewrite 00-总控.md --map dedup.json [--apply]`（跳过代码块与公式）。
  - 基于 `bib/zotero-items.csl.json` 生成原生 Zotero Word 活动引文域：`bp build 00-总控.md --zotero-live`（`auto` 模式下检测到 `bib/zotero-items.csl.json` 自动走 `manifest` 后端；也可显式传 `--zotero-live-backend bbt` 使用 SHA256 校验的 `zotero.lua`）。

---

## 二、端到端固定出版流程

```text
MD 源稿（含 [@citekey] / \tag{N} / 三线表）
  │
  ├─(可选，Mac 在线)─▶ butterpaper audit --citekeys   # Zotero Local API 只读核验 citekey 与 URI，导出 .csl.json
  │                    (或 numbered audit + prepare)
  │
  ├─(固定模板编译)───▶ butterpaper build               # --profile academic-zh + --figure-manifest + --table-manifest
  │                    ├─ 普通/静态模式：--bibliography / --csl（Linux / macOS 离线通用）
  │                    ├─ 活动域模式：--zotero-live（默认优先使用 bib/zotero-items.csl.json 原生构建活动域；无 manifest 时回退 SHA256 校验 zotero.lua + 补 ZOTERO_BIBL & ZOTERO_PREF_* + 可选 citeproc.js 可见缓存）
  │                    └─ 活动域离线还原：--zotero-restore（由 butterpaper archive 导出的自包含 MD 离线还原）
  │
  ├─(自动结构校验)───▶ butterpaper inspect             # 校验 Zotero 引文域、文献表域、ZOTERO_PREF_*、图/表 SEQ/REF、公式表
  │
  └─(Mac Word 验收)──▶ 打开 DOCX → Zotero → Refresh（校验引文与文献表刷新、Add/Edit Citation）；Cmd+A → F9 校验图表域
```

---

## 三、`zotero.lua` 第三方过滤器纳管规则

- 第三方脚本 `zotero.lua` **不直接入 Git**，由 [butterpaper/filters/filter-origin.json](../butterpaper/filters/filter-origin.json) 锁定上游 URL、修订号（`5904ae6`）与 `SHA256`。
- 固定获取与校验命令：
  ```bash
  bp filter fetch                 # 从锁定 URL 下载并校验到 ~/.local/share/butterpaper/filters/zotero.lua
  bp filter fetch --from-file ... # 从本机既有文件校验导入
  bp filter verify                # 随时复核 SHA256
  ```
- 运行 `butterpaper build --zotero-live` 时，解析顺序为：`--zotero-filter` → `BUTTERPAPER_ZOTERO_FILTER` → `~/.local/share/butterpaper/filters/zotero.lua` → `.local/filters/zotero.lua`，默认强制通过 `SHA256` 校验（除非显式传 `--allow-unverified-filter`）。

---

## 四、跨平台支持与真机验收边界

| 能力 | Linux / 无头环境 | macOS（本地桌面） |
| --- | --- | --- |
| 单元测试（纯标准库 XML / 规则 / 校验） | ✅ 原生支持 | ✅ 原生支持（Python 3.9+，零第三方依赖） |
| 基础 MD → DOCX（格式模板、公式、三线表、图/表 `SEQ`/`REF`、`--zotero-restore`） | 需装 `pandoc` 即可离线无头运行 | ✅ 已实测（Pandoc 3.7 + 系统 Python 3.9.6） |
| Zotero Local API 审校、`--zotero-live` 生成、`omni.ja` `citeproc.js` 可见缓存 | ❌ 不依赖 Zotero 客户端 | ✅ 在 Mac 运行（需打开 Zotero + BBT） |
| 最终交付验收（`Zotero → Refresh`、`Add/Edit Citation`、样式切换） | ❌ | ✅ **必须以 Mac Word 实测为准** |

> 换机使用默认自定义样式 [gbt7714-numeric-superscript.csl](../butterpaper/styles/gbt7714-numeric-superscript.csl) 时，需先将其安装到目标 Mac 的 Zotero（样式 ID：`butterpaper-gbt7714-numeric-superscript`），或将 `--zotero-style` 设为目标机已安装的样式 ID。
