# 示例：《政治经济学概论》OCR → EPUB

徐禾 等编《政治经济学概论》（第三版，中国人民大学出版社，2011）的完整 OCR 版 EPUB，用来演示 EPUB Magician 从 271 页 PaddleOCR-VL 结果到成品电子书的整条流水线。

- 成品：[`dist/政治经济学概论_OCR版.epub`](dist/政治经济学概论_OCR版.epub)（631.2 KiB，22 entries）
- QA 摘要：[`reports/qa_summary.md`](reports/qa_summary.md)
- 范围：封面、扉页、目录、序言、第一至十一章（PDF 第 1–271 页 / 印刷页 1–261）
- 校验：epubcheck 5.4.0，**0 fatals / 0 errors / 0 warnings**

> 扫描 PDF 止于印刷页 261；目录所列“出版后记”（262）不在扫描件内，参考版本也没有这一部分，因此未收录。

## 仓库里有什么

```text
ocr/            PaddleOCR-VL 逐页 JSON（p001–p271），构建的真实输入
ir/             Book IR：book.json + chapters/*.json
assets/         封面与 manifest（全书仅 1 张图片）
supplement/     缺失页补录（读者照片转录的 p231.json）
chapters.yaml   书名、章节清单、页码规则、扫描件修补配置
overrides.json  92 条文字/结构修正
reports/        QA 报告、校对合并记录、与参考 EPUB 的文本 diff
screenshots/    README 预览图
dist/           最终 EPUB
build.sh        构建入口（调用仓库根的通用 build.sh）
```

出于体积和版权考虑，**源 PDF 与 300 DPI 扫描页（`pages/`，219 MB）不在此仓库**；没有它们也能从 `ocr/` 完整重建。`reports/proof/` 里的逐章校对材料和参考 EPUB 文本同样只保留在本地。

## 重建

```bash
# 依赖：仓库根执行过 pip install -r requirements.txt
./build.sh
```

等价于在仓库根执行：

```bash
./build.sh examples/political-economy
```

产物会覆盖 `ir/`、`build/`、`dist/政治经济学概论_OCR版.epub` 和 `reports/*.json`。构建阶段不需要 PDF；如果要从 PDF 重新渲染页面和封面：

```bash
BOOK_PDF=/path/to/政治经济学概论.pdf ./build.sh
```

## 规模

| 项目 | 数值 |
|---|---|
| OCR 页 | 271（p243 为重复扫描，实际使用 111 页；另据读者照片补录印刷第 231 页 1 页） |
| IR block | 1735（序言 10、ch01 259、ch02 181、ch03 96、ch04 179、ch05 171、ch06 136、ch07 127、ch08 131、ch09 159、ch10 152、ch11 134） |
| 注释 | 314 条，正文引用 327 处（合并注共享同一 note） |
| 页码锚点 | 264 个（正文 `page-1`…`page-261`，含补录的 `page-231`；序言/目录另有前缀） |
| 独立公式 | 39 个，全部原生 MathML（IR 内 MathML 共 253 处） |
| 表格 | 15 张（第四章 2、第五章 1、第七章 5、第十章 7） |
| 原生 HTML/CSS 示意图 | 7 幅（工作日 3、循环括号 1、交换图式 3） |
| overrides | 92 条 |
| epubcheck | 0 errors / 0 warnings |

## 扫描件缺陷怎么处理

1. **p241 / p242 装订颠倒**：`chapters.yaml` 的 `page_swaps` 把阅读顺序改为 242 → 241；`page-list` 中 `page-232` 在 `page-233` 前。
2. **p243 重复扫描**：与 p241 同为印刷第 233 页，加入 `skip_pages`，避免重复正文和重复页码锚点。
3. **印刷第 231 页整页缺失**：p230 末尾“则增产的”直接接到 p232。据读者提供的另一印次照片转录为 `supplement/p231.json`，通过 `supplement_pages` 插在 PDF p240 之后，补回 `page-231` 锚点与正文连续性；新增两条注释按引用顺序编号，原第 19 条以后顺延。
4. **p199 合并注 `②③`**：VL 把 ② 读成 `I`，`note_marker_fixes` 按页补回 ②，正文两处引用共享同一 note。
5. **第十章罗马数字**：OCR 把“级差地租Ⅰ”读成拉丁 `I`，按扫描页统一为全角罗马数字Ⅰ。

## 校对

1. `tools/proof_dump.py` 生成逐章 OCR 文本、注释、参考文本与字符 diff。
2. 每章一名校对员对照 300 DPI 扫描页核对，产物为 `reports/proof/chNN_corrections.json`。
3. `tools/merge_corrections.py` 合并 `overrides.json`、Lead 修正与逐章修正，并校验每条 `replace` 旧串在单个 text inline 内恰好出现一次。
4. 重新构建，`reports/render.json` 审计 override 生效情况。

原则：参考 EPUB 的误字（“成干上万”“资本冢”“英傍”）和原书误植（“工人阶段”“两级分化”“1935—1882”）都以扫描页为准保留，不按参考版改写。

## 实现要点

- **注释**：`epub:type="footnotes"` + CSS `display: block !important`，兼顾 Readest 的章末常显和 popup 跳转。
- **公式**：`array` → `<mtable>`，不用 `aligned`；清掉 `\left.`/`\right.` 产生的空 `<mo>`；`\Pi` 系统性误识统一归一为 `\mathrm{II}`。
- **示意图**：工作日图用 CSS 刻度/线段；三形态循环用 grid + 边框括号；两大部类交换图式用 grid + 边框 + MathML，不依赖扫描图或 SVG。
- **表格**：跨页“表 X—Y + 续前表”在 IR 阶段合并；第十章两级表头保留 rowspan/colspan。
- **页码**：正文 `page-{印刷页}`，序言 `page-preface-*`，目录 `page-toc-*`；每章首页 `start_pagebreak`，`nav.xhtml` 生成 `page-list`。

## 版权

本书文字、封面与成品 EPUB 版权归徐禾等作者与中国人民大学出版社所有，放在本仓库仅用于演示 OCR → EPUB 流水线，不适用仓库代码的 AGPL-3.0 许可证。若权利人认为公开示例不妥，请开 issue，我们会移除相关数据。
