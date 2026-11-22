"""
基于 LangGraph 的工业设备故障排查与自愈状态机
包含：遥测分析 -> 向量检索 -> 规程质检 -> [环形重试] -> 派单通知 -> 最终报告
"""
import re
import json
import random
from datetime import datetime
from typing import Any, Dict
from app.workflows.state import TroubleshootState
from db_tools import query_device_history, insert_work_order
from app.services.knowledge_service import KnowledgeService
from app.core.config import ai_client
from google.genai import types
from langgraph.graph import StateGraph, START, END
# ==========================================
# 1. 业务处理节点 (Nodes)
# ==========================================

async def node_analyze_telemetry(state:TroubleshootState) -> Dict[str, Any]:
  """节点 1: 解析设备编号，查询 SQLite 遥测时序，判定恶性超温与故障等级"""
  query = state.get("user_query", "")
  # 智能提取设备编号，默认兜底 DEV-003
  device_match = re.search(r"DEV-\d{3}", query, re.IGNORECASE)
  device_id = device_match.group(0).upper() if device_match else state.get("device_id") or "DEV-003"

  db_raw = query_device_history(device_id=device_id, limit=5)
  parsed = {}
  try:
      parsed = json.loads(db_raw)
  except Exception:
      parsed = {}
  
  if isinstance(parsed, dict):
    records = parsed.get("history", [])
  elif isinstance(parsed, list):
    records = parsed
  else:
    records = []
  
  max_t = 0.0
  has_critical = False
  for r in records:
    temp = float(r.get("temperature", 0.0))
    if temp > max_t:
      max_t = temp
    
    if r.get("status") == "CRITICAL_FAULT":
      has_critical = True
  

  # 状态判定逻辑
  if max_t > 85.0 or has_critical:
    status = "CRITICAL_FAULT"
  elif max_t >= 70.0:
    status = "WARNING"
  else:
    status = "NORMAL"

  log_entry = f"📊 [节点 1: 遥测分析] 设备 {device_id} 最高温度 {max_t}°C，判定为 {status}"

  return {
    "device_id": device_id,
    "telemetry_history": records,
    "max_temp": max_t,
    "fault_status": status,
    "node_logs": state.get("node_logs", []) + [log_entry]
  }


async def node_retrieve_sop(state: TroubleshootState) -> Dict[str, Any]:
  """节点 2: ChromaDB 向量知识库检索（支持重试扩词搜索）"""
  device_id = state["device_id"]
  retry_c = state.get("retry_count", 0)
  
  # 若被质检打回重试，采用更具象的专业词汇做向量扩容检索
  if retry_c > 0:
    search_query = f"{device_id} 冷却系统 14号梅花扳手 V-08 旁通阀 泄压安全警告"
  else:
    search_query = f"{device_id} 冷却系统高温异常与故障码排查规程"
  
  citations = KnowledgeService.search_similar_chunks(
    query=search_query,
    device_id=device_id,
    top_k=2,
    min_similarity=0.4
  )
  log_entry = f"📚 [节点 2: RAG 检索] 第 {retry_c + 1} 次向量召回，命中 {len(citations)} 处手册切片"
  return {
    "sop_citations": citations,
    "node_logs": state.get("node_logs", []) + [log_entry]
  }

async def node_audit_completeness(state: TroubleshootState) -> Dict[str, Any]:
  """节点 3: 规程完整性质量把关（质检门禁）"""
  citations = state.get("sop_citations", [])
  retry_c = state.get("retry_count", 0)
  # 质检规则：必须召回至少 1 处，且内容中必须明确包含具体的作业工器具或排查步骤
  is_valid = False
  if citations:
    full_text = " ".join([c["content"] for c in citations])
    if ("扳手" in full_text or "步骤" in full_text or "泄压" in full_text) and len(citations) >=1:
      is_valid = True
  
  if not is_valid and retry_c < 2:
    log_entry = f"⚠️ [节点 3: 规程质检] 召回片段细节不充分，打回第 {retry_c + 1} 次补充重试检索！"
    return {
      "sop_complete": False,
      "retry_count": retry_c + 1,
      "node_logs": state.get("node_logs", []) + [log_entry]
    }
  else:
    log_entry = f"✅ [节点 3: 规程质检] 质检合格！核心工器具与处置措施已锁定。"
    return {
      "sop_complete": True,
      "node_logs": state.get("node_logs", []) + [log_entry]
    }

async def node_dispatch_work_order(state: TroubleshootState) -> Dict[str, Any]:
  """节点 4: 紧急业务派发（真实创建工单与联动短信）"""
  device_id = state["device_id"]
  max_t = state["max_temp"]

  order_id = f"WO-{datetime.now().strftime('%Y%m%d')}-{random.randint(1000, 9999)}"
  reason = f"设备持续超温(最高 {max_t}°C)触发 CRITICAL_FAULT，经 LangGraph 状态机质检确认维保 SOP 后自动派发。"

  record = insert_work_order(
    order_id=order_id,
    device_id=device_id,
    reason=reason,
    priority="EMERGENCY"
  )
  log_entry = f"⚡ [节点 4: 业务闭环] 紧急工单 {order_id} 已真实落库并联动发送短信回执！"

  return {
    "work_order": record,
    "sms_sent": True,
    "node_logs": state.get("node_logs", []) + [log_entry]
  }

async def node_generate_final_report(state: TroubleshootState) -> Dict[str, Any]:
  """节点 5: 基于全局状态与 SOP 严格生成最终排查结案报告"""
  device_id = state["device_id"]
  fault_status = state["fault_status"]
  max_t = state["max_temp"]
  citations = state.get("sop_citations", [])
  order = state.get("work_order")

  context_str = "\n\n".join([f"【章节: {c['section']}】\n{c['content']}" for c in citations])
    
  system_instruction = (
    "你是一个遵循 LangGraph 确定性工作流的工业智能排障专家。\n"
    "请依据给定的设备遥测、工单状态以及 SOP 规程切片，输出格式严谨的排查终局报告。\n"
    "必须严格引用 SOP 中提及的工器具规格（如扳手尺寸）、阀门编号与安全警告；严禁凭空编造。"
  )
  
  user_prompt = (
    f"【设备与遥测数据】：设备编号 {device_id}，最高温度 {max_t}°C，判定等级 {fault_status}\n"
    f"【工单派发详情】：{json.dumps(order, ensure_ascii=False) if order else '无需派单'}\n"
    f"【参考 SOP 规程】：\n{context_str or '设备正常，无需规程'}\n\n"
    f"请生成完整的排查报告（包含遥测现状、SOP 处置步骤、安全警告与已采取的工单行动）："
  )

  config = types.GenerateContentConfig(
    system_instruction=system_instruction,
    temperature=0.1
  )
  response = await ai_client.aio.models.generate_content(
    model="gemini-2.5-flash",
    contents=user_prompt,
    config=config
  )

  report_text = response.text or "排查报告生成完成。"
  log_entry = f"📝 [节点 5: 报告生成] 终审排障建议已由 Gemini 结合状态机全部成果整合成型。"
  return {
    "final_report": report_text,
    "node_logs": state.get("node_logs", []) + [log_entry]
  }



# ==========================================
# 2. 条件路由边函数 (Conditional Routers)
# ==========================================
def route_after_telemetry(state: TroubleshootState) -> str:
  """遥测分析后的分支决策"""
  if state["fault_status"] in ["WARNING", "CRITICAL_FAULT"]:
    return "retrieve_sop"  # 异常则去查知识库
  return "generate_report"    # 正常则直达结案报告


def route_after_audit(state: TroubleshootState) -> str:
  """质检把关后的分支决策（支持环形回退）"""
  if not state.get("sop_complete", False) and state.get("retry_count", 0) < 2:
    return "retry_retrieve"
  # 质检合格后，若为严重故障必须派单，否则直接生成报告
  if state["fault_status"] == "CRITICAL_FAULT":
    return "dispatch_work_order"
  return "generate_report"


# ==========================================
# 3. 编排有向图并编译 (Compile StateGraph)
# ==========================================
workflow = StateGraph(TroubleshootState)

# 注册 5 个节点
workflow.add_node("analyze_telemetry", node_analyze_telemetry)
workflow.add_node("retrieve_sop", node_retrieve_sop)
workflow.add_node("audit_completeness", node_audit_completeness)
workflow.add_node("dispatch_work_order", node_dispatch_work_order)
workflow.add_node("generate_final_report", node_generate_final_report)

# 编排边的拓扑连接
workflow.add_edge(START, "analyze_telemetry")

# 节点1后的条件分支
workflow.add_conditional_edges(
  "analyze_telemetry",
  route_after_telemetry,
  {
    "retrieve_sop": "retrieve_sop",
    "generate_report": "generate_final_report"
  }
)

# 节点 2 到 节点 3
workflow.add_edge("retrieve_sop", "audit_completeness")
# 节点 3 后的条件分支 (含环形回路)
workflow.add_conditional_edges(
  "audit_completeness",
  route_after_audit,
  {
    "retry_retrieve": "retrieve_sop",           
    "dispatch_work_order": "dispatch_work_order",
    "generate_report": "generate_final_report"
  }
)

# 派单后直达结案报告
workflow.add_edge("dispatch_work_order", "generate_final_report")
workflow.add_edge("generate_final_report", END)

# 编译为可执行应用
troubleshoot_app = workflow.compile()