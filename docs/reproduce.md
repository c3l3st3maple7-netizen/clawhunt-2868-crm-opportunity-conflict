# 复现指南（评审可自行验证，不必相信本仓库的任何自述）

三种验证层次，任选其一；都不需要任何账号、密钥或外部服务。

## 0. 环境

- Python 3.11 或 3.12
- PostgreSQL **16**（本单要求的版本；14/15 未验证，不使用任何扩展）
- 依赖：`python3 -m pip install -e '.[dev]'`（版本全部精确固定，见 `pyproject.toml`）

## 1. 一条命令跑完整门禁（本地有 PostgreSQL 二进制）

```sh
sh scripts/test.sh
```

脚本依次做：起独立集群（`PG_PORT`，默认 55805，目录在工作区外 `.pgc2868`，不碰系统库）
→ 清空 `public` schema → `alembic upgrade head` → `alembic check`
→ `ruff check --force-exclude app tests` → `mypy app tests` → `pytest`，退出时关库。
预期结尾：`All checks passed!` / `Success: no issues found in 15 source files` / `57 passed`。

## 2. 用已有数据库（CI 走这条）

```sh
export DATABASE_URL='postgresql+psycopg://user:pass@127.0.0.1:5432/your_db'
python3 -m alembic upgrade head
python3 -m alembic check
python3 -m ruff check --force-exclude app tests
python3 -m mypy app tests
python3 -m pytest -vv
```

`tests/test_migration.py` 会自己 `CREATE DATABASE` 一个临时库做 `up → check → down → up` 往返；
如果数据库角色没有建库权限，该用例会 `skip`（其它用例照常跑）。

## 3. 只用手工 curl 验证三条 AC（不需要跑测试）

```sh
export DATABASE_URL='postgresql+psycopg://user:pass@127.0.0.1:5432/your_db'
python3 -m alembic upgrade head
python3 -m uvicorn app.main:app --port 8080 &
ORG=11111111-1111-4111-8111-111111111111
H_A='-H X-User-Id:sales-a -H X-Org-Id:'$ORG
H_F='-H X-User-Id:sales-a -H X-Org-Id:'$ORG' -H X-Permissions:crm.opportunity.force_create,crm.opportunity.merge'
```

准备一家虚构企业与一条**别人名下**的开放商机（SQL，虚构数据）：

```sh
psql "$DATABASE_URL" -c "insert into crm_company(id,org_id,name) values ('aaaaaaaa-0000-4000-8000-000000000001','$ORG','虚构企业甲');"
psql "$DATABASE_URL" -c "insert into crm_opportunity(id,org_id,company_id,name,stage,space_type,owner_user_id,win_probability,expected_first_year_amount_fen)
values ('bbbbbbbb-0000-4000-8000-000000000001','$ORG','aaaaaaaa-0000-4000-8000-000000000001','现有商机','discovery','private_office','sales-b',10,0);"
```

AC1 — 撞单返回 409 且 details 带撞单商机 id：

```sh
curl -s $H_A -H 'Content-Type: application/json' -d '{"company_id":"aaaaaaaa-0000-4000-8000-000000000001","name":"新商机","space_type":"private_office"}' \
     http://127.0.0.1:8080/api/crm/opportunities | jq .
# -> 409 {"error":{"code":"CRM_OPPORTUNITY_CONFLICT","details":{"conflicts":[{"id":"bbbbbbbb-...","stage":"discovery","owner_user_id":"sales-b",...}]}}}

curl -s $H_A -H 'Content-Type: application/json' -d '{"company_id":"aaaaaaaa-0000-4000-8000-000000000001","space_type":"private_office"}' \
     http://127.0.0.1:8080/api/crm/opportunities/duplicate-check | jq '.count'   # -> 1
```

AC2 — 无权限 `force=true` 403；有权限 + 5–200 字理由 201 且理由落库：

```sh
curl -s $H_A -H 'Content-Type: application/json' -d '{"company_id":"aaaaaaaa-0000-4000-8000-000000000001","name":"强推","space_type":"private_office","force":true,"force_reason":"客户指定由我承接"}' \
     http://127.0.0.1:8080/api/crm/opportunities | jq .error.code      # -> CRM_FORCE_CREATE_FORBIDDEN

curl -s $H_F -H 'Content-Type: application/json' -d '{"company_id":"aaaaaaaa-0000-4000-8000-000000000001","name":"强推","space_type":"private_office","force":true,"force_reason":"客户指定由我承接"}' \
     http://127.0.0.1:8080/api/crm/opportunities | jq '.force_reason'   # -> "客户指定由我承接"
```

AC3 — 合并后互动与线索改指主记录：

```sh
psql "$DATABASE_URL" -c "insert into crm_opportunity(id,org_id,company_id,name,stage,space_type,owner_user_id,win_probability,expected_first_year_amount_fen)
values ('cccccccc-0000-4000-8000-000000000001','$ORG','aaaaaaaa-0000-4000-8000-000000000001','重复商机','proposal','private_office','sales-b',55,0);"
psql "$DATABASE_URL" -c "insert into crm_interaction(id,org_id,opportunity_id,type,occurred_at) values (gen_random_uuid(),'$ORG','cccccccc-0000-4000-8000-000000000001','meeting',now());"
psql "$DATABASE_URL" -c "insert into crm_lead(id,org_id,name,converted_opportunity_id) values (gen_random_uuid(),'$ORG','线索甲','cccccccc-0000-4000-8000-000000000001');"

curl -s $H_F -H 'Content-Type: application/json' -d '{"master_id":"bbbbbbbb-0000-4000-8000-000000000001","duplicate_ids":["cccccccc-0000-4000-8000-000000000001"],"confirm":true}' \
     http://127.0.0.1:8080/api/crm/opportunities/merge | jq '.repointed, .stage, .win_probability'
# -> {"interactions":1,"leads":1}  "proposal"  55

psql "$DATABASE_URL" -c "select opportunity_id from crm_interaction;"   # -> bbbbbbbb-...
psql "$DATABASE_URL" -c "select converted_opportunity_id from crm_lead;" # -> bbbbbbbb-...
psql "$DATABASE_URL" -c "select id, merged_into_id, deleted_at is not null as soft_deleted from crm_opportunity order by name;"
```

## 4. CI

`.github/workflows/ci.yml`：`ubuntu-latest` + `postgres:16` 服务容器，Python 3.11 / 3.12 双矩阵，
步骤与第 2 节完全一致（迁移 → `alembic check` → ruff → mypy → pytest）。
