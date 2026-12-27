# Panicle Talk · 本地验收说明

适用赛题为 Bohrium 论文转学术 PPT（`ppt-c7b80f0d`）。包内仅保留文本源码、Schema、测试和文档，演示文稿、内嵌工作簿、裁图与预览均在运行时生成。未执行线上提交。

## 交付内容

| 位置 | 可核对的改动 |
|---|---|
| [SKILL.md](SKILL.md)、[README.md](README.md) | 先通读全文和任务，再拟定面向农艺师或答辩评委的页序，给出短计划、事实账本、图表和修复指引 |
| [主入口](engine/panicle_talk.py)、[摄取器](engine/field_intake.py) | 五个子命令和原参数别名、精确页数与区间、语言、听众、时长、输入定位、双栏、分图和多页骨架 |
| [计划 Schema](schemas/talk-outline.schema.json)、[事实核验](engine/field_facts.py) | 兼容旧计划，核验同句或同行的实体、原精度数值、单位、条件、极性及派生指标 |
| [排练与证据](engine/talk_evidence.py) | 逐页讲稿、标题主线、听众和秒数建议、派生输入出处、重算值与重放脚本 |
| [原生排版](engine/panicle_talk.py) | 角色版式、安全区、母版部件锁定、局部底板、麦穗纹样、原生三线表和 2–4 系列图表 |
| [预览复核](engine/deck_proof.py)、[契约交付](engine/delivery.py) | 逐页修复、保底版本、指定路径、逐件 SHA-256、受限交付和原子封印 |
| [冒烟](fixtures/smoke_check.py)、[工具探针](audit/tool_probes.py)、[同输入对照](audit/compare_trial.py) | 临时生成虚构水稻或小麦试验，运行后清理样例和二进制产物 |

常用操作为 `inspect` → 审定 `deck_spec.json` → `build` → `verify` → `finalize`。首次自动建索引的 `build` 会自动重验。`init` 可显式重做索引与初稿，`--spec` 指向审定计划，`--finalize-values` 提供有凭据的额外业务值。路径参数、输出清单及异常处置见 [README](README.md)。严禁仅凭程序退出码推断交付完成，需检查回执和实际文件。

## 离线验收

在包根目录执行，Windows PowerShell 可用以下命令。同输入对照也支持 `--native-only`。

```powershell
python -B fixtures\smoke_check.py
python -B audit\tool_probes.py
python -B -m unittest discover -s tests -v
python -B audit\compare_trial.py
```

原有 66 项测试原样保留。新增 [16 项事实核验](tests/test_field_facts.py)、[8 项摄取与任务解析](tests/test_field_intake.py)、[8 项模板和图表检查](tests/test_template_series.py) 及 [12 项排练、预览与修复检查](tests/test_rehearsal_delivery.py)，共 110 项。16 项工具探针保留原来的 6 项，并复用 10 组具名事实测试。两者有重叠，不能相加当作独立测试数。

| 新增探针 | 现场注入 | 通过条件 |
|---|---|---|
| 7 | 灌溉小麦 6.20 t/ha，对照 5.00 t/ha | 接受两条原始记录 |
| 8 | 虚构引句或不存在的证据键 | 拒绝 |
| 9 | 真引句配错误物理页、条目或定位 | 拒绝 |
| 10 | 正文、结论页去掉出处 | 拒绝 |
| 11 | 改标题、要点和讲稿中的读数、正负号或精度 | 拒绝 |
| 12 | t/ha 换 kg/ha、min 换 h、°C 换 K | 拒绝 |
| 13 | 中英文对照句、分栏或表格记录互换处理值 | 即使无 `claims` 也拒绝 |
| 14 | 未验证改已验证、不显著改显著、单小区改均值 | 拒绝 |
| 15 | 6.20 减 5.00 得 1.20 t/ha，相对增幅 24.0% | 接受并记录重算过程 |
| 16 | 错算、使用虚构的 4.00 基线、把 1.24 倍称作翻倍 | 三项都拒绝 |

## 同输入对照的口径

脚本现场生成一篇 9 个物理页的虚构稻作试验 PDF、一份带静态装饰的 PPTX 模板和一套任务文件。两份 5 页计划共用输入，核对源哈希。基础稿使用默认画布、原始观测和照读式讲解，复核稿选用外部模板、重写讲稿并单列产量差。两份均执行完整的事实、原生结构和重开检查。前者的模板安全区页数为零表示没有选择模板。

脚本用独立预期页序和原文 SHA-256 检查错页、错引。返工页按讲稿重复、超时、文字重叠、原生几何、空白或越界的页码去重。比较耗时取本次构建和核验的墙钟时间，受 Office 启动和本机负载影响。不能由此推断真实赛题的速度或得分。N-gram、否定语境、版式和分栏识别均有规则边界，正式报告仍要人工复核原文、讲稿与预览。

本次实测两份输出各有 1 份 PDF 和 5 张逐页 PNG，均未检出空白、越界、文字行重叠或错页。基础稿的 4 页正文讲稿重合度均为 1，复核稿依次为 0.0269、0.0269、0.07、0.07。复核稿 5 页全部通过模板安全区检查，最低实测对比度为 5.07467，返工页数从 4 页降至 0 页。

## 本轮完整运行输出

<details open>
<summary>python -B fixtures\smoke_check.py　退出码 0</summary>

```text
PASS: panicle-talk offline field presentation verified
```

</details>

<details open>
<summary>python -B audit\tool_probes.py　退出码 0</summary>

```text
1. PASS empty field inventory is read-only
2. PASS disk geometry notes and numeric tampering
3. PASS signed workbook edit fails even with unchanged chart cache
4. PASS open field contract rejects missing and mistyped measurements
5. PASS computed contract values survive an atomic rerun
6. PASS protected fields, path traversal and edited field evidence are rejected
7. PASS exact wheat treatment readings accepted
8. PASS fabricated quotations and keys rejected
9. PASS real quotation with wrong page or record rejected
10. PASS missing body and conclusion citations rejected
11. PASS altered title, body and notes values rejected
12. PASS t/ha to kg/ha, min to h and Celsius to kelvin rejected
13. PASS English, Chinese and TSV treatment swaps rejected
14. PASS scope, significance and single-plot reversals rejected
15. PASS verified yield gap and relative gain accepted
16. PASS wrong arithmetic, forged baseline and false doubling rejected
TOOL PROBES: 16/16 passed
```

</details>

<details>
<summary>python -B -m unittest discover -s tests -v　退出码 0</summary>

```text
test_annotated_short_plan_keeps_case_budget_and_readonly_author_copy (test_delivery.TalkDelivery.test_annotated_short_plan_keeps_case_budget_and_readonly_author_copy) ... ok
test_chinese_notes_and_empirical_plate_keep_exact_values (test_delivery.TalkDelivery.test_chinese_notes_and_empirical_plate_keep_exact_values) ... ok
test_commands_have_help_without_any_inputs (test_delivery.TalkDelivery.test_commands_have_help_without_any_inputs) ... ok
test_complete_native_deck_real_template_and_contract (test_delivery.TalkDelivery.test_complete_native_deck_real_template_and_contract) ... ok
test_disk_geometry_notes_and_numeric_tampering (test_delivery.TalkDelivery.test_disk_geometry_notes_and_numeric_tampering) ... ok
test_empty_inbox_still_checkpoints_and_offers_a_plan (test_delivery.TalkDelivery.test_empty_inbox_still_checkpoints_and_offers_a_plan) ... ok
test_exact_source_binding_for_each_metric_and_bar (test_delivery.TalkDelivery.test_exact_source_binding_for_each_metric_and_bar) ... ok
test_extra_result_field_required_until_answered (test_delivery.TalkDelivery.test_extra_result_field_required_until_answered) ... ok
test_guide_fixture_and_reproducible_build (test_delivery.TalkDelivery.test_guide_fixture_and_reproducible_build) ... ok
test_native_three_rule_table_binds_each_treatment_and_value (test_delivery.TalkDelivery.test_native_three_rule_table_binds_each_treatment_and_value) ... ok
test_schema_path_and_routing_errors_leave_partial_result (test_delivery.TalkDelivery.test_schema_path_and_routing_errors_leave_partial_result) ... ok
test_schematic_cannot_become_an_empirical_figure (test_delivery.TalkDelivery.test_schematic_cannot_become_an_empirical_figure) ... ok
test_source_index_crop_and_audit_are_not_trusted (test_delivery.TalkDelivery.test_source_index_crop_and_audit_are_not_trusted) ... ok
test_table_never_invents_a_unit_or_swaps_treatment_arms (test_delivery.TalkDelivery.test_table_never_invents_a_unit_or_swaps_treatment_arms) ... ok
test_unusable_optional_document_does_not_block_valid_plan (test_delivery.TalkDelivery.test_unusable_optional_document_does_not_block_valid_plan) ... ok
test_atomic_write_preserves_prior_file_and_leaves_no_staging_file (test_delivery_contract.DeliveryContract.test_atomic_write_preserves_prior_file_and_leaves_no_staging_file) ... ok
test_bundled_schema_with_no_optional_validator (test_delivery_contract.DeliveryContract.test_bundled_schema_with_no_optional_validator) ... ok
test_closed_result_preserves_private_evidence_and_rejects_drift (test_delivery_contract.DeliveryContract.test_closed_result_preserves_private_evidence_and_rejects_drift) ... ok
test_multilingual_field_names_and_byte_order_marks (test_delivery_contract.DeliveryContract.test_multilingual_field_names_and_byte_order_marks) ... ok
test_no_user_override_or_path_escape_even_if_destination_is_read_only (test_delivery_contract.DeliveryContract.test_no_user_override_or_path_escape_even_if_destination_is_read_only) ... ok
test_optional_fields_and_stale_prints_do_not_mask_missing_evidence (test_delivery_contract.DeliveryContract.test_optional_fields_and_stale_prints_do_not_mask_missing_evidence) ... ok
test_presence_is_recomputed_for_empty_and_removed_outputs (test_delivery_contract.DeliveryContract.test_presence_is_recomputed_for_empty_and_removed_outputs) ... ok
test_receipt_metadata_and_nested_agronomy_schema (test_delivery_contract.DeliveryContract.test_receipt_metadata_and_nested_agronomy_schema) ... ok
test_required_artifacts_and_nested_result_fields (test_delivery_contract.DeliveryContract.test_required_artifacts_and_nested_result_fields) ... ok
test_whitelist_and_optional_trial_fields (test_delivery_contract.DeliveryContract.test_whitelist_and_optional_trial_fields) ... ok
test_evidence_is_regenerated_instead_of_trusting_published_text (test_evidence.RiceBriefingEvidence.test_evidence_is_regenerated_instead_of_trusting_published_text) ... ok
test_explicit_allowlist_keeps_private_evidence_in_scratch (test_evidence.RiceBriefingEvidence.test_explicit_allowlist_keeps_private_evidence_in_scratch) ... ok
test_notes_and_source_anchors_match_the_native_deck (test_evidence.RiceBriefingEvidence.test_notes_and_source_anchors_match_the_native_deck) ... ok
test_replay_recovers_the_approved_notes_and_rejects_changed_inputs (test_evidence.RiceBriefingEvidence.test_replay_recovers_the_approved_notes_and_rejects_changed_inputs) ... ok
test_altered_title_or_body (test_field_facts.FieldAdversaries.test_altered_title_or_body) ... ok
test_altered_units (test_field_facts.FieldAdversaries.test_altered_units) ... ok
test_claim_conditions_cannot_migrate_from_the_other_arm (test_field_facts.FieldAdversaries.test_claim_conditions_cannot_migrate_from_the_other_arm) ... ok
test_correct_treatment_records (test_field_facts.FieldAdversaries.test_correct_treatment_records) ... ok
test_fabricated_quote_or_key (test_field_facts.FieldAdversaries.test_fabricated_quote_or_key) ... ok
test_mixed_aggregations_and_incompatible_units_do_not_pass (test_field_facts.FieldAdversaries.test_mixed_aggregations_and_incompatible_units_do_not_pass) ... ok
test_non_significance_claim_needs_a_real_qualifier (test_field_facts.FieldAdversaries.test_non_significance_claim_needs_a_real_qualifier) ... ok
test_percentage_points_and_named_array_operands_are_page_local (test_field_facts.FieldAdversaries.test_percentage_points_and_named_array_operands_are_page_local) ... ok
test_polarity_significance_and_single_plot (test_field_facts.FieldAdversaries.test_polarity_significance_and_single_plot) ... ok
test_safe_arithmetic_rejects_code_constants_and_nonfinite_results (test_field_facts.FieldAdversaries.test_safe_arithmetic_rejects_code_constants_and_nonfinite_results) ... ok
test_scope_metric_and_direction_cannot_be_reassigned (test_field_facts.FieldAdversaries.test_scope_metric_and_direction_cannot_be_reassigned) ... ok
test_treatment_swap_without_claims (test_field_facts.FieldAdversaries.test_treatment_swap_without_claims) ... ok
test_uncited_body_or_conclusion (test_field_facts.FieldAdversaries.test_uncited_body_or_conclusion) ... ok
test_verified_difference_and_relative_gain (test_field_facts.FieldAdversaries.test_verified_difference_and_relative_gain) ... ok
test_wrong_math_forged_baseline_and_doubling (test_field_facts.FieldAdversaries.test_wrong_math_forged_baseline_and_doubling) ... ok
test_wrong_page_or_record (test_field_facts.FieldAdversaries.test_wrong_page_or_record) ... ok
test_column_order_and_subpanels_are_physical (test_field_intake.FieldIntake.test_column_order_and_subpanels_are_physical) ... ok
test_conflicting_case_and_task_are_retained_and_stop_publication (test_field_intake.FieldIntake.test_conflicting_case_and_task_are_retained_and_stop_publication) ... ok
test_exact_bounds_and_duration_are_independent (test_field_intake.FieldIntake.test_exact_bounds_and_duration_are_independent) ... ok
test_language_uses_task_then_main_paper_and_allows_override (test_field_intake.FieldIntake.test_language_uses_task_then_main_paper_and_allows_override) ... ok
test_multi_page_starter_uses_exact_timing_and_source_bound_roles (test_field_intake.FieldIntake.test_multi_page_starter_uses_exact_timing_and_source_bound_roles) ... ok
test_multiformat_rows_keep_precision_captions_and_locators (test_field_intake.FieldIntake.test_multiformat_rows_keep_precision_captions_and_locators) ... ok
test_scan_encryption_and_damaged_companions_keep_intact_sources (test_field_intake.FieldIntake.test_scan_encryption_and_damaged_companions_keep_intact_sources) ... ok
test_task_paths_and_case_variants_do_not_index_metadata (test_field_intake.FieldIntake.test_task_paths_and_case_variants_do_not_index_metadata) ... ok
test_all_claim_surfaces_require_evidence (test_guardrails.EvidenceBoundaries.test_all_claim_surfaces_require_evidence) ... ok
test_budget_matches_both_case_and_speaker_schedule (test_guardrails.EvidenceBoundaries.test_budget_matches_both_case_and_speaker_schedule) ... ok
test_case_identifier_is_never_a_cover_label (test_guardrails.EvidenceBoundaries.test_case_identifier_is_never_a_cover_label) ... ok
test_grounding_is_local_to_the_cited_record (test_guardrails.EvidenceBoundaries.test_grounding_is_local_to_the_cited_record) ... ok
test_literature_baseline_requires_the_matching_credit (test_guardrails.EvidenceBoundaries.test_literature_baseline_requires_the_matching_credit) ... ok
test_nonexistent_citation_is_rejected (test_guardrails.EvidenceBoundaries.test_nonexistent_citation_is_rejected) ... ok
test_section_heading_and_paragraph_are_not_claim_titles (test_guardrails.EvidenceBoundaries.test_section_heading_and_paragraph_are_not_claim_titles) ... ok
test_signed_change_survives_slide_and_notes (test_guardrails.EvidenceBoundaries.test_signed_change_survives_slide_and_notes) ... ok
test_cultivar_code_cannot_inherit_a_yield_unit (test_guardrails.FactChecks.test_cultivar_code_cannot_inherit_a_yield_unit) ... ok
test_decimal_tail_and_partial_units_are_not_measurements (test_guardrails.FactChecks.test_decimal_tail_and_partial_units_are_not_measurements) ... ok
test_measurement_cannot_cross_treatments_in_one_paragraph (test_guardrails.FactChecks.test_measurement_cannot_cross_treatments_in_one_paragraph) ... ok
test_multiword_section_labels_do_not_state_findings (test_guardrails.FactChecks.test_multiword_section_labels_do_not_state_findings) ... ok
test_schematic_values_cannot_be_redrawn_as_observations (test_guardrails.FactChecks.test_schematic_values_cannot_be_redrawn_as_observations) ... ok
test_single_author_and_multi_study_credits (test_guardrails.FactChecks.test_single_author_and_multi_study_credits) ... ok
test_unrelated_current_source_cannot_reassign_a_literature_measurement (test_guardrails.FactChecks.test_unrelated_current_source_cannot_reassign_a_literature_measurement) ... ok
test_unsupported_unit_or_switched_sign_cannot_match_a_bare_number (test_guardrails.FactChecks.test_unsupported_unit_or_switched_sign_cannot_match_a_bare_number) ... ok
test_invalid_companions_do_not_block_valid_plots (test_intake.Intake.test_invalid_companions_do_not_block_valid_plots) ... ok
test_pdf_credits_rejoin_wrapped_words_without_flattening_scientific_symbols (test_intake.Intake.test_pdf_credits_rejoin_wrapped_words_without_flattening_scientific_symbols) ... ok
test_raw_tokens_keep_codes_precision_and_units (test_intake.Intake.test_raw_tokens_keep_codes_precision_and_units) ... ok
test_rotated_pdf_uses_actual_figure_bounds_and_caption (test_intake.Intake.test_rotated_pdf_uses_actual_figure_bounds_and_caption) ... ok
test_wrapped_pdf_citation_stays_on_its_original_page (test_intake.Intake.test_wrapped_pdf_citation_stays_on_its_original_page) ... ok
test_chart_cache_and_cell_link_are_audited_separately (test_native.NativeCropCharts.test_chart_cache_and_cell_link_are_audited_separately) ... ok
test_negative_labels_need_a_real_gutter_and_outer_category_text (test_native.NativeCropCharts.test_negative_labels_need_a_real_gutter_and_outer_category_text) ... ok
test_negative_positive_and_zero_yield_changes (test_native.NativeCropCharts.test_negative_positive_and_zero_yield_changes) ... ok
test_precision_loss_and_formula_categories_block_creation (test_native.NativeCropCharts.test_precision_loss_and_formula_categories_block_creation) ... ok
test_saved_color_pairs_and_border_tampering_are_measured (test_native.NativeCropCharts.test_saved_color_pairs_and_border_tampering_are_measured) ... ok
test_signed_workbook_edit_fails_even_with_unchanged_chart_cache (test_native.NativeCropCharts.test_signed_workbook_edit_fails_even_with_unchanged_chart_cache) ... ok
test_small_gas_exchange_rates_have_distinct_scientific_ticks (test_native.NativeCropCharts.test_small_gas_exchange_rates_have_distinct_scientific_ticks) ... ok
test_unfit_small_text_rolls_back_without_inserting_a_shape (test_native.NativeCropCharts.test_unfit_small_text_rolls_back_without_inserting_a_shape) ... ok
test_wcag_threshold_uses_unrounded_srgb_and_chart_label_fills (test_native.NativeCropCharts.test_wcag_threshold_uses_unrounded_srgb_and_chart_label_fills) ... ok
test_explicit_preview_folder_and_protected_public_readback (test_rehearsal_delivery.Publication.test_explicit_preview_folder_and_protected_public_readback) ... ok
test_factual_failure_reports_the_page_and_retains_the_last_deck (test_rehearsal_delivery.Publication.test_factual_failure_reports_the_page_and_retains_the_last_deck) ... ok
test_missing_case_identifier_reports_partial_without_fabrication (test_rehearsal_delivery.Publication.test_missing_case_identifier_reports_partial_without_fabrication) ... ok
test_named_contract_previews_are_hashed_and_reopened (test_rehearsal_delivery.Publication.test_named_contract_previews_are_hashed_and_reopened) ... ok
test_observations_and_recomputed_difference_have_identical_evidence_ledgers (test_rehearsal_delivery.Publication.test_observations_and_recomputed_difference_have_identical_evidence_ledgers) ... ok
test_severe_blank_export_keeps_the_prior_deck_and_repair_page (test_rehearsal_delivery.Publication.test_severe_blank_export_keeps_the_prior_deck_and_repair_page) ... ok
test_task_paths_and_repair_plan_survive_verified_publication (test_rehearsal_delivery.Publication.test_task_paths_and_repair_plan_survive_verified_publication) ... ok
test_unavailable_mandatory_previews_stay_partial_even_with_stale_files (test_rehearsal_delivery.Publication.test_unavailable_mandatory_previews_stay_partial_even_with_stale_files) ... ok
test_unverified_deck_cannot_be_finalized_as_a_standalone_receipt (test_rehearsal_delivery.Publication.test_unverified_deck_cannot_be_finalized_as_a_standalone_receipt) ... ok
test_bilingual_ngram_overlap_and_rate_bounds (test_rehearsal_delivery.Rehearsal.test_bilingual_ngram_overlap_and_rate_bounds) ... ok
test_generic_speaker_prompts_do_not_invent_story_coverage (test_rehearsal_delivery.Rehearsal.test_generic_speaker_prompts_do_not_invent_story_coverage) ... ok
test_render_defects_have_page_specific_actions (test_rehearsal_delivery.Rehearsal.test_render_defects_have_page_specific_actions) ... ok
test_absent_office_keeps_native_crop_delivery_complete (test_render_review.RenderGate.test_absent_office_keeps_native_crop_delivery_complete) ... ok
test_blank_candidate_restores_exact_source_or_keeps_prior_publication (test_render_review.RenderGate.test_blank_candidate_restores_exact_source_or_keeps_prior_publication) ... ok
test_office_command_and_real_pdf_ink_readback (test_render_review.RenderGate.test_office_command_and_real_pdf_ink_readback) ... ok
test_open_crop_release_publishes_and_authenticates_each_preview (test_render_review.RenderGate.test_open_crop_release_publishes_and_authenticates_each_preview)
The local Office simulator creates a real multipage PDF from the edited slide count. ... ok
test_optional_converter_absence_or_timeout_is_recorded (test_render_review.RenderGate.test_optional_converter_absence_or_timeout_is_recorded) ... ok
test_real_line_intersections_exclude_padding_and_same_ink (test_render_review.RenderGate.test_real_line_intersections_exclude_padding_and_same_ink) ... ok
test_saved_previews_cannot_authorize_different_slide_bytes (test_render_review.RenderGate.test_saved_previews_cannot_authorize_different_slide_bytes) ... ok
test_chart_plan_binds_both_series_and_stage_to_each_source (test_template_series.ComparativeSeries.test_chart_plan_binds_both_series_and_stage_to_each_source) ... ok
test_second_column_drift_independent_of_chart_cache (test_template_series.ComparativeSeries.test_second_column_drift_independent_of_chart_cache) ... ok
test_second_series_format_and_legend_tampering (test_template_series.ComparativeSeries.test_second_series_format_and_legend_tampering) ... ok
test_single_line_and_unsynchronized_or_unsafe_series (test_template_series.ComparativeSeries.test_single_line_and_unsynchronized_or_unsafe_series) ... ok
test_treatment_series_reopen_as_independent_workbook_columns (test_template_series.ComparativeSeries.test_treatment_series_reopen_as_independent_workbook_columns) ... ok
test_legacy_role_and_page_layout_selection_and_missing_slots (test_template_series.TemplateSafety.test_legacy_role_and_page_layout_selection_and_missing_slots) ... ok
test_master_bytes_slots_font_and_footer_are_preserved (test_template_series.TemplateSafety.test_master_bytes_slots_font_and_footer_are_preserved) ... ok
test_unusable_canvas_identifies_affected_page (test_template_series.TemplateSafety.test_unusable_canvas_identifies_affected_page) ... ok

----------------------------------------------------------------------
Ran 110 tests in 27.503s

OK
```

</details>

<details open>
<summary>python -B audit\compare_trial.py　退出码 0</summary>

```text
{
  "same_input": true,
  "slides": 5,
  "draft": {
    "wrong_physical_pages": 0,
    "wrong_citations": 0,
    "template_safe_pages": 0,
    "body_notes_overlap": [
      1.0,
      1.0,
      1.0,
      1.0
    ],
    "rework_pages": [
      2,
      3,
      4,
      5
    ],
    "rework_count": 4,
    "elapsed_seconds": 25.019,
    "rendered": true,
    "preview_count": 6,
    "minimum_contrast": 5.53242,
    "render_findings": [],
    "verified_derived": 0
  },
  "reviewed": {
    "wrong_physical_pages": 0,
    "wrong_citations": 0,
    "template_safe_pages": 5,
    "body_notes_overlap": [
      0.0269,
      0.0269,
      0.07,
      0.07
    ],
    "rework_pages": [],
    "rework_count": 0,
    "elapsed_seconds": 22.071,
    "rendered": true,
    "preview_count": 6,
    "minimum_contrast": 5.07467,
    "render_findings": [],
    "verified_derived": 1
  }
}
```

</details>
