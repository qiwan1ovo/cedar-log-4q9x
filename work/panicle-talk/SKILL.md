---
name: panicle-talk
description: 将各学科论文、附表与图件转成可编辑学术 PPTX。核验逐页引句和计算，生成讲稿、证据映射与预览。
---

# Panicle Talk · 论文到学术汇报

## 第一步　盘点原件

在包根目录运行。输入只读，输入、工作、交付目录必须互不包含。

```sh
python3 -B engine/panicle_talk.py inspect
```

- 默认目录依次为 `/input`、`/app/work`、`/app/output`。
- 可用 `--source`、`--scratch`、`--publish`，别名为 `--input`、`--work`、`--output`。
- `init` 等同 `inspect`。检查 `case.json`、`task.md`、输出契约和工作目录的 `talk_digest.md`。
- 通读论文、图注和附表。用 `paper_pages.json` 核对物理页、完整文本、图件坐标和模板版式。
- 明确听众、语言、页数、时长和必交文件。页数包含封面。扫描件缺文字时先找可靠文字来源。
- 将 `talk.starter.json` 另存为工作目录的 `deck_plan.json` 并补齐正文和讲稿。

## 第二步　写计划并构建

每页围绕一个判断组织。连读标题应能交代问题、方法、证据和边界。
农学报告可按处理、对照、试验单位和季节展开。

以下示例为虚构材料，须替换为原文证据。

```json
{
  "title": "供水条件与小区产量",
  "cover_notes": "我们比较同季的两组小区，讨论结论的适用范围。",
  "slides": [{
    "kind": "chart",
    "title": "灌溉小区的观测产量高于雨养小区",
    "page": 3,
    "quote": "Irrigated plots yielded 6.20 t/ha. Rainfed plots yielded 5.00 t/ha.",
    "layout_mode": "split",
    "bullets": ["比较同一季节的两组观测。"],
    "chart": {
      "type": "column", "name": "产量", "unit": "t/ha",
      "categories": ["Irrigated", "Rainfed"], "values": ["6.20", "5.00"]
    },
    "notes": "先看两组共同的零点，再读柱顶数值。仅凭这次比较还无法判断跨季稳定性。"
  }]
}
```

- 顶层可加 `subtitle`、`paper`、`deck`、`duration_seconds`、`language`（zh/en）和 `responses`。
- `template` 选 PPTX/POTX 模板，`seed_deck` 选要改写的起始稿，两者选一。文件名相对输入目录。
- 每页必填 `kind`、`title`、`page`、`quote`、`notes`。首项对应第 2 张。可加 `summary` 和 `locator`。
- 页码从 1 起算，摘录必须在同一物理页连续出现。单主论文自动绑定，多文件可逐页指定 `source`。
- `notes` 和 `cover_notes` 可写一段话或含 explain、guide、caveat、transition 的对象。避免照抄页文。
- 可省略 `seconds` 自动配速。排练按中文 3.5–4.5 字/秒、英文 2.0–2.8 词/秒。
- `role` 默认 result，可选 method、prior、limitation、schematic。前人结果须用 prior 和原文可查的 `attribution` 姓名或姓名数组。
- `layout_mode` 默认 wide。split 左栏放 1–5 条 `bullets`，右栏放图或表。

### 选择正文页型

- `findings` 放要点、双栏 `columns`（各含 title、bullets）或 2–4 个 `kpis`（label、value、unit）。
- `figure` 写 `"figure":{"crop_box":[60,115,510,365],"caption_anchor":"Fig. 2"}`。
  坐标为 PDF 点，顺序左、上、右、下。默认旋转后显示坐标，可用 `coord_mode: "unrotated"`。
  `dpi` 默认 300，范围 220–600。可选锚点须唯一匹配同栏 72 点内的图注。
  也可写 `"figure":{"figure_id":"paper.pdf#p3-1"}`，从索引复制候选名，独立图片用相对文件名。
- `chart` 可选 column、bar、line。多系列将 name、values 换为 `series` 数组，每项含 name、values，共用分类和单位，最多 4 组。
- `table` 写 `"table":{"headers":["组别","产量 (t/ha)"],"rows":[["Irrigated","6.20"]]}`，保留单位与精度。
- `schematic` 配 `steps` 字符串数组。示意图用 `is_schematic: true` 标识，禁止编造实测图表。

### 核对数字

保留原文符号、单位、小数位和限定语。检查每个主体与数值的关系。多篇引文可共存。
派生值须在同页声明 `calculations` 数组。

```json
[{"name":"差值","value":"1.20","unit":"t/ha","formula":"a-b",
  "operands":{"a":{"value":"6.20","unit":"t/ha"},"b":{"value":"5.00","unit":"t/ha"}}}]
```

操作数默认查本页引句，跨页时每项同时补 `page` 与 `quote`。单样本和均值不可混算。
加减须同单位。算式只用命名操作数、四则运算、abs、round 及比例常量 1、100。

```sh
python3 -B engine/panicle_talk.py build
```

## 第三步　重开审验与交付

```sh
python3 -B engine/panicle_talk.py verify
```

- 自定计划用 `--spec PATH`，后续沿用。默认 `--render-mode auto`。检查每页预览、讲稿、`evidence_map.json` 和 `slide_audit.json`。
- 线框 PNG 只供检查结构。契约必交 PDF 时须取得真实渲染。检查 `warnings` 中的缩字、主题色、语速和边界提示。
- 失败先查 `issues`、`missing_files` 和 `output_contract_check.needs_agent_mapping`。修改正文后重新构建。
- 仅缺额外字段时执行 `python3 -B engine/panicle_talk.py finalize --finalize-values PATH`，文件为有据的 JSON 对象。
- 核对 `result.json`。白名单或闭合契约下查工作目录 `delivery_record.json`。仅在退出码 0、`status` 为 completed 且 `contract_valid` 为真时交付。
