# panicle-talk v2 · 本地验收说明

适用赛题为 Bohrium 论文转学术 PPT（`ppt-c7b80f0d`）。本目录仅含源码、计划 Schema、说明和离线测试。演示稿、论文、图片、工作簿、预览和回执均在运行时生成。

## 执行入口

从 [SKILL.md](SKILL.md) 开始。依赖、参数、约束与示例见 [README.md](README.md)。在包根目录执行下列命令，默认读 `/input`，写 `/app/work` 与 `/app/output`。

```sh
python -B engine/panicle_talk.py inspect
# 写入 /app/work/deck_plan.json
python -B engine/panicle_talk.py build
python -B engine/panicle_talk.py verify
```

`init` 为盘点别名。契约缺少补充字段时查 `output_contract_check.needs_agent_mapping`，再运行 `python -B engine/panicle_talk.py finalize --finalize-values /app/work/answers.json`。不能用补值改写系统状态或摘要。

## 架构与责任

| 文件 | 可复核的结果 |
| --- | --- |
| `engine/panicle_talk.py` | 计划校验、默认论文与语言、配速、构建和重放 |
| `engine/source_reader.py` | 物理页索引、图件候选、图注、旋转坐标、裁图摘要和模板清单 |
| `engine/claim_audit.py` | 连续引句、数值与单位、组别、限定语、前人归属和安全算术 |
| `engine/slide_forge.py` | 全幅与分栏、原生图表和三线表、模板避让、起始稿变更 |
| `engine/proof_gate.py` | 重开逐页核验、图表缓存与工作簿、部件字节、文字对比度和渲染 |
| `engine/delivery.py` | 互斥目录、原子替换、契约路由、白名单、闭合结果和回执封印 |

正文直接引用 `source`、`page`、`quote`。图件用 PDF 点坐标或索引里的候选名。虚构农学材料仅用于示例。测试另含聚合物、器件和传感器数据。无学科专用判定词表。

## 离线验收

```powershell
python -B fixtures\smoke_check.py
python -B audit\tool_probes.py
python -B -m unittest discover -s tests -v
```

冒烟用例临时绘制两页 PDF，包含多篇引文、矢量图和研究边界，检查四页原生稿、讲稿、300 DPI 裁图、重算与契约状态。

12 项探针依次覆盖空输入、多引文、跨学科合理结论、伪引与错页、数值符号和单位、组别互换、边界反转、合法派生、非法派生、原生图表与三线表篡改、模板及对比度、交付补值和产物篡改。成功末行为 `TOOL PROBES: 12/12 passed`。

| 测试文件 | 数量 | 重点 |
| --- | ---: | --- |
| `test_claims_v2.py` | 11 | 直接证据、术语重叠、算式、精度与非测量编号 |
| `test_sources_v2.py` | 6 | 双栏与三栏、上下标、图注、矢量与光栅、四种旋转方向 |
| `test_forge_v2.py` | 6 | 原生图表和表格、全幅与分栏、模板、起始稿和字体 |
| `test_pipeline_v2.py` | 15 | 实投与降级、路径、封印、契约、节奏、预览更新和补值重放 |
| 合计 | 38 | LibreOffice 不可用时，实投测试跳过 |

## 验收结论的边界

- 事实错误、证据缺失、契约缺项或保存后的内容被更改，命令返回非零并报告 partial。可选渲染失败、缩字或配速偏差仅告警。必交 PDF 缺失会阻止完成。
- 线框预览标明页码和 WIREFRAME。复杂背景、继承主题色、图件自动边界、跨语言歧义以及扫描件需要人工核读。
- 验收时检查当次命令输出。白名单和闭合结果下，完整审计留在工作区。只有 completed 且 contract_valid 为真才表示交付条件满足。
