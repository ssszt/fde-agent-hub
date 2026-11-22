"""
工业排障工作流 - 强类型全局状态中枢 (AgentState)
"""

from typing import List, Dict, Any, Optional,TypedDict

class TroubleshootState(TypedDict):
  session_id: str                      # 关联的会话 ID
  user_query: str                      # 用户初始提问
  device_id: str                       # 目标设备编号 (如 DEV-003)
  telemetry_history: List[Dict[str, Any]] # 时序遥测记录
  max_temp: float                      #近期最高温度
  fault_status: str                    # 故障状态: "NORMAL" | "WARNING" | "CRITICAL_FAULT"
  sop_citations: List[Dict[str, Any]]  # ChromaDB 召回的规程切片
  sop_complete: bool                  # 质检验收结果: 是否包含工器具规格与安全警告
  retry_count: int                    # 质检重试计数器 (防死循环保护)
  work_order: Optional[Dict[str, Any]]# 派发的紧急工单详情
  sms_sent: bool                      # 短信发送回执状态
  final_report: str                   # 最终生成的排查报告
  node_logs: List[str]                # 记录工作流走过的节点轨迹 (可视化审计)