from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.agent_router import router as agent_router
from app.api.session_router import router as session_router  # 👈 1. 导入会话路由
from app.db.session_dao import SessionDAO                  # 👈 2. 导入 DAO
from app.api.work_order_router import router as work_order_router
from db_tools import init_work_orders_table
from app.api.device_router import router as device_router
from app.api.knowledge_router import router as knowledge_router
from app.api.workflow_router import router as workflow_router

# 在应用启动前，无感确保表结构已就绪
SessionDAO.init_tables() 
init_work_orders_table()                                 # 👈 3. 启动自检建表

app = FastAPI(
    title="FDE Industrial Agent Platform",
    description="企业级工业智能运维与业务工单闭环网关",
    version="1.0.0"
)

# 挂在跨域中间件，方便后续前端项目无缝调用
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

# 挂载智能体路由
app.include_router(agent_router)
app.include_router(session_router)                        # 👈 4. 挂载会话管理路由
app.include_router(work_order_router)                     # 👈 5. 挂载工单管理路由
app.include_router(device_router)                       # 👈 6. 挂载设备管理路由
app.include_router(knowledge_router)
app.include_router(workflow_router)



@app.get("/health")
async def health():
    return {"status": "healthy", "service": "fde-agent-hub"}