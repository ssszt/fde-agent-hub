import json
from fastapi import APIRouter, HTTPException
from app.db.session_dao import SessionDAO
from app.workflows.state import TroubleshootState
from app.workflows.troubleshoot_graph import troubleshoot_app
from app.schemas.agent_schema import AgentTaskRequest
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/v1/workflows", tags=["LangGraph Workflow Engine"])

async def stream_workflow_execution(prompt: str, session_id: str):
  # 确保会话存在并记录用户提问
  session = SessionDAO.get_sessions(session_id)
  if not session:
    SessionDAO.create_session(session_id, title=prompt[:20] or "工作流排查")
  SessionDAO.save_message(session_id=session_id, role="user", content=prompt)

  # 初始状态
  initial_state: TroubleshootState = {
    "session_id": session_id,
    "user_query": prompt,
    "device_id": "DEV-003",
    "telemetry_history": [],
    "max_temp": 0.0,
    "fault_status": "NORMAL",
    "sop_citations": [],
    "sop_complete": False,
    "retry_count": 0,
    "work_order": None,
    "sms_sent": False,
    "final_report": "",
    "node_logs": []
  }

  full_text = ""
  recorded_tools = []

  try:
    # LangGraph 核心流式迭代器：每一个节点执行完毕，立刻吐出增量更新
    async for output in troubleshoot_app.astream(initial_state, stream_mode="updates"):
      for node_name, state_update in output.items():
        # 1. 抓取最新节点日志，转为前端通用的 tool_call 雷达脉冲卡片
        if "node_logs" in state_update and state_update["node_logs"]:
          latest_log = state_update["node_logs"][-1]
          recorded_tools.append({"tool_name": f"LangGraph[{node_name}]", "arguments": {"log": latest_log}})
          tool_payload = json.dumps({
            "tool_name": f"LangGraph 状态图节点: {node_name}",
            "arguments": {"status": latest_log}
          }, ensure_ascii=False)
          yield f"event: tool_call\ndata: {tool_payload}\n\n"
        # 2. 如果是遥测节点跑完，推一个 Generative UI 时序标记
        if node_name == "analyze_telemetry" and state_update.get("telemetry_history"):
          hist_json = json.dumps(state_update["telemetry_history"], ensure_ascii=False)
          ui_marker = f"\n\n**【数据库真实追溯结果】**\n```json\n{hist_json}\n```\n\n"
          full_text += ui_marker
          yield f"event: delta\ndata: {json.dumps({'text': ui_marker}, ensure_ascii=False)}\n\n"
        # 3. 如果是检索节点跑完，发射 event: citation 给前端渲染 RAG 溯源卡片
        if node_name == "retrieve_sop" and state_update.get("sop_citations"):
          cit_payload = json.dumps({"citations": state_update["sop_citations"]}, ensure_ascii=False)
          yield f"event: citation\ndata: {cit_payload}\n\n"
        # 4. 如果是报告节点跑完，将终审报告流式推给前端
        if node_name == "generate_final_report" and state_update.get("final_report"):
          rep = state_update["final_report"]
          full_text += rep
          yield f"event: delta\ndata: {json.dumps({'text': rep}, ensure_ascii=False)}\n\n"
  finally:
    # 审计入库
    if full_text or recorded_tools:
      SessionDAO.save_message(session_id, role="assistant", content=full_text, tool_calls=recorded_tools)

@router.post("/dispatch/stream")
async def dispatch_workflow_stream(req:AgentTaskRequest):
  try:
    session_id = req.session_id or "default_session"
    return StreamingResponse(
      stream_workflow_execution(req.prompt, session_id=session_id),
      media_type="text/event-stream"
    )
  except Exception as e:
    raise HTTPException(status_code=500, detail=f"工作流执行异常: {str(e)}")