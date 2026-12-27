---
name: panicle-talk
description: 将作物科学论文、田间试验台账与图件整理为可编辑的学术 PPTX，逐页核对处理归属、原始精度、派生指标、模板安全区与限时讲稿。适用于农学研讨会、答辩和田间日。
---

# Panicle Talk · 从田间小区到学术报告

## 先读完整材料，再定页序

1. 完整读 `case.json`、`task.md`、主论文全文、附表和图注。列出作物与品种、地点与季节、生育期、试验单位、处理与对照、重复、统计口径和测定单位。保留品种编号前导零、正负号和原始小数位。
2. 明确听众、语言、总秒数和页数。`exact_slides` 计入封面，`max_slides` 只给上限，区间同时约束两端。核对 `paper_index.json` 的 `brief_constraints` 和 `talk_digest.md`。任务与案例冲突时先查明原始要求，禁止靠截页、删限制语或修改索引消除冲突。
3. 面向评审专家交代试验单位、重复与统计显著性。面对农艺师，先讲地块、水分管理和生育期。跨学科汇报先解释指标含义和单位。案例未指定语言时检查引擎对任务与正文的推断，必要时在计划显式填写 `language` 为 `zh` 或 `en`。
4. 逐项抄录 `required_files`、`allowed_files`、结果字段及明确指定的 `output_pptx`、`deck_name`、`preview_dir`、`preview_pdf`。文件名用相对交付路径。核对现场要交的是整份 PDF、逐页 PNG，还是两者都要。

## 工作流

默认原件目录为 `/input`，工作目录为 `/app/work`，交付目录为 `/app/output`。三者必须互不包含。保持输入只读。以下命令在包根目录执行。

```sh
python -B engine/panicle_talk.py inspect
# 复核工作目录的 talk.starter.json，将审定计划另存为 deck_spec.json
python -B engine/panicle_talk.py build
python -B engine/panicle_talk.py verify
python -B engine/panicle_talk.py finalize
```

每个动作后都可指定 `--source`、`--scratch`、`--publish`，别名为 `--input`、`--work`、`--output`。也可先执行 `init` 按最新材料重新建索引和初稿，注意先保存已审定的计划。使用 `build --spec PATH` 可明确选择审定稿。首次自动建索引的 `build` 会串联重开核验。显式 `init` 后的分步构建要再执行 `verify`。只有验收通过的回执才可报告完成。

`inspect` 对空输入只提供空骨架。材料丰富时按证据准备多页草稿，逐页核对提取句是否真能支持该标题。不要把自动提纲和中性提示原样交付。找不到对应证据就删去断言或请作者提供原始材料。

## 把论文讲成一条可检验的主线

- 封面写作物、处理和研究问题，屏幕上不出现 case ID。连读正文标题，应当讲清“问题 → 方法 → 证据 → 边界”。每页只支撑一个主要判断，避免“研究背景”“结果分析”等空标题。
- 优先在正文保留结论、对照值和读图所需标签。`notes.explain` 解释读数成立的条件、原因或不可外推之处，`guide` 说清先读哪组、横纵轴或表头，再读哪一个变化，`transition` 把观察引向下一页。讲稿禁止照抄标题和要点。最后一页说清未检验的季节、地块或品种。
- 每页填写 `kind`、`title`、`sources`、`seconds` 和该页型必需内容。首张 `cover` 后至少有一张正文。省略总时长时取各页秒数之和。即使标题没有数字，也必须检查其方向、统计限定和出处。最短可用示例见 `schemas/talk-outline.schema.json` 的 `examples`。

## 逐条绑定原始证据与派生结果

原始段落、物理 PDF 页块和试验行以 `eN` 标识。`fN` 记录图件、出处、图注与哈希。逐条查看 `file`、`locator`、`text` 和 `cells`，同时对照原纸页。PDF 双栏、断词、旋转和图注需人工核读。`subpanels` 只定位图注中的分图说明，不推测图像像素边界。示意图标为 `schematic`，实测图标为 `empirical`，PDF 裁图必须引用同一物理页。300 DPI 指重绘采样率。

**强烈建议每个关键比较同时填写 `claims` 和 `derived_metrics`。** 前者保留实测值与结论限定，后者单独记录差值、增幅、百分点或倍数。两者的每一个 `source` 都必须列在同页 `sources` 中。下面的虚构材料仅用于演示，假定 `e7` 为 “Irrigated rice yielded 6.20 t/ha.”，`e8` 为 “Rainfed rice yielded 5.00 t/ha.”。真实报告必须替换成实际证据。

```json
{
  "kind": "claim",
  "title": "灌溉小区的水稻产量高于雨养小区",
  "seconds": 35,
  "sources": ["e7", "e8"],
  "bullets": ["灌溉与雨养的产量差为 1.20 t/ha。"],
  "claims": [
    {"subject":"Irrigated","comparator":"Rainfed","metric":"yield","value":"6.20","unit":"t/ha","polarity":"observed","scope":"current_trial","aggregation":"unspecified","source":"e7"},
    {"subject":"Rainfed","metric":"yield","value":"5.00","unit":"t/ha","source":"e8"}
  ],
  "derived_metrics": [{
    "name":"产量差","value":"1.20","unit":"t/ha","formula":"water - rain",
    "inputs":{
      "water":{"subject":"Irrigated","value":"6.20","unit":"t/ha","source":"e7"},
      "rain":{"subject":"Rainfed","value":"5.00","unit":"t/ha","source":"e8"}
    }
  }],
  "notes": {
    "explain":"这个差值描述两个处理的观测结果，是否有统计学差异还需查验试验报告。",
    "guide":"先定位雨养基准，再从灌溉产量中扣除该基准。",
    "transition":"接下来讨论这些观测能支持多大范围的建议。"
  }
}
```

- 主体、原精度数值和单位须同一子句或同行。`conditions` 只填该主体有明确记录的处理条件、生育期或地点。严禁把处理组的条件补给对照组。`quote`、`file`、`locator` 或物理 `page` 一经提供也必须匹配。
- `polarity` 可选 `observed`、`negative`、`untested`、`not_significant`、`limitation`。`scope` 可选 `current_trial`、`prior_work`、`schematic`。前人结果还要在 `prior` 提供同一文献的 `source` 和原文 `credit`。不得把前人数据当成本试验观测，不得把示意值画成实测图。
- `aggregation` 可填 `single`、`mean`、`median`、`range` 或 `unspecified`。无均值证据时不写均值。保留“不显著”“尚未验证”等限定。数值、单位、处理归属、极性及条件错误会中止发布。
- 输入可用变量映射或含 `name` 的数组。算式仅用 `+ - * / abs round`。例如相对增幅用 `round((water/rain-1)*100,1)`，结果为 `24.0%`。百分率直接相减报告百分点。不要把不同单位、不同统计口径混算，不得用常数顶替基线。比值小于 1.95 时禁止宣称翻倍。只在同页使用核验通过的派生值。检查两份审计中的 `inputs`、`formula`、`recomputed` 与 `verified`。

## 图件、母版与排练

- 选外部模板前查看 `templates` 下的版式名称、`role`、`placeholder_map`、`safe_canvas`、`avoid_regions` 和 `fonts`。版式从 1 开始。优先使用页级 `layout`，再取 `cover_layout` 或 `content_layout`，最后使用旧式 `layout` 或自动推荐。清理样张文字，保留麦穗、母版装饰、页脚和页码。主题色难以核验时使用高对比度局部底板。拒绝全幅遮罩、极小字号和越界。
- 三线表用 `kind: table`，提供 `headers`、`rows`、逐行 `sources`，改名列用 `columns` 对齐原字段。保留 2–6 列、1–8 行观测。`columns` 页用于两组并列解读，`metrics` 页可放 2–4 个原始测值。
- 可编辑图支持 `bar`、`column`、`line`。单系列用 `points`，多系列用 2–4 项 `series`，每项包含 `name` 和 `points`。各系列同一 `unit`、同一分类顺序，每点都要 `label`、`value`、`source`。处理名、生育期和值必须共同有据。检查工作簿、图例、负值零轴和对比度，详见 README。
- 核对 `slide_audit.json` 的 `storyline_audit`、`notes_overlap`、`pacing_audit`，逐条处理 `repair_plan`。中文按每秒 3.2–4.5 字，英文按每秒 2.0–2.8 词估算。听众提示见 `audience_cue`。超预算先删次要结果，再调版面。重新分配页秒数后确保总时长不变。大量重复的讲稿须改写，完全照抄触发的中性替换也须作者复核。
- 重开核对 `template_locked` 和 `protected_sha256`，确认所有可测文字对比度至少 4.5。检查 `render_review.json` 里的空白页、文字越界、行重叠、页数与待补 PNG。发生严重渲染问题时保留上次合法文件，在工作目录查失败审计，修正计划后重建。不要手工更改发布文件、索引、回执或封印。

## 交付前最后检查

开放交付包括 PPTX、`slide_audit.json`、`speaker_notes.md`、`evidence_map.json`、`reproduce.py`、`result.json` 和可用预览。`allowed_files` 非空时仅发布允许项，其余材料留在工作目录。案例标识保留原始 JSON 类型。补值使用 `responses` 或 `finalize --finalize-values PATH`，只填有据的附加字段。

查阅 `warnings`、`uncertainty`、`missing_files` 和 `output_contract_check.needs_agent_mapping`。加密或扫描 PDF、损坏附件及未能解析的模板部件须说明文件、页位和影响。没有 LibreOffice 时披露预览缺失，强制预览缺失必须保持 `partial`。按回执逐件核对 `artifacts` 与 `preview_sha256`。确认 `status` 为 `completed` 且 `contract_valid` 为真后再报告完成。闭合契约只允许部分公开字段时，在工作目录的 `delivery_record.json` 复核完整记录。
