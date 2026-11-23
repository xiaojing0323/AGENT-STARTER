"""零依赖起步脚本：不装 FastAPI、不配 API key 也能跑通全链路。

    python demo.py
    python demo.py "按区域汇总销售额"
    AGENT_IMPL=graph python demo.py

跑完看 traces.jsonl，那就是你的第一条 Agent 轨迹证据。
"""
import json
import sys

from agent.config import settings
from agent.llm import get_llm
from agent.loop import run_agent
from agent.tools import ToolExecutor
from agent.trace import Trace


def main() -> None:
    question = " ".join(sys.argv[1:]) or "按区域汇总销售额，各区域分别是多少？"
    trace = Trace()
    impl = settings.agent_impl
    llm = get_llm()
    executor = ToolExecutor()

    if impl == "graph":
        from agent.graph import run_agent_graph
        result = run_agent_graph(question, llm, executor, trace)
    else:
        result = run_agent(question, llm, executor, trace)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n轨迹已写入 {trace.path}")


if __name__ == "__main__":
    main()
