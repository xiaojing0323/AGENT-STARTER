"""关卡 20：公网演示的轻量访问控制。

三道门，按开销从低到高排列：
1. 访问口令：所有非白名单接口要求 X-Demo-Token，避免陌生人扫到链接就刷你的 key；
2. 请求限流：按来源 IP 的分钟级滑动窗口，挡住口令泄露后的脚本刷量；
3. 日预算护栏：按当日累计的估算成本 / 请求数封顶，作为单价配置后的最后一道闸。

设计边界（面试如实讲）：
- 这是共享口令，不是多用户身份系统；口令给出去就扩散，做不到按人隔离。
- 所有计数在进程内存，重启清零；单实例够用，多副本需要换 Redis 等共享存储。
- DEMO_TOKEN 为空时整套门全部关闭，本地开发与既有测试零影响。
- 口令比对用 hmac.compare_digest，避免字符串比较的时序侧信道。
"""
from __future__ import annotations

import hmac
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any


class AccessGuard:
    """进程内的口令 + 限流 + 预算护栏。所有阈值 0 表示关闭该项。"""

    def __init__(
        self,
        token: str = "",
        rate_limit_per_minute: int = 0,
        daily_request_limit: int = 0,
        daily_budget_usd: float = 0.0,
    ) -> None:
        self.token = token
        self.rate_limit_per_minute = max(0, int(rate_limit_per_minute))
        self.daily_request_limit = max(0, int(daily_request_limit))
        self.daily_budget_usd = max(0.0, float(daily_budget_usd))
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._day = ""
        self._day_requests = 0
        self._day_cost_usd = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def check_token(self, presented: str) -> bool:
        """未设置口令时直接放行；设置后要求恒定时间比对。"""
        if not self.enabled:
            return True
        return hmac.compare_digest(presented or "", self.token)

    def _roll_day(self, now: datetime) -> None:
        day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
        if day != self._day:
            self._day = day
            self._day_requests = 0
            self._day_cost_usd = 0.0
            self._hits.clear()

    def admit(self, ip: str, now: datetime | None = None) -> tuple[bool, str]:
        """返回 (是否放行, 拒绝原因)。原因取值：rate_limited / request_cap / budget_cap。"""
        if not self.enabled:
            return True, ""
        moment = now or datetime.now(timezone.utc)
        self._roll_day(moment)

        if self.daily_request_limit and self._day_requests >= self.daily_request_limit:
            return False, "request_cap"
        if self.daily_budget_usd and self._day_cost_usd >= self.daily_budget_usd:
            return False, "budget_cap"

        if self.rate_limit_per_minute:
            bucket = self._hits[ip]
            cutoff = moment.timestamp() - 60.0
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.rate_limit_per_minute:
                return False, "rate_limited"
            bucket.append(moment.timestamp())

        self._day_requests += 1
        return True, ""

    def record_cost(self, usd: float, now: datetime | None = None) -> None:
        """由 /ask 在拿到本次 token 用量后调用；单价为 0 时记 0，不误触发预算。

        先滚动日期再记账：进程跨日运行时，成本必须归到当前这一天，
        否则下一请求 admit() 滚动日期会把刚记的成本清掉。
        """
        if usd > 0:
            self._roll_day(now or datetime.now(timezone.utc))
            self._day_cost_usd += usd

    def status(self) -> dict[str, Any]:
        """只暴露开关和阈值，绝不返回口令本身。"""
        return {
            "enabled": self.enabled,
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "daily_request_limit": self.daily_request_limit,
            "daily_budget_usd": self.daily_budget_usd,
            "today_requests": self._day_requests,
            "today_cost_usd": round(self._day_cost_usd, 6),
        }
