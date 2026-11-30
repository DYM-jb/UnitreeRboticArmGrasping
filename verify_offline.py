# -*- coding: utf-8 -*-
"""离线验证 is_alive 的掉线判定（不需要机器人 / 网线）。

修复前：connected 一旦置 True，物理断线后永远显示「已连接」。
修复后：用 PC 连接状态 + 视频帧超时双重判定。

这里用假的 conn / pc 对象模拟四种状态，证明判据真的生效。
"""
import time
from go2_link import Go2Link


class FakePC:
    def __init__(self, state):
        self.connectionState = state


class FakeConn:
    def __init__(self, state):
        self.pc = FakePC(state)


def make_link(connected, pc_state, frame_age):
    l = Go2Link.__new__(Go2Link)
    l.connected = connected
    l.conn = FakeConn(pc_state) if connected else None
    l.frame_time = time.time() - frame_age if connected else 0.0
    return l


CASES = [
    ("刚连上，帧新鲜", True, "connected", 0.1, True),
    ("PC 报 failed", True, "failed", 0.1, False),
    ("PC 报 disconnected", True, "disconnected", 0.1, False),
    ("帧停了 5 秒（拔网线）", True, "connected", 5.0, False),
    ("从未连接", False, "new", 0.0, False),
]

print("%-28s %10s %10s %s" % ("场景", "期望", "实际", "结果"))
print("-" * 60)
ok_all = True
for name, conn, state, age, expect in CASES:
    l = make_link(conn, state, age)
    got = l.is_alive()
    ok = (got == expect)
    ok_all &= ok
    print("%-28s %10s %10s %s" % (name, expect, got,
                                  "PASS" if ok else "FAIL"))

print()
print("===== %s =====" % ("全部通过" if ok_all else "存在失败"))
print("关键场景：网线拔掉后 PC 状态可能仍是 connected，")
print("但视频帧停了 >3s，is_alive() 已能正确判定为离线。")
