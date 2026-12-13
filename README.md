# 【S2-CRM-038】会员空间平台 · 商机撞单拦截与同企业重复商机合并

商机撞单的**判定—拦截—强制通过—合并**闭环：检查接口给出撞单清单，创建接口在撞单且归属他人时返回 `409 CRM_OPPORTUNITY_CONFLICT`，有 `crm.opportunity.force_create` 权限者可带 5–200 字理由强制创建；合并接口把一个主记录与 1–5 条重复记录并成一条，并把互动与线索改指向主记录，被合并记录写 `merged_into_id` 并软删除。

- 技术栈：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16（迁移不安装任何扩展）
- 交付：`app/`（接口、service、IAM 桩、变更历史桩）、`migrations/versions/`（本单迁移，含 `force_reason` 列）、`tests/`（**57 个用例**）、`docs/test-results.txt`（原始输出）、`docs/acceptance.md`（AC 1:1 对照）、`docs/qa-findings.md`（第三方对抗式 QA 记录与修复）、README（判定规则与对接点）

## 1. 一页结论

| 验收标准 | 实现位置 | 测试 |
| --- | --- | --- |
| AC1 他人已有同企业同空间类型的开放商机时创建返回 409，details 含撞单商机 id | `app/services/opportunities.py::find_conflicts` / `create_opportunity`；`crm_opportunity` 的开放阶段部分索引 | `test_create_is_refused_409_with_the_conflicting_id`、`test_duplicate_check_lists_open_opportunity_of_same_company_and_space_type`、`test_concurrent_creates_leave_exactly_one_opportunity` |
| AC2 有 `force_create` 权限且 `force=true` 可创建并保存 `force_reason`；无权限时 `force=true` 返回 403 | `_validate_force`；`crm_opportunity.force_reason` 列 + `ck_crm_opportunity_force_reason_length`（5–200） | `test_force_with_permission_persists_the_reason`、`test_force_without_the_permission_is_403_and_creates_nothing`、`test_force_with_a_short_reason_is_422` |
| AC3 合并后被合并商机的互动与来源线索均指向主记录 | `merge_opportunities` 的两条 `UPDATE`（`crm_interaction.opportunity_id`、`crm_lead.converted_opportunity_id`） | `test_merge_repoints_interactions_and_leads_to_the_master`、`test_merge_accepts_five_duplicates_and_repoints_every_one` |

实测（PostgreSQL 16.4，TCP + SCRAM-SHA-256，本单独立集群 127.0.0.1:55805，空库起迁移）：

```
postgres: PostgreSQL 16.4 on x86_64-pc-linux-gnu ...
Running upgrade  -> 210a569a5922, opportunity duplicate and merge schema
No new upgrade operations detected.            # alembic check
All checks passed!                             # ruff
Success: no issues found in 15 source files    # mypy
57 passed in 77.29s                           # pytest（含 alembic up/down 往返）
```

原始输出见 [`docs/test-results.txt`](docs/test-results.txt)；CI 用 PostgreSQL 16 服务容器跑同一条命令链（`.github/workflows/ci.yml`，Python 3.11 与 3.12 双矩阵）。

## 2. 判定规则（逐条落到代码）

| 规则（本单原文） | 实现 |
| --- | --- |
| 同一企业已有开放阶段（discovery / site_visit / proposal / negotiation）商机且 `space_type` 相同即撞单 | `find_conflicts`：`org_id` + `company_id` + `stage IN (4 个开放阶段)` + `deleted_at IS NULL` + `space_type = 入参` |
| 新商机未填 `space_type` 时只比对企业 | `space_type IS NULL` → 条件里去掉 `space_type` 比较；**空白字符串与纯空格在入口即归一化为 NULL**（`app/schemas.py::_blank_to_none`），表单传 `""` 也会按“未填”处理 |
| 现有商机负责人不是当前用户时拦截 | 冲突集合中存在 `owner_user_id != X-User-Id` 的记录即 409（`owner_user_id IS NULL` 同样视为“不是当前用户”） |
| 撞单以**现有记录**的阶段为准 | 补录 `won` / `lost` 的新商机同样撞单（不会因为新记录已关闭就绕过拦截）——见 `test_backfilling_a_closed_opportunity_still_hits_the_conflict` |
| `force=true` 需 `crm.opportunity.force_create`，`force_reason` 5–200 字 | 先判权限（403），再判长度（422，`details` 返回 `min_length`/`max_length`/`actual_length`；先 trim 再计数，与 DB 的 `char_length` 一致） |
| 合并：同一企业、全部开放阶段，否则 409 | `CRM_MERGE_NOT_SAME_COMPANY` / `CRM_MERGE_NOT_OPEN`（`details` 列出违规 id） |
| 任一被合并商机已关联合同时 409 `CRM_MERGE_HAS_CONTRACT` | `crm_contract` 软删除外的行按 `opportunity_id IN (...)` 查；主记录有关联合同也拒绝（金额会被改写，不能带着已生效合同做合并） |
| `stage` 取推进最远者并按该阶段重算默认赢率 | `STAGE_ORDER` 序数比较；`DEFAULT_WIN_PROBABILITY[stage]` 覆盖主记录旧值 |
| 金额、档位、空间需求按 `field_choices`，未指定取主记录值 | `MERGE_CHOICE_FIELDS` 白名单（`expected_first_year_amount_fen` / `membership_tier` / `space_type` / `seats_needed` / `area_sqm`），未知字段 422；文本 trim 后 1–32 字，整数限 0–int4/int8 上限；`null` 只能用于可空列（金额为 `null` 返回 422 而不是去撞 NOT NULL） |
| 被合并记录写 `merged_into_id` 并软删除 | `merged_into_id = master.id`，`deleted_at = now()`，不物理删除，业务字段原值保留 |
| 合并后调用 `record_change(action=merge)` | 每条参与记录一行，共用同一个 `operation_id`（`app/changelog.py` 桩） |

## 3. 接口

```text
POST /api/crm/opportunities/duplicate-check
     {"company_id": "...", "space_type": "private_office"}
  -> {"company_id","space_type","conflicts":[{"id","name","stage","owner_user_id","updated_at"}],"count"}

POST /api/crm/opportunities           201
     {"company_id","name","stage","space_type","owner_user_id",...,"force","force_reason"}
  -> 商机对象（含 force_reason）

POST /api/crm/opportunities/merge
     {"master_id","duplicate_ids":[1..5],"field_choices":{...},"confirm":true}
  -> {"master","merged_ids","stage","win_probability","operation_id","repointed":{"interactions","leads"}}

GET  /api/crm/opportunities/{id}
```

**错误统一信封**：无论业务拒绝还是请求体校验失败，422/409/403/404 都是
`{"error": {"code", "message", "details"}}`；schema 校验失败也走同一信封（`code = VALIDATION_ERROR`，
`details.errors[] = {field, message, type}`），客户端只需一条错误处理路径。

| code | HTTP | 含义 |
| --- | --- | --- |
| `UNAUTHENTICATED` | 401 | 缺 `X-User-Id` |
| `ORG_REQUIRED` / `ORG_INVALID` | 400 | 缺 `X-Org-Id` / 不是 UUID |
| `VALIDATION_ERROR` | 422 | 请求体不符合 schema（含类型、长度、数值上限、空白名称） |
| `CRM_COMPANY_NOT_FOUND` | 404 | 公司不存在或不属于本租户 |
| `CRM_OPPORTUNITY_NOT_FOUND` | 404 | 商机不存在、已软删除或跨租户 |
| `CRM_OPPORTUNITY_CONFLICT` | 409 | 撞单且现有负责人不是当前用户（`details.conflicts` 列出撞单商机） |
| `CRM_FORCE_CREATE_FORBIDDEN` | 403 | `force=true` 但缺 `crm.opportunity.force_create` |
| `CRM_FORCE_REASON_INVALID` | 422 | 强制理由不是 5–200 字 |
| `CRM_FORCE_REASON_WITHOUT_FORCE` | 422 | 给了 `force_reason` 却没给 `force=true` |
| `PERMISSION_DENIED` | 403 | 缺 `crm.opportunity.merge`（`details.required_permission`） |
| `CRM_MERGE_CONFIRM_REQUIRED` | 422 | 未带 `confirm=true` |
| `CRM_MERGE_DUPLICATE_COUNT_INVALID` | 422 | `duplicate_ids` 不是 1–5 条 |
| `CRM_MERGE_DUPLICATE_IDS_INVALID` | 422 | `duplicate_ids` 内有重复 |
| `CRM_MERGE_MASTER_IN_DUPLICATES` | 422 | 主记录同时出现在被合并列表 |
| `CRM_MERGE_FIELD_CHOICES_INVALID` | 422 | 字段白名单、类型、长度或数值范围不符 |
| `CRM_MERGE_NOT_SAME_COMPANY` | 409 | 记录不属于同一企业 |
| `CRM_MERGE_NOT_OPEN` | 409 | 记录不在开放阶段 |
| `CRM_MERGE_HAS_CONTRACT` | 409 | 参与合并的商机已关联合同 |

## 4. 关键取舍

1. **撞单判定用索引而不是全表扫描**：`ix_crm_opportunity_org_company_stage` 是带 `WHERE deleted_at IS NULL` 的部分索引，命中 `(org_id, company_id, stage)`，在 100 家会员企业的数据量下走 Index Scan；软删除行不进索引，检查接口不会因为历史重复单越多越慢。
2. **强制创建留痕在商机表，而不是日志表**：`force_reason` 是本单新增列（迁移含 `char_length BETWEEN 5 AND 200` 的 CHECK）。日志表由企业变更历史工单提供、本单只有桩，若把唯一凭证放在桩里，工单未合入时理由就丢了。
3. **合并先锁后算，锁序固定**：`SELECT ... FOR UPDATE ORDER BY id`，两笔合并同一对商机时排队而不是互相死锁；`confirm=true` 是硬性前置（软删除不可逆），未带返回 422 而不是默认执行。
4. **检查与创建之间不能有窗口**：撞单规则横跨多行（同企业同空间类型的开放商机），数据库唯一索引表达不了，两个销售同时点保存时会双双读到“无冲突”。创建路径在冲突查询前取 `pg_advisory_xact_lock(org_id, company_id)`（键由 `blake2b` 生成固定 64 位整数），把“查重—插入”做成公司级原子操作；第二个请求等锁后重读得到 409。锁随 commit/rollback 释放，被拒绝的请求不会占住公司。实测 6 线程并发创建：`201 × 1 + 409 × 5`，活动商机 1 条。
5. **不改写被合并记录的业务字段**：只写 `merged_into_id` + `deleted_at`，保留原值，验收方能逐字段核对“并进来的是什么”。
6. **`field_choices` 白名单**：`stage`、`win_probability` 由流程推导，不接受调用方指定——否则“取推进最远者”的规则可被一次合并绕过。
7. **所有越界值在入口变 422**：`seats_needed` / `area_sqm` 限 int4，金额限 int8，名称去空白后不得为空。这轮 QA 里这些值原本会直冲数据库、以 500 结束（见 `docs/qa-findings.md`）。

## 5. 运行与复现

```sh
# 依赖已在镜像内；独立环境用
python3 -m pip install -e '.[dev]'

export DATABASE_URL='postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55805/qa_2868'
sh scripts/pg_start.sh          # PostgreSQL 16.4，TCP + SCRAM（模板复制，仅系统库）
python3 -m alembic upgrade head # 5 张表
python3 -m alembic check        # No new upgrade operations detected.
python3 -m pytest -vv           # 57 passed
sh scripts/pg_stop.sh           # 结束前确认 postmaster.pid 已消失

sh scripts/test.sh              # 一条命令：起库 → 空库迁移 → ruff → mypy → pytest
```

CI（GitHub Actions，无需本地 PostgreSQL）：

```sh
python -m pip install -e '.[dev]'
python -m alembic upgrade head && python -m alembic check
python -m ruff check --force-exclude app tests
python -m mypy app tests
python -m pytest
```

环境变量：

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55805/qa_2868` | 被测库；`scripts/test.sh` 会重置其 `public` schema，因此只对 QA 库生效（别的库需 `ALLOW_SCHEMA_RESET=1`） |
| `PG_BIN` | `pg_config --bindir`，找不到则试常见安装路径 | PostgreSQL **16** 服务端二进制目录；找不到 16 会直接报错（本单锁定 16） |
| `PG_PORT` / `PG_BASE` | `55805` / `./.pgdata/pg16` | 本地临时集群的端口与目录（`initdb` 新建，不碰系统库） |
| `PG_TEMPLATE` | 空 | 可选：给一个已存在的集群目录做拷贝模板，跳过 `initdb` |
| `X-User-Id` / `X-Org-Id` / `X-Permissions` | — | IAM 桩的调用方身份与权限码载体，见下节 |

## 6. 对接点（工单未合并时的桩）

| 依赖工单 | 桩位置 | 替换方式 |
| --- | --- | --- |
| S2-IAM（身份、角色与数据范围） | `app/iam.py::principal_from_headers` | 换成 IAM 客户端解析令牌，返回同一个 `Principal`；`require()` 与全部端点无需改动 |
| 企业变更历史（`crm_change_log` / `record_change`） | `app/changelog.py::record_change` | 签名保持 `record_change(session, object_type, object_id, action, before, after, actor, reason=None, operation_id=None)`；把函数体换成写 `crm_change_log`，调用方不变 |

`X-Permissions` 是本单的权限载体（逗号分隔），权限码：`crm.opportunity.force_create`、`crm.opportunity.merge`；缺失即 403 `PERMISSION_DENIED` 并在 `details.required_permission` 说明缺哪个。

## 7. 数据与安全

- 只用虚构企业、虚构用户 id（`sales-a`/`sales-b`）与虚构合同号，仓库内无真实个人信息或企业信息，交付物不含客户名称。
- 所有查询以 `X-Org-Id` 收口：路径/请求体里的 id 只在同一租户内命中，跨租户一律 404，不泄露“存在但无权”。
- 不引入任何向境外发送数据的第三方 SDK；依赖只有 FastAPI / SQLAlchemy / psycopg / Alembic。
- 异常不返回 SQL、DSN 或堆栈；配置只从环境变量读取，仓库内无凭据。

## 8. 已知限制与范围外

- 合并是一次性操作，不提供“撤销合并”；被合并记录只软删除并留 `merged_into_id`，恢复需另一张工单的能力。
- 同一企业不同空间类型的开放商机不会互相撞单（按本单规则），因此合并接口允许并入不同 `space_type` 的记录，由 `field_choices.space_type` 决定主记录最终值。
- 撞单锁是**单数据库内**的 advisory lock；若未来按租户分库，锁的作用域自然随库缩小，语义不变。
- 本单不实现商机阶段推进、赢率手工调整、合同创建；`crm_contract` 只用于合并前的“已有关联合同”判定。
