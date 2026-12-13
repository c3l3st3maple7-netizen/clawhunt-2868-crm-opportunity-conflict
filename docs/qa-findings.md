# 第三方对抗式 QA 记录（本单自测之外的独立一轮）

测试环境：独立 PostgreSQL 16.4 集群（`127.0.0.1:55805`，TCP + SCRAM-SHA-256，集群目录在工作区外），Python 3.12.16。
基线：`ruff` / `mypy` / `alembic check` 全绿、`pytest` 37 passed（第一轮自测结论）。
本轮不改业务规则，只找“会让验收方拿到 500、或被规则绕过”的缺陷；发现 8 项，全部修复并补了回归测试（现 57 passed）。

| # | 缺陷 | 触发方式（修复前实测） | 影响 | 修复 | 回归测试 |
| --- | --- | --- | --- | --- | --- |
| D1 | `field_choices` 里 `expected_first_year_amount_fen: null` 直冲 NOT NULL 列 | merge → `500 Internal Server Error` | 合并事务以 IntegrityError 结束，客户端看不到原因 | `_choice_int(..., nullable=False)` 返回 422 `CRM_MERGE_FIELD_CHOICES_INVALID` | `test_qa_hardening.py::test_merge_refuses_a_null_amount_choice` |
| D2 | `seats_needed` / `area_sqm` 无上限，超出 int4 即 500 | create `seats_needed=10**12` → 500 | DB 错误以 500 暴露 | schema 加 `le=2_147_483_647` → 422 `VALIDATION_ERROR` | `::test_create_seats_above_int4_is_a_422_not_a_500` |
| D3 | 同一缺失在 merge `field_choices` 上 | merge `{"seats_needed":10**12}` → 500 | 同上 | `_choice_int(..., maximum=INT4_MAX)` | `::test_merge_choices_above_int4_are_a_422_not_a_500` |
| D4 | 空字符串 `space_type: ""` 被当成“另一种空间类型” | `space_type=""` 建单 201 并存 `""`；已有 `private_office` 开放商机时 duplicate-check 返回 0 条 | “未填 space_type 时只比对企业”被前端空串废掉 | `app/schemas.py::_blank_to_none`（`mode="before"`）在入口归一化为 `None` | `::test_blank_space_type_on_create_still_collides_on_the_company`、`::test_blank_space_type_is_stored_as_null`、`::test_blank_space_type_in_the_check_compares_the_company_only` |
| D5 | 纯空格 `name: "   "` 也能建单 | create → 201，name 为三个空格 | 列表里无法分辨的记录 | name 先 trim，空串 422 | `::test_whitespace_only_name_is_refused`、`::test_name_is_stored_without_surrounding_spaces` |
| D6 | **并发创建时撞单拦截失效** | 同一公司 6 线程同时 create → `201 × 6`、活动商机 6 条 | 撞单拦截的核心目的（两个销售同时保存）失败 | 创建路径先取 `pg_advisory_xact_lock(org_id, company_id)`，把“查重—插入”变成公司级原子操作 | `::test_concurrent_creates_leave_exactly_one_opportunity`（`201 × 1 + 409 × 5`，活动 1 条） |
| D7 | 422 两种形态：schema 用 `{"detail":[...]}`，业务用 `{"error":{...}}` | `name` 256 字 → `{"detail": ...}` | 集成方要按状态码分支解析两种结构 | `RequestValidationError` handler 统一为 `VALIDATION_ERROR` + `details.errors[]` | `::test_validation_errors_use_the_business_envelope`、`::test_a_malformed_identifier_uses_the_business_envelope` |
| D8 | 金额超出 int8 → 500 | create `expected_first_year_amount_fen=10**25` → 500 | 同 D2 系列 | `le=INT8_MAX` / `_choice_int(..., INT8_MAX)` | `::test_create_amount_above_int8_is_a_422_not_a_500`、`::test_merge_amount_choice_at_the_int8_bound_is_accepted` |

另外三处按“单子原文”收紧或对齐（不是崩溃，是语义）：

| # | 问题 | 处理 | 测试 |
| --- | --- | --- | --- |
| S1 | 撞单规则里“开放阶段”描述的是**现有**商机，代码却按新商机的阶段放行（新记录写 `won`/`lost` 就能绕过拦截） | 去掉新记录阶段条件 | `::test_backfilling_a_closed_opportunity_still_hits_the_conflict`、`::test_a_company_without_open_records_accepts_a_closed_record` |
| S2 | 空白 `owner_user_id` / `membership_tier` 会被存成空白字符串 | 一并归一化为 `NULL`（`owner` 回落到当前用户） | `::test_blank_owner_falls_back_to_the_caller` |
| S3 | `field_choices` 文本值未 trim，`" coworking "` 与 `"coworking"` 不同 | 文本 choice 先 trim 再判 1–32 字 | `::test_merge_choices_are_trimmed_before_they_are_stored` |

## 类型/尺寸模糊测试（修复后）

对三个端点喂 `None / "" / 空格 / 300 字 / -1 / 0 / 2^31-1 / 2^31 / 2^63 / 10^25 / true / 1.5 / [] / {} / 非法日期 / 非法 UUID` 等
567 组组合（每个 merge 用例独立造一对主/重复记录，避免前一次成功影响后一次）：

```
cases: 567   status histogram: {200: 26, 201: 2, 409: 46, 422: 493}   500s: 0
```

`200` 只出现在“对可空字段传 null 清空”的合法用例，`409` 是撞单/合并冲突路径，其余全部 422 且带稳定 code。

## 修复后确认无问题的点（不需要改）

- 同一对商机并发合并：一方 200、另一方 404，`FOR UPDATE ... ORDER BY id` 无死锁。
- `force_reason` 边界：5 字 / 200 字通过，201 字 422，`"   abc   "` trim 后 3 字 422。
- 跨企业合并 409 `CRM_MERGE_NOT_SAME_COMPANY`；跨租户 404；主记录带合同 409。
- 合并已软删除的重复记录 → 404；`duplicate_ids` 0 条 / 6 条 → 422；大小写 UUID 均可。
- `field_choices` 注入 `stage` / `win_probability` → 422。
