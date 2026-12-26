"""AILive 自建版 —— 自建服务端。

模块边界：
- api/        HTTP 路由（REST + WebSocket）
- core/       配置、安全、依赖注入
- db/         SQLAlchemy 会话与初始化
- models/     ORM 模型
- schemas/    Pydantic 请求/响应模型
- services/   业务逻辑（LLM 网关、TTS 代理、播报指令、弹幕处理）
"""

__version__ = "0.3.0"
