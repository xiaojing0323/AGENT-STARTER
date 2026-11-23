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
    model: str = os.getenv("LLM_MODEL", "deepseek-chat")
    base_url: str = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
    api_key: str = os.getenv("LLM_API_KEY", "")
    agent_impl: str = os.getenv("AGENT_IMPL", "loop")
    max_steps: int = int(os.getenv("MAX_STEPS", "8"))
    token_budget: int = int(os.getenv("TOKEN_BUDGET", "12000"))
    tool_timeout_s: float = float(os.getenv("TOOL_TIMEOUT_S", "5"))
    require_approval_for_writes: bool = True
    trace_path: str = os.getenv("TRACE_PATH", "traces.jsonl")


settings = Settings()
