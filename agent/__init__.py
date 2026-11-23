"""数据分析 Agent 启动骨架。

刻意留白：代码里的 TODO(关卡 N) 就是你要动手实现的实践内容，
对应 PLAN.md 里的关卡清单。不要把骨架当成品直接写进简历。
"""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# 包初始化必须先于 langgraph 导入执行：否则 LangSmith 会在配置生效前被启用，
# 本地压测会把轨迹发往外部服务并刷出大量 429。
# 需要 LangSmith 时，在 .env 里显式设 ENABLE_LANGSMITH=true。
_enable_langsmith = os.getenv("ENABLE_LANGSMITH", "false").strip().lower() == "true"
os.environ["LANGCHAIN_TRACING_V2"] = "true" if _enable_langsmith else "false"
os.environ["LANGSMITH_TRACING"] = "true" if _enable_langsmith else "false"
