#!/usr/bin/env bash
# 对已启动的服务做完整交接流程试跑：开单 -> 整单签收 -> 逐盒复点 -> 撤销 -> 并发退回。
set -euo pipefail
B=${B:-http://127.0.0.1:8000}
NO=${NO:-H-SMOKE-$$}
j() { python3 -m json.tool --no-ensure-ascii 2>/dev/null || cat; }

echo "== 1. 开单 $NO：B1=1..3，B2=4..6 =="
curl -sf -X POST "$B/handovers" -H 'Content-Type: application/json' -d "{
  \"handover_no\": \"$NO\",
  \"boxes\": [
    {\"box_code\":\"B1\",\"product_batch_no\":\"P-1\",\"box_no_start\":1,\"box_no_end\":3},
    {\"box_code\":\"B2\",\"product_batch_no\":\"P-2\",\"box_no_start\":4,\"box_no_end\":6}
  ]}" | j

echo '== 2. 整单签收 =='
curl -sf -X POST "$B/handovers/$NO/sign" | j

echo '== 3. 逐盒复点：2 号盒退回（单盒优先）=='
curl -sf -X POST "$B/handovers/$NO/boxes/B1/meals/2/return" | j

echo '== 4. 查询单/箱数量 =='
curl -sf "$B/handovers/$NO/counts" | j
curl -sf "$B/handovers/$NO/boxes/B1/counts" | j

echo '== 5. 撤销该单盒记录，回到整单签收推断 =='
curl -sf -X POST "$B/handovers/$NO/boxes/B1/meals/2/undo" | j

echo '== 6. 撤销整单签收，再整箱签收 B2 =='
curl -sf -X POST "$B/handovers/$NO/undo-sign" | j
curl -sf -X POST "$B/handovers/$NO/boxes/B2/sign" | j

echo '== 7. 并发退回 B1 的 1/2/3 号盒 =='
for n in 1 2 3; do
  curl -sf -X POST "$B/handovers/$NO/boxes/B1/meals/$n/return" >/dev/null &
done
wait
curl -sf "$B/handovers/$NO/counts" | j
curl -sf "$B/handovers/$NO/check" | j
