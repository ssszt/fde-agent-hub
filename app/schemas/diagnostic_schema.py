"""
工业排障强类型结构化输出契约 (Structured Outputs)
结合 Tenacity 指数退避重试与 asyncio 超时控制
"""
import asyncio
from pydantic import BaseModel, Field
from typing import List, Optional, Any, Literal, Dict
from google.genai import types
from app.core.config import ai_client
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
# ==========================================
# 1. 结构化报告 Pydantic 强类型模型
# ==========================================
class ToolChecklistItem(BaseModel):
  tool_name: str = Field(..., description="工器具或仪器规格名称，例如 '14号梅花扳手' 或 '数显绝缘万用表'")
  purpose: str = Field(..., description="该工器具的具体检修用途")
  mandatory: bool = Field(default=True, description="是否为必须携带的必备工具")

class SafetyWarningItem(BaseModel):
  level: Literal["CRITICAL", "HIGH", "CAUTION"] = Field(..., description="安全警告风险级别")
  content: str = Field(..., description="必须严格遵守的安全规范与操作红线")

class ActionStepItem(BaseModel):
  step_number: int = Field(..., description="步骤次序编号")
  title: str = Field(..., description="操作简述")
  instruction: str = Field(..., description="现场工程师执行细节")
  target_component: Optional[str] = Field(None, description="涉及的具体零部件或阀门编号，如 'V-08', 'P-102'")

class StructuredDiagnosticReport(BaseModel):
  report_id: str = Field(..., description="报告唯一编号")
  device_id: str = Field(..., description="受检工业设备编号")
  fault_level: Literal["NORMAL", "WARNING", "CRITICAL_FAULT"] = Field(..., description="故障风险等级")
  root_cause_analysis: str = Field(..., description="根本原因专业分析")
  tools_checklist: List[ToolChecklistItem] = Field(default_factory=list, description="现场工程师必备工器具核对清单")
  action_steps: List[ActionStepItem] = Field(default_factory=list, description="标准化排查作业步骤")
  safety_warnings: List[SafetyWarningItem] = Field(default_factory=list, description="严苛安全防护与警告事项")
  work_order_id: Optional[str] = Field(None, description="关联的紧急维修工单编号")
  requires_immediate_shutdown: bool = Field(..., description="是否必须立即停机检修")

# ==========================================
# 2. 韧性防御调用器：主备模型降级链 + Tenacity 瞬时重试 + 25 秒超时熔断
# ==========================================

# 优先使用高配额轻量模型，遇到 429/503/404 时按顺序平滑降级
MODEL_FALLBACK_CHAIN: List[str] = [
  "gemini-3.5-flash-lite",
  "gemini-3.1-flash-lite",
  "gemini-2.5-flash-lite",
  "gemini-3.7-flash",
  "gemini-3.6-flash",
  "gemini-3.5-flash",
  "gemini-2.5-flash",
]
_UNAVAILABLE_MODELS: set[str] = set()


@retry(
  stop=stop_after_attempt(2),
  wait=wait_exponential(multiplier=1, min=1, max=3),
  retry=retry_if_exception_type((asyncio.TimeoutError, ConnectionError)),
  reraise=True
)
async def _invoke_structured_model(
  model_name: str,
  user_prompt: str,
  config: types.GenerateContentConfig
) -> StructuredDiagnosticReport:
  """单模型受控调用：仅对超时与网络抖动做短退避重试，避免放大 429 配额消耗"""
  response = await asyncio.wait_for(
    ai_client.aio.models.generate_content(
      model=model_name,
      contents=user_prompt,
      config=config
    ),
    timeout=25.0
  )
  return StructuredDiagnosticReport.model_validate_json(response.text)


async def resilient_generate_structured_report(
  device_id: str,
  fault_status: str,
  max_t: float,
  citations: List[Dict[str, Any]],
  work_order: Optional[Dict[str, Any]]
) -> StructuredDiagnosticReport:
  """
  高可用结构化大模型推理：
  1. 利用 Gemini 原生 response_schema 强制约束 100% 符合 Pydantic 规范的 JSON 输出；
  2. 设置 25 秒 asyncio.wait_for 超时熔断，防范云端排队假死；
  3. Tenacity 仅重试瞬时超时/连接错误；遇到 429/503/404 立即切换备选模型降级。
  """
  context_str = "\n\n".join([f"【章节：{c['section']}】\n {c['content']}" for c in citations])
  system_instruction = (
    "你是一个遵循严苛工程标准的工业设备智能排障专家。\n"
    "你必须严格基于给定的设备数据与【参考 SOP 规程切片】，生成结构化的诊断报告。\n"
    "回答必须精确列出扳手工具规格、阀门仪表编号以及安全防护要求；严禁凭空编造未记载的信息。"
  )

  user_prompt = (
    f"【设备编号】：{device_id}\n"
    f"【最高温度】：{max_t}°C\n"
    f"【判定等级】：{fault_status}\n"
    f"【关联工单】：{work_order.get('order_id', '无需派单') if work_order else '无需派单'}\n"
    f"【参考 SOP 规程】：\n{context_str or '设备状态正常，未命中维保规程'}\n\n"
    f"请提取并输出严格符合规范的排查终局结构化数据："
  )

  # 核心：使用 Gemini 原生 Structured Outputs 配置
  config = types.GenerateContentConfig(
    system_instruction=system_instruction,
    response_mime_type="application/json",
    response_schema=StructuredDiagnosticReport, # 👈 硬件级锁定 Pydantic Schema
    temperature=0.1
  )

  candidates = [m for m in MODEL_FALLBACK_CHAIN if m not in _UNAVAILABLE_MODELS] or MODEL_FALLBACK_CHAIN
  last_error: Optional[Exception] = None

  for model_name in candidates:
    try:
      return await _invoke_structured_model(model_name, user_prompt, config)
    except Exception as exc:
      last_error = exc
      err_str = str(exc)
      # 404 模型不可用或日配额(PerDay)耗尽时，本进程内跳过该模型避免重复撞墙
      if "404" in err_str or "PerDay" in err_str:
        _UNAVAILABLE_MODELS.add(model_name)

  if last_error:
    raise last_error
  raise RuntimeError("所有候选结构化推理模型均不可用")
