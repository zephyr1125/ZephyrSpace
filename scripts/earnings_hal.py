"""普通轮 HAL 控制面策略。只供已认证调度器调用，不从工作端接收额度或发放令牌。"""
from dataclasses import dataclass
import re
from datetime import datetime, timedelta, timezone
from math import isfinite

BEIJING = timezone(timedelta(hours=8))
STAGES = ("inspect", "author", "review", "repair", "accept", "publish", "close")


@dataclass(frozen=True)
class Action:
    """任务描述不是授权。平台须逐字段对照其持有的已认证任务。"""
    task_id: str
    stage: str
    instance: str
    head: str
    disclosure_key: str
    batch: str
    mode: str = "normal"

    def validate(self):
        if (self.mode != "normal" or self.stage not in STAGES or
                not re.fullmatch(r"[0-9a-f]{40}", self.head) or
                not all(isinstance(x, str) and x.strip() for x in
                        (self.task_id, self.instance, self.disclosure_key, self.batch))):
            raise ValueError("缺少普通轮单阶段任务绑定")


def check_usage(usage, *, started, now):
    """对本次直接读取的 OpenAI Usage 作保守判断。本函数不认证调用者。"""
    if not isinstance(usage, dict) or not isinstance(usage.get("plan"), str) or not usage["plan"].strip():
        raise ValueError("缺少账号方案")
    if started.utcoffset() is None or now.utcoffset() is None:
        raise ValueError("控制面时间缺时区")
    age = (now - started).total_seconds()
    if not 0 <= age < 3600 or started.astimezone(BEIJING).date() != now.astimezone(BEIJING).date():
        raise ValueError("本阶段读取已失效")
    # 由受信宿主将官方窗口投影为列表，保留所有短窗。不可由工作端提交。
    windows = usage.get("windows")
    if not isinstance(windows, list) or not windows:
        raise ValueError("缺少额度窗口")
    weeks = []
    for window in windows:
        if not isinstance(window, dict):
            raise ValueError("无效窗口")
        minutes = window.get("window_minutes")
        remaining = window.get("remaining_percent")
        reset = window.get("reset_after_seconds")
        if type(minutes) is not int or minutes <= 0:
            raise ValueError("窗口长度无效")
        if type(remaining) not in (int, float) or not isfinite(remaining) or not 0 < remaining <= 100:
            raise ValueError("额度耗尽或数值无效")
        if type(reset) not in (int, float) or not isfinite(reset) or reset <= age:
            raise ValueError("缺少有效相对重置间隔或需重新读取")
        if minutes == 10080:
            weeks.append(remaining)
    if len(weeks) != 1 or weeks[0] <= 20:
        raise ValueError("要求唯一周窗口且显示剩余严格大于20%")
    # credits 不参与授权，不从相对时间推算精确重置点。


def dispatch_normal(host, request, clock=lambda: datetime.now(timezone.utc)):
    """控制面适配契约。host 是平台实现的受信边界，仓库没有生产凭证或默认实现。

    host.require_bound_action 必须核验账号、方案、普通权限、用户范围、阶段、
    实例、基线和并发限制。dispatch_once 必须原子核销本阶段并再核时效及绑定。
    仅其自身可以执行动作；本模块不返回可传递给 CLI 的授权。
    """
    if host is None or not isinstance(request, Action):
        raise ValueError("需要已认证控制面和普通轮单阶段")
    request.validate()
    binding = host.require_bound_action(request)
    if not binding or binding.action != request:
        raise ValueError("缺少可信绑定")
    started = clock()
    usage = host.read_openai_usage(binding)
    check_usage(usage, started=started, now=clock())
    if host.check_account_and_service(binding, usage) is not True:
        raise ValueError("账号、普通权限或服务状态未获确认")
    check_usage(usage, started=started, now=clock())
    # 仅平台端原子领用，失败或结果未知不能自动重发。跨进程去重依赖平台。
    if host.claim_once(binding, started) is not True:
        raise ValueError("阶段重放、冲突或未能原子领用")
    check_usage(usage, started=started, now=clock())
    return host.dispatch_once(binding, started)
