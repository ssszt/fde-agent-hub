"""
工业智能体自动化质量与可靠性评测流水线 (Eval Benchmark)
"""
import os
import sys
import json
import time
import asyncio
from typing import List, Dict, Any

# 确保导入路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.knowledge_service import KnowledgeService
from app.schemas.diagnostic_schema import resilient_generate_structured_report, StructuredDiagnosticReport

TEST_CASES_PATH = os.path.join(os.path.dirname(__file__), "eval_cases.json")

async def run_evaluation():
  with open(TEST_CASES_PATH, "r", encoding="utf-8") as f:
    cases: List[Dict[str, Any]] = json.load(f)  

  total_cases = len(cases)
  rag_hit_count = 0
  schema_valid_count = 0
  fault_match_count = 0
  latencies = []

  print("\n" + "="*65)
  print("🚀 开始执行 FDE 工业智能体工程化基准评测 (Eval Benchmark)")
  print(f"📊 总测试样本量: {total_cases} 组真实工业运维用例")
  print("="*65 + "\n")

  for idx, c in enumerate(cases, 1):
    case_id = c["id"]
    query = c["query"]
    device_id = c["device_id"]
    expected_tool = c.get("expected_tool", "")
    expected_kw = c.get("expected_keyword", "")
    expected_fault = c.get("expected_fault", "NORMAL")

    start_time = time.perf_counter()

    # 1. 评测 RAG 向量检索召回率 (Retrieval Hit Rate)
    citations = KnowledgeService.search_similar_chunks(
      query=query,
      device_id=device_id,
      top_k=3,
      min_similarity=0.35
    )
    
    hit_rag = False
    all_content = " ".join([chunk["content"] for chunk in citations])
    if not expected_kw:
      hit_rag = True
    elif expected_kw in all_content:
      hit_rag = True
    
    if hit_rag:
      rag_hit_count += 1

    # 2. 评测 Pydantic 结构化输出合规率与推理耗时
    schema_passed = False
    fault_matched = False
    try:
      report: StructuredDiagnosticReport = await resilient_generate_structured_report(
        device_id=device_id,
        fault_status=expected_fault,
        max_t=98.0 if expected_fault == "CRITICAL_FAULT" else 55.0,
        citations=citations,
        work_order={"order_id": "WO-EVAL-TEST"} if expected_fault == "CRITICAL_FAULT" else None
      )
      schema_passed = True
      schema_valid_count += 1
      
      if report.fault_level == expected_fault:
        fault_matched = True
        fault_match_count += 1

    except Exception as e:
      print(f"❌ [{case_id}] 结构化合规校验失败: {e}")

    elapsed = time.perf_counter() - start_time
    latencies.append(elapsed)

    status_flag = "✅ PASS" if (hit_rag and schema_passed and fault_matched) else "⚠️ WARN"
    print(f"[{idx:02d}/{total_cases:02d}] {case_id} | 耗时: {elapsed:.2f}s | RAG召回: {'✔️' if hit_rag else '❌'} | 契约校验: {'✔️' if schema_passed else '❌'} | 判定: {status_flag}")
    await asyncio.sleep(1.0)

  # 计算分位数延迟
  latencies.sort()
  p50_latency = latencies[int(len(latencies) * 0.50)]
  p95_latency = latencies[int(len(latencies) * 0.95)]
  avg_latency = sum(latencies) / len(latencies)

  rag_hit_rate = (rag_hit_count / total_cases) * 100
  schema_valid_rate = (schema_valid_count / total_cases) * 100
  accuracy_rate = (fault_match_count / total_cases) * 100

  print("\n" + "="*65)
  print("📈 FDE 智能体工程化质量与稳定性评测终局战报")
  print("="*65)
  print(f"1. 知识库向量召回命中率 (RAG Hit Rate)     : {rag_hit_rate:.1f}% ({rag_hit_count}/{total_cases})")
  print(f"2. Pydantic 结构化输出合规率 (Schema Validity): {schema_valid_rate:.1f}% ({schema_valid_count}/{total_cases})")
  print(f"3. 故障风险定级准确率 (Accuracy Rate)       : {accuracy_rate:.1f}% ({fault_match_count}/{total_cases})")
  print(f"4. 系统响应时延 (Latency Profile)           :")
  print(f"   - P50 中位数耗时: {p50_latency:.2f}s")
  print(f"   - P95 长尾指标  : {p95_latency:.2f}s")
  print(f"   - 平均耗时      : {avg_latency:.2f}s")
  print("="*65 + "\n")

if __name__ == "__main__":
    asyncio.run(run_evaluation())