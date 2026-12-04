"""全局配置。所有预算与开关集中在这里，便于面试时讲清「确定性边界」。"""
import os
from dataclasses import dataclass

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


@dataclass(frozen=True)
class Settings:
    llm_mode: str = os.getenv("LLM_MODE", "mock")
    # 关卡 3：强制 mock 走某条轨迹（如 retry / write / step_exhaustion），空串为按问题自动路由。
    mock_trajectory: str = os.getenv("MOCK_TRAJECTORY", "").strip()
    model: str = os.getenv("LLM_MODEL", "deepseek-chat")
    base_url: str = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
    # 关卡 17：超时必须有限值，否则断网/慢响应会让 HTTP 请求无限挂起。
    llm_timeout_s: float = float(os.getenv("LLM_TIMEOUT_S", "30"))
    api_key: str = os.getenv("LLM_API_KEY", "")
    # 关卡 16：OpenAI 兼容端点的厂商扩展参数（JSON 字符串），原样透传给 extra_body。
    # 本地 Qwen3 用 '{"chat_template_kwargs":{"enable_thinking":false}}' 关掉思考模式，
    # 不设置时对云 API 零影响。
    llm_extra_body: str = os.getenv("LLM_EXTRA_BODY", "").strip()
    # 关卡 14：简单请求走小模型；关闭时全部走 model。
    routing_enabled: bool = os.getenv("LLM_ROUTING_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    llm_fast_model: str = os.getenv("LLM_FAST_MODEL", "").strip()
    # 备用模型允许独立端点：同平台不同模型名留空即可，跨厂商降级时显式配置。
    llm_fast_base_url: str = os.getenv("LLM_FAST_BASE_URL", "").strip()
    llm_fast_input_price_per_million: float = float(
        os.getenv("LLM_FAST_INPUT_PRICE_PER_MILLION", "0"))
    llm_fast_output_price_per_million: float = float(
        os.getenv("LLM_FAST_OUTPUT_PRICE_PER_MILLION", "0"))
    agent_impl: str = os.getenv("AGENT_IMPL", "loop")
    max_steps: int = int(os.getenv("MAX_STEPS", "8"))
    token_budget: int = int(os.getenv("TOKEN_BUDGET", "12000"))
    # 关卡 14：进程内语义答案缓存；默认关闭，评测/回归必须显式关掉避免命中历史答案。
    semantic_cache_enabled: bool = os.getenv(
        "SEMANTIC_CACHE_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    semantic_cache_ttl_seconds: float = float(os.getenv("SEMANTIC_CACHE_TTL_SECONDS", "600"))
    semantic_cache_similarity: float = float(os.getenv("SEMANTIC_CACHE_SIMILARITY", "0.82"))
    semantic_cache_max_entries: int = int(os.getenv("SEMANTIC_CACHE_MAX_ENTRIES", "256"))
    tool_timeout_s: float = float(os.getenv("TOOL_TIMEOUT_S", "5"))
    require_approval_for_writes: bool = True
    # 关卡 6 沙箱：图表只允许写进这个目录；代码执行默认关闭，需显式开启。
    chart_output_dir: str = os.getenv("CHART_OUTPUT_DIR", "artifacts/charts")
    enable_run_python: bool = os.getenv("ENABLE_RUN_PYTHON", "false").lower() in {"1", "true", "yes"}
    python_timeout_s: float = float(os.getenv("PYTHON_TIMEOUT_S", "2"))
    python_cpu_seconds: int = int(os.getenv("PYTHON_CPU_SECONDS", "1"))
    python_memory_mb: int = int(os.getenv("PYTHON_MEMORY_MB", "128"))
    trace_path: str = os.getenv("TRACE_PATH", "traces.jsonl")
    # 关卡 7：审批断点的持久化目录与恢复租约（超时后允许 force 抢占）。
    # 绝对路径按原样用，相对路径按项目根解析；生产应换成共享的 Redis / DB。
    checkpoint_dir: str = os.getenv("CHECKPOINT_DIR", "checkpoints")
    approval_lease_seconds: float = float(os.getenv("APPROVAL_LEASE_SECONDS", "300"))
    # 关卡 9：分层记忆落盘目录；上下文窗口与四块固定比例（system/history/retrieval/output，百分数）。
    # 会话状态最近保留轮数；尾部锚点用于 lost-in-the-middle 的头尾复述，可按需关闭。
    memory_dir: str = os.getenv("MEMORY_DIR", "memory")
    context_window_tokens: int = int(os.getenv("CONTEXT_WINDOW_TOKENS", "4096"))
    context_ratios: str = os.getenv("CONTEXT_RATIOS", "15,30,35,20")
    memory_recent_turns: int = int(os.getenv("MEMORY_RECENT_TURNS", "4"))
    context_tail_anchor: bool = os.getenv(
        "CONTEXT_TAIL_ANCHOR", "true").strip().lower() in {"1", "true", "yes"}
    # 关卡 4：Langfuse 是旁路观测，默认关闭；开启需同时给 public / secret key。
    langfuse_enabled: bool = os.getenv(
        "LANGFUSE_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    langfuse_public_key: str = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    langfuse_secret_key: str = os.getenv("LANGFUSE_SECRET_KEY", "")
    langfuse_host: str = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
    langfuse_user_id: str = os.getenv("LANGFUSE_USER_ID", "")
    # 关卡 20：公网演示的三道门。DEMO_TOKEN 为空时整套关闭，本地开发零影响。
    demo_token: str = os.getenv("DEMO_TOKEN", "").strip()
    rate_limit_per_minute: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "60"))
    daily_request_limit: int = int(os.getenv("DAILY_REQUEST_LIMIT", "200"))
    daily_budget_usd: float = float(os.getenv("DAILY_BUDGET_USD", "0"))
    # 关卡 12：MCP 是进程外边界，审计与 trace 分开落盘；客户端身份由部署方注入。
    mcp_trace_path: str = os.getenv("MCP_TRACE_PATH", "mcp_traces.jsonl")
    mcp_audit_log: str = os.getenv("MCP_AUDIT_LOG", "mcp_audit.jsonl")
    mcp_client_id: str = os.getenv("MCP_CLIENT_ID", "mcp-stdio")
    # 单价（每百万 token），默认 0 表示未定价；与 bench.py 一样不内置过时报价。
    input_price_per_million: float = float(os.getenv("LLM_INPUT_PRICE_PER_MILLION", "0"))
    output_price_per_million: float = float(os.getenv("LLM_OUTPUT_PRICE_PER_MILLION", "0"))


settings = Settings()
