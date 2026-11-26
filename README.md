# 盒饭交接单系统

收货员在 `/docs` 开盒饭交接单：每箱登记**箱码**、**已有成品批号**和**箱内连续盒号的首尾**
（两端都计入）。开单只创建交接单与箱记录，不做任何签收。

- 可**整单签收**，也可**整箱签收**；
- 也可按「箱码 + 盒号」登记**单盒收下 / 退回**；
- 单盒有记录时按单盒算；否则该单或该箱已签收就算收下，其余算**未点**；
- 签收与退回都可在**登记的那一级**撤销（整单撤整单、整箱撤整箱、单盒撤单盒）；
- 重复登记同一结果只算一次，改登记另一结果则移到另一类；
- 整单签收后仍可登记箱签收和单盒结果（单盒结果优先于签收）；
- 单和箱都能查**收下 / 退回 / 未点**的盒数。

## 计数规则（精确到盒）

对每个盒号，生效结果按以下优先级唯一确定：

1. 有单盒记录 → 按记录（`received` / `returned`），与单、箱是否签收无关；
2. 无单盒记录，但**箱已签收或整单已签收** → `received`；
3. 否则 → `unmarked`（未点）。

因此任一层级都满足 `received + returned + unmarked = meal_total`。

## 计数不随规模增长

签收、退回、撤销与数量查询只读写**本级及上级**的少量行：

| 操作 | 读取/写入 |
| --- | --- |
| 整单签收 / 撤销 / 查整单数量 | 交接单 1 行 |
| 整箱签收 / 撤销 / 查整箱数量 | 箱 1 行 + 交接单 1 行 |
| 单盒收下 / 退回 / 撤销 / 查单盒 | 单盒 1 行 + 箱 1 行 + 交接单 1 行 |

箱与交接单上维护聚合计数（`explicit_received`、`explicit_returned`、
`signed_boxes_unrecorded`），登记单盒结果时在同一事务里增量维护，**不扫描**其他箱或盒。
`GET /handovers/{no}/check` 是诊断接口，会全量核对计数与明细（不用于常见路径）。

## 并发与持久化

- 所有写操作在 SQLite 的 `BEGIN IMMEDIATE` 串行事务中执行：明细行与上级计数**一同提交**，
  并发操作不会出现「明细写了、计数没加」的中间态；同一盒号重复登记由唯一约束兜底。
- WAL + `synchronous=FULL`：提交后的结果在进程重启后仍可查到最后一次提交的状态。
- 测试覆盖：200 个并发单盒操作后核对精确计数、整单/整箱/单盒混合并发、以及杀进程重启后
  数量与单盒结果保持一致。

## 启动（Docker Compose）

```bash
docker compose up --build
# API:  http://localhost:8000
# 文档: http://localhost:8000/docs   （可直接开单、签收、登记与撤销）
```

SQLite 数据文件位于卷 `handover_data` 内的 `/data/handover.db`。

### 本地开发（无 Docker）

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pip install pytest httpx
DB_PATH=./dev.db uvicorn app.main:app --reload
pytest -q
```

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/handovers` | 开单：交接单号 + 每箱（箱码、成品批号、盒号首尾） |
| GET  | `/handovers` | 交接单列表及汇总数量 |
| GET  | `/handovers/{no}` | 单详情：全部箱与各自数量 |
| POST | `/handovers/{no}/sign` | 整单签收（重复签收只算一次） |
| POST | `/handovers/{no}/undo-sign` | 撤销整单签收 |
| GET  | `/handovers/{no}/counts` | 整单收下/退回/未点 |
| POST | `/handovers/{no}/boxes/{box}/sign` | 整箱签收 |
| POST | `/handovers/{no}/boxes/{box}/undo-sign` | 撤销整箱签收 |
| GET  | `/handovers/{no}/boxes/{box}/counts` | 整箱收下/退回/未点 |
| POST | `/handovers/{no}/boxes/{box}/meals/{box_no}/receive` | 单盒收下 |
| POST | `/handovers/{no}/boxes/{box}/meals/{box_no}/return` | 单盒退回 |
| POST | `/handovers/{no}/boxes/{box}/meals/{box_no}/undo` | 撤销该盒的单盒记录 |
| GET  | `/handovers/{no}/boxes/{box}/meals/{box_no}` | 单盒生效结果（记录值 / 签收推断 / 未点） |
| GET  | `/handovers/{no}/check` | 诊断：核对计数与明细一致 |

### 示例

```bash
# 开单：B1 为 1..3 号盒，B2 为 4..6 号盒
curl -X POST localhost:8000/handovers -H 'Content-Type: application/json' -d '{
  "handover_no": "H-001",
  "boxes": [
    {"box_code":"B1","product_batch_no":"P-1","box_no_start":1,"box_no_end":3},
    {"box_code":"B2","product_batch_no":"P-2","box_no_start":4,"box_no_end":6}
  ]}'

# 整单签收 -> 6 盒全部算收下
curl -X POST localhost:8000/handovers/H-001/sign

# 逐盒复点：2 号盒实际退回，单盒记录优先于整单签收
curl -X POST localhost:8000/handovers/H-001/boxes/B1/meals/2/return
curl localhost:8000/handovers/H-001/counts     # received 5 / returned 1 / unmarked 0

# 撤销该单盒记录 -> 回到整单签收的推断结果
curl -X POST localhost:8000/handovers/H-001/boxes/B1/meals/2/undo

# 整箱签收后再整单签收、再撤销整单；箱签收保持不变
curl -X POST localhost:8000/handovers/H-001/boxes/B2/sign
curl -X POST localhost:8000/handovers/H-001/sign
curl -X POST localhost:8000/handovers/H-001/undo-sign
curl localhost:8000/handovers/H-001/boxes/B2/counts   # 仍为 3 盒收下
```

## 测试

```bash
pytest -q                         # 11 个 TestClient 端到端用例
pytest -q tests/test_live.py      # 4 个真实 uvicorn 进程用例：并发/重启持久化
scripts/smoke.sh                  # 对已启动服务的 HTTP 试跑（冒烟）
```

`tests/test_api.py` 覆盖开单校验、整单/整箱/单盒签收与撤销、单盒优先于签收、
重复登记只算一次、盒号越界、写失败整笔回滚，以及**访问语句数不随箱数增长**。
`tests/test_live.py` 另起真实 uvicorn 进程，覆盖 200 并发单盒操作后的精确计数、
整单/整箱/单盒混合并发的一致性，以及重启后读取最后提交结果。

## 目录结构

```
app/
  main.py        FastAPI 入口（/docs）
  routers.py     路由；写操作统一 BEGIN IMMEDIATE 事务
  service.py     开单、签收/退回/撤销、计数与自检
  models.py      ORM：handovers / boxes / meal_results
  schemas.py     请求/响应模型
  database.py    SQLite engine、WAL、会话
tests/           pytest 端到端与真实服务并发测试
scripts/smoke.sh 真实服务 HTTP 试跑
docker-compose.yml / Dockerfile
```
