# EPUB Magician

把 [PaddleOCR-VL](https://github.com/PaddlePaddle/PaddleOCR) 的逐页版面 JSON 编译成结构完整、可校对、可引用的 EPUB 3。

**English:** EPUB Magician turns per-page PaddleOCR-VL JSON into a clean EPUB 3: one XHTML per chapter, chapter-end notes, native MathML, page-list anchors, and an override-based proofreading loop.

- 示例工程：[`examples/political-economy`](examples/political-economy)（《政治经济学概论》，271 页，全书）
- 示例成品：[`政治经济学概论_OCR版.epub`](examples/political-economy/dist/政治经济学概论_OCR版.epub)
- 示例数据：1735 个 IR block、314 条注释、264 个页码锚点、15 张表、39 个公式块，epubcheck 5.4.0 **0 errors / 0 warnings**

## 为什么需要它

扫描书跑完 OCR 只得到一堆按页切碎的 JSON：段落被页边界截断，脚注按页重新编号，公式是 LaTeX 片段，标题层级靠版面标签猜。直接把这些 JSON 拼成 HTML，会得到一本能读但没法引用的书。

EPUB Magician 在 OCR 和 EPUB 之间加了一层 **Book IR**：先把整本书编译成章节、段落、注释、公式、表格、页码锚点都有稳定 ID 的中间表示，再从 IR 渲染 XHTML。文字校对不直接改 IR，而是写进 `overrides.json`，因此可以随时重生成、逐条审计。

## 特性

- **一章一个 XHTML**，章末注释区，注释按章重新编号，保留原书标记（`①`、`②③` 合并注）。
- **原生 MathML**：LaTeX 转 MathML，多行公式用 `<mtable>`；不生成公式截图。
- **表格与示意图**：OCR 表格清洗为原生 `<table>`；工作日图、循环括号图、两大部类交换图式用 HTML/CSS/MathML 重绘。
- **印刷页码**：正文 `page-{印刷页}` 锚点、章首 `start_pagebreak`、`nav.xhtml` 的 `page-list`，阅读器可显示原书页码。
- **可重复校对**：`overrides.json` 支持替换文本、改 LaTeX、删块、段落转表格、注入漏识块；构建结束输出生效/未匹配清单。
- **全量 QA**：IR schema 校验、注释引用/回链、XHTML 内部链接、OPF/NCX、zip 布局、epubcheck，以及可选的参考 EPUB 字符级 diff。
- **EPUB 3 + NCX 回退**：`nav.xhtml` 为主目录，`toc.ncx` 兼容旧阅读器。

## 示例

| | |
|---|---|
| ![封面](examples/political-economy/screenshots/cover.png) | ![目录](examples/political-economy/screenshots/toc.png) |
| 封面 | 生成的目录与页码 |
| ![价值形态公式](examples/political-economy/screenshots/ch01_valueforms.png) | ![章末注释](examples/political-economy/screenshots/ch02_notes_visible.png) |
| 原生 MathML 多行公式 | 章末注释常显（Readest） |
| ![工作日示意图](examples/political-economy/screenshots/ch02_workday.png) | ![交换图式](examples/political-economy/screenshots/ch06_diagram.png) |
| 原生 CSS 工作日示意图 | 原生 CSS 两大部类交换图式 |

示例的构建细节、扫描件缺陷处理和校对记录见 [`examples/political-economy/README.md`](examples/political-economy/README.md)。

## 流水线

```text
PDF ──render_pages──> pages/pNNN.png ──run_ocr (PaddleOCR-VL)──> ocr/pNNN.json
                                                     │
                                              build_ir.py
                                                     │
                                              ir/book.json
                                              ir/chapters/ch01.json ...
                                                     │
                                             render_xhtml.py
                                                     │
                                             build/OEBPS/*.xhtml
                                                     │
                                              pack_epub.py
                                                     │
                                             dist/book.epub
                                                     │
                                        qa_epub.py / epubcheck
```

IR 把每本书拆成 `book.json` + 一章一个 JSON，便于 git diff、单章重生成和人工检查。schema 在 [`schema/book-ir.schema.json`](schema/book-ir.schema.json)。

### PaddleOCR-VL 是上游，不是构建依赖

流水线的输入契约就是 PaddleOCR-VL 的输出：`ocr/pNNN.json` 必须是它的 `res.parsing_res_list` 格式（`block_label` / `block_content` / `block_bbox` / `block_id`）。要处理一本新书，**必须先跑 OCR 阶段**；只有“已经有 `ocr/`、只想重建 EPUB”时才可以跳过 Paddle。

`build_ir.py` / `render_xhtml.py` 不 import Paddle，也不联网，所以构建阶段可以在没有 OCR 环境的机器上跑。这是把 OCR 和编译拆开的原因，不表示 Paddle 可以换成任意 OCR——换 OCR 需要写适配层。

### 从 OCR 到 IR 需要 LLM 吗？

不需要。`build_ir.py` 是确定性的纯 Python：按 `chapters.yaml` 切章、合并跨页段落、抽脚注并按 `(页, 原标记)` 匹配、清洗 LaTeX/表格、生成页码锚点；`render_xhtml.py` 再把 IR 渲染成 XHTML/MathML。整个构建过程不调用模型。

需要人（或 LLM 辅助）在构建之外完成的是两类配置：

- `chapters.yaml`：章标题、页码范围、`skip_pages` / `page_swaps` / `supplement_pages`、`note_marker_fixes`、示意图参数；
- `overrides.json`：逐条文字/结构修正，来自校对阶段，构建时只读取、不生成。

OCR 阶段本身用的是 PaddleOCR-VL（视觉语言模型），所以“扫描页 → OCR JSON”有模型参与；“OCR JSON → IR”没有。

## 快速开始

### 1. 安装构建依赖

需要 Python 3.10–3.13；依赖与版本锁定在 `pyproject.toml` / `uv.lock`，用 [uv](https://docs.astral.sh/uv/) 管理。下面的 `uv sync` 只装构建依赖；处理新书还需要 PaddleOCR-VL（见 [OCR 阶段](#ocr-阶段新书必需需要-apple-silicon)）。

```bash
git clone https://github.com/lunaticabs/epub-magician.git
cd epub-magician
uv sync                        # 按 uv.lock 创建 .venv，安装构建依赖
./scripts/fetch-epubcheck.sh   # 可选，下载 epubcheck 到 tools/epubcheck/
```

`build.sh` 会自动使用仓库根的 `.venv/bin/python`，无需手动激活环境；也可以用 `uv run --no-sync ./build.sh`（不会改动已安装的 extra）。

> `uv.lock` 的包索引指向清华 PyPI 镜像，国内下载更快。如在海外或想改用官方 PyPI，重新解析一次即可：`uv lock --default-index https://pypi.org/simple && uv sync`。

### 2. 准备一本书

一个“书目目录”是构建的最小单位，所有相对路径都以它为准：

```text
mybook/
├── chapters.yaml          # 必需：书名、章节清单、页码规则、输出文件名
├── ocr/                   # 必需：PaddleOCR-VL 逐页 JSON
│   ├── p001.json
│   └── ...
├── assets/                # 可选：封面与图片
│   ├── cover.jpg
│   └── manifest.json
└── overrides.json         # 可选：文字/结构修正
```

`chapters.yaml` 最小示例：

```yaml
book:
  id: my-book
  title: 书名
  authors: [作者]
  publisher: 出版社
  language: zh-CN
  source:
    pages: "1-300"         # PDF 页范围，决定读取哪些 ocr/pNNN.json

chapters:
  - id: ch01
    type: chapter
    title: 第一章 ......
    match: [第一章, ......]  # 章号块、章名块上的文字
    start_page_hint: 12     # PDF 页，仅用于定位
```

### 3. 构建

```bash
./build.sh mybook
# 或进入书目目录后
cd mybook && /path/to/epub-magician/build.sh .
```

产物：

```text
mybook/
├── ir/                    # Book IR
├── build/OEBPS/           # 解包后的 EPUB 工作目录
├── preview_xhtml/         # 便于浏览器直接打开的 XHTML 快照
├── dist/book.epub
└── reports/
    ├── qa_ir.json         # schema / ID / 注释 / 页码锚点
    ├── render.json        # MathML、overrides 生效情况
    ├── qa_epub.json       # XHTML / OPF / NCX / zip / epubcheck
    └── qa.json            # 汇总
```

已有 `ocr/` 时构建不需要 PDF。若要从 PDF 重新生成页面图和封面：

```bash
BOOK_PDF=/path/to/book.pdf ./build.sh mybook
```

## OCR 阶段（新书必需，需要 Apple Silicon）

如果只是重建仓库里已有的 `ocr/`，可以跳过这一节；处理新书必须先得到 PaddleOCR-VL 的逐页 JSON。

OCR 依赖放在 `ocr` extra 里，与构建共用同一个 uv 环境；MLX-VLM server 单独跑：

```bash
uv sync --extra ocr
source .venv/bin/activate
```

PaddleOCR-VL 的版面检测跑在 PaddlePaddle CPU 上，VL 识别跑在 MLX-VLM server 上：

```bash
# 终端 1：启动 MLX server（独立临时环境，不碰项目 .venv）
uv run --no-project --python 3.12 --with mlx-vlm python -m mlx_vlm.server \
  --model ~/.ocr-bench/models/PaddleOCR-VL-1.6 \
  --host 127.0.0.1 --port 8080 --max-num-seqs 4

# 终端 2：在书目目录中渲染页面并识别
python /path/to/tools/render_pages.py --pdf /path/to/book.pdf --pages 1-271 --out pages --dpi 300
python /path/to/tools/run_ocr.py --pages 1-271 --out ocr --chunk 6 --concurrency 16
```

`run_ocr.py` 读取 `OCR_BENCH`（默认 `./.ocr-bench`）下的 `models/` 和缓存目录，也可以用 `--server-url`、`--model-dir` 覆盖。已完成的页会跳过。

> 安装 `ocr` extra 后，再执行 `uv sync` / `uv run` 时记得带上 `--extra ocr`，否则 uv 会把不属于默认依赖的包移除。

## 校对流程

1. 生成逐章校对材料（OCR 正文、注释、可选的参考 EPUB 字符 diff）：

   ```bash
   python /path/to/tools/proof_dump.py --ir ir --out reports/proof \
     --ref-epub /path/to/reference.epub   # 可选
   ```

2. 对照扫描页逐条核对，把修正写进 `reports/proof/chNN_corrections.json`；只写修正，不改 IR。

3. 合并成 `overrides.json`，并校验每条 `replace` 的旧串在单个文本 inline 内恰好出现一次：

   ```bash
   python /path/to/tools/merge_corrections.py \
     --ir ir --base overrides.json --proof reports/proof --out overrides.json
   ```

4. 重新 `./build.sh`。`reports/render.json` 会列出全部生效与未匹配的 override。

## 配置说明

### 顶层

| 字段 | 说明 |
|---|---|
| `output` | 成品 EPUB 路径，默认 `dist/book.epub` |

### `book`

| 字段 | 说明 |
|---|---|
| `id` / `title` / `authors` / `publisher` / `language` | OPF 元数据 |
| `edition` / `date` / `description` | 可选元数据 |
| `title_page.series` / `.title` / `.edition` / `.note` | 扉页排版；缺省时回退到书名 |
| `source.pages` | PDF 页范围，如 `"1-271"` |
| `source.pdf` / `.ocr` / `.ocr_run` | 记录用，不参与构建 |

### 章节与页码

| 字段 | 说明 |
|---|---|
| `chapters[].type` | `chapter` / `preface` / `appendix` / `afterword` |
| `chapters[].match` | 标题块文字；`chapter` 类型要求第一项是章号 |
| `chapters[].pattern` | 可选，覆盖默认章号正则 `^第[一二三四五六七八九十百]+章` |
| `chapters[].start_page_hint` | 期望起始 PDF 页，只用于定位 |
| `skip_pages` | 不进正文的页（版权页、重复扫描等） |
| `page_swaps` | 装订错页，如 `[[241, 242]]` 表示 242 在 241 前 |
| `supplement_pages` | 扫描件缺页时插入转录 JSON，支持 `after` 指定位置 |
| `page_anchor_ranges` | 给前置内容的页码锚点加前缀，避免与正文重号 |
| `body_start_pdf_page` | 正文起始页，用于页脚识别失败时推算印刷页码 |

### 结构修正

`overrides.json` 以 block/note id 为键，支持：

`replace`、`text`、`inlines`、`latex`、`drop`、`title`、`level`、`toc`、`caption`、`alt`、`type`、`html`、`rows`、`links`、`asset_id`、`insert_after`、`style`。

`type` 可把段落转成表格、把公式块转成原生交换图式；`insert_after` 用于补 OCR 漏掉的图式或编辑说明。ID 在 IR 内稳定，所以 overrides 可以跨次构建复用。

## 已知限制

- 章节切分针对中文书的 `第X章` 习惯优化；其他语言需为章节配置 `pattern`。
- 输入格式绑定 PaddleOCR-VL 的 `res.parsing_res_list`。
- 页脚页码识别失败时依靠相邻页推算和 `body_start_pdf_page`，缺页/错页需人工配置。
- 阅读器基线是 Readest + Zotero；Apple Books/Calibre 未做验收。
- EPUB 内含随机 UUID 与构建时间，构建产物不是逐字节可复现的。

## 许可证与版权

- **代码**：GNU Affero General Public License v3.0，见 [`LICENSE`](LICENSE)。Copyright (C) 2026 lunaticabs。
- **示例书籍内容**：`examples/political-economy` 下的 OCR 文本、封面和成品 EPUB 来自《政治经济学概论》（徐禾 等编，中国人民大学出版社，2011），仅用于演示本流水线；版权归原作者与出版者所有，**不适用 AGPL-3.0**。仓库不包含源 PDF 与 300 DPI 扫描页。若权利人认为公开示例不妥，请开 issue，我们会移除相关数据。
