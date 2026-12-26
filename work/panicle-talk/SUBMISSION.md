# Panicle Talk 提交说明

## 好任务
农学田间试验论文与作物观测台账转化为学术报告 PPTX 时，必须区分当代试验实测与前人文献引用，保真保留品种编号、生育期、负值减产符号与原图像素，同时满足演讲时长分配、三线表排版、原生图表联动及对比度审验。

## 好作品
- 主控入口 [panicle_talk.py](engine/panicle_talk.py) 与契约调度层 [delivery.py](engine/delivery.py) 支持极简两步 `inspect` → `build`（自动串联语料索引 `paper_index.json`、PPTX 构建与独立重开核验），同时兼容显式分步与 `--finalize-values` 补值。
- 自动拆解 PDF 旋转页与双栏图注，输出 300 DPI 原图裁切，原生生成三线表、可编辑柱/条形图与分节讲稿（说明/导读/过渡），并通过 [deck_proof.py](engine/deck_proof.py) 与 [talk_evidence.py](engine/talk_evidence.py) 复核线框防重叠、WCAG 4.5:1 对比度与模板母版锁定。
- 内置 [tool_probes.py](audit/tool_probes.py) 执行 6 项离线防伪与契约故障注入检测。

## 好效果
- 洁净室 `66/66` 单元测试与 `6/6` 工具探针全部通过，支持在独立 `/app` 环境下两步直出 `talk.pptx`、`slide_audit.json`、`speaker_notes.md`、`evidence_map.json` 与 `completed` / `contract_valid=true` 回执。
