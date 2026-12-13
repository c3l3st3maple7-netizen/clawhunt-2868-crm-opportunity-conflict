# 验收标准 1:1 对照（S2-CRM-038）

本单原文的三条 `acceptance_criteria` 与代码、测试逐一对应。测试全部跑在**真实 PostgreSQL 16.4**上（不是 SQLite，也不是 mock），命令与原始输出见 `docs/test-results.txt`。

## AC1 —「他人已有同企业同空间类型的开放商机时创建返回 409，details 含撞单商机 id（测试断言）」

原文要素拆成四个可验证事实：

| # | 事实 | 机制 | 测试（`tests/`） |
| --- | --- | --- | --- |
| 1-1 | 撞单判定 = 同企业 + 开放阶段 + 同 `space_type` + 未软删除 | `find_conflicts()` 四个条件，走部分索引 `ix_crm_opportunity_org_company_stage` | `test_duplicate_check.py::test_duplicate_check_lists_open_opportunity_of_same_company_and_space_type`、`::test_duplicate_check_ignores_a_different_space_type`、`::test_duplicate_check_ignores_closed_stages`、`::test_duplicate_check_skips_soft_deleted_records` |
| 1-2 | 新商机未填 `space_type` 时只比对企业 | `space_type IS NULL` 时去掉空间类型条件；空白字符串在 schema 层归一化为 `None` | `::test_duplicate_check_without_space_type_compares_the_company_only`、`test_qa_hardening.py::test_blank_space_type_in_the_check_compares_the_company_only` |
| 1-3 | 撞单且现有负责人不是当前用户 → 409，`details` 带撞单商机 id | `create_opportunity()` 过滤 `owner_user_id != 当前用户` 后抛 `DomainError(409, "CRM_OPPORTUNITY_CONFLICT", details={"conflicts": [...]})` | `test_create_intercept.py::test_create_is_refused_409_with_the_conflicting_id`（断言 `details.conflicts[0].id`、商机数不变）、`test_qa_hardening.py::test_blank_space_type_on_create_still_collides_on_the_company` |
| 1-4 | 不撞单/自己名下/已关闭阶段不拦 | 同阶段放行、自己名下放行、现有记录不在开放阶段放行 | `test_create_intercept.py::test_create_is_allowed_when_the_current_user_owns_the_conflict`、`::test_a_closed_stage_is_not_a_duplicate`、`::test_a_different_space_type_is_not_a_duplicate` |

补充（QA 轮追加）：
- 并发下仍然只留一条 —— `test_qa_hardening.py::test_concurrent_creates_leave_exactly_one_opportunity`（6 线程 → `201 × 1 + 409 × 5`）。
- 撞单以现存记录阶段为准，补录 `won` 不绕过 —— `::test_backfilling_a_closed_opportunity_still_hits_the_conflict`。
- 租户边界 —— `test_duplicate_check.py::test_duplicate_check_reads_only_the_calling_organisation`、`test_create_intercept.py::test_create_is_tenant_scoped`。

## AC2 —「有 force_create 权限且 force=true 时可创建并保存 force_reason；无权限时 force=true 返回 403（测试断言）」

| # | 事实 | 机制 | 测试 |
| --- | --- | --- | --- |
| 2-1 | 无 `crm.opportunity.force_create` 时 `force=true` → 403，且不落库 | `_validate_force()` 先查权限，`details.required_permission` 说明缺哪个码 | `test_create_intercept.py::test_force_without_the_permission_is_403_and_creates_nothing` |
| 2-2 | 有权限 + `force=true` → 201，`force_reason` 落库 | `crm_opportunity.force_reason`（本单迁移新增列） | `::test_force_with_permission_persists_the_reason`（读回数据库断言） |
| 2-3 | 理由 5–200 字边界 | trim 后按字符数判，`ck_crm_opportunity_force_reason_length` 在库层再兜一次 | `::test_force_with_a_short_reason_is_422`、`::test_force_with_a_201_character_reason_is_422`、`test_merge.py` 无；边界 5/200 通过见 `docs/qa-findings.md` 实测表 |
| 2-4 | 迁移真的包含这一列 | `migrations/versions/210a569a5922_*.py` 的 `create_table('crm_opportunity', ... force_reason ...)` + CHECK | `tests/test_migration.py::test_migration_round_trip`（up → check → down → up，断言 CHECK 含 200） |

## AC3 —「合并后被合并商机的互动与来源线索均指向主记录（测试断言）」

| # | 事实 | 机制 | 测试 |
| --- | --- | --- | --- |
| 3-1 | `crm_interaction.opportunity_id` 改指主记录 | 一条 `UPDATE ... WHERE opportunity_id IN duplicate_ids` | `test_merge.py::test_merge_repoints_interactions_and_leads_to_the_master`（逐行读回断言） |
| 3-2 | `crm_lead.converted_opportunity_id` 改指主记录 | 同上 | 同上 |
| 3-3 | 被合并记录 `merged_into_id` + 软删除，主记录不动 | `merged_into_id = master.id`、`deleted_at = now()` | `::test_merge_soft_deletes_duplicates_with_merged_into_id`、`test_qa_hardening.py::test_merge_accepts_five_duplicates_and_repoints_every_one` |
| 3-4 | 合并后撞单检查干净 | 被合并记录软删除后不进 `find_conflicts` | `::test_after_merge_the_duplicate_check_is_clean` |

## 本单其它明确要求（同样有测试）

| 要求 | 机制 | 测试 |
| --- | --- | --- |
| `POST /api/crm/opportunities/duplicate-check` 返回 `{id,name,stage,owner_user_id,updated_at}` | `ConflictOut` | `test_duplicate_check.py::test_duplicate_check_lists_open_opportunity...`（断言五个字段都在） |
| 合并入参 1–5 个 `duplicate_ids` | `MAX_MERGE_DUPLICATES = 5` | `test_merge.py::test_merge_accepts_at_most_five_duplicates`、`test_qa_hardening.py::test_merge_accepts_five_duplicates...` |
| 全部记录同企业、全部开放阶段，否则 409 | `CRM_MERGE_NOT_SAME_COMPANY` / `CRM_MERGE_NOT_OPEN` | `::test_merge_refuses_records_of_different_companies`、`::test_merge_refuses_a_closed_duplicate` |
| stage 取推进最远者并重算默认赢率 | `STAGE_ORDER` + `DEFAULT_WIN_PROBABILITY` | `::test_merge_takes_the_furthest_stage_and_its_default_win_rate` |
| 金额/档位/空间需求按 `field_choices`，未指定取主记录 | `MERGE_CHOICE_FIELDS` 白名单 | `::test_merge_applies_field_choices_and_keeps_the_master_otherwise`、`::test_unknown_field_choice_is_refused` |
| 已关联合同时 409 `CRM_MERGE_HAS_CONTRACT` | `crm_contract` 查询 | `::test_merge_refuses_a_record_with_a_contract` |
| 合并后 `record_change(action=merge)` | 桩 `app/changelog.py` | `::test_records_one_change_row_per_record_sharing_the_operation_id` |
| 权限码 `crm.opportunity.merge` | `require()` | `::test_merge_requires_its_permission_code` |
| 软删除 / 租户隔离 / 统一错误码 | `TenantMixin.deleted_at`、`DomainError` 信封 | `test_duplicate_check.py::test_duplicate_check_skips_soft_deleted_records`、`test_merge.py::test_merge_cannot_reach_another_organisations_record`、`test_qa_hardening.py::test_validation_errors_use_the_business_envelope` |
