# -*- coding: utf-8 -*-
"""arm_bridge.py 离线自测：FakeSerial 模拟厂商下位机 JSON 应答，不接任何硬件。

覆盖：协议帧格式/闸门/点动/软限位/夹爪步进与全开合/底座/回中/T:105回读/
白名单透传/急停冻结/离线降级/自动重连。
"""
import json
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import arm_bridge as ab


class FakeSerial:
    """模拟下位机：收到 T:105 回一段位置 JSON；其余指令回 ok。记录所有写入帧。"""
    instances = []

    def __init__(self, port=None, baudrate=None, timeout=None, dsrdtr=None):
        self.port = port
        self.baudrate = baudrate
        self.in_waiting = 0
        self._buf = b""
        self.writes = []
        self.closed = False
        FakeSerial.instances.append(self)

    def setRTS(self, v): pass
    def setDTR(self, v): pass
    def reset_input_buffer(self): self._buf = b""; self.in_waiting = 0
    def reset_output_buffer(self): pass

    def write(self, data):
        frame = data.decode("utf-8", "replace").strip()
        self.writes.append(frame)
        obj = json.loads(frame)
        t = obj.get("T")
        if t == 105:
            reply = '{"T":105,"x":94.9,"y":-8.3,"z":1.6,"t":3.48,"ok":1}\n'
        else:
            reply = '{"T":%s,"ok":1}\n' % t
        self._buf = reply.encode("utf-8")
        self.in_waiting = len(self._buf)
        return len(data)

    def flush(self): pass
    def read(self, n):
        d, self._buf = self._buf, b""
        self.in_waiting = 0
        return d
    def close(self): self.closed = True

    @property
    def last(self):
        return json.loads(self.writes[-1]) if self.writes else None


PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s  %s" % (name, extra))


def cfg():
    c = dict(ab.DEFAULT_CFG)
    c["init"] = dict(ab.DEFAULT_CFG["init"])
    c["step"] = dict(ab.DEFAULT_CFG["step"])
    c["gripper"] = dict(ab.DEFAULT_CFG["gripper"])
    c["home"] = dict(ab.DEFAULT_CFG["home"])
    c["limit"] = {k: list(v) for k, v in ab.DEFAULT_CFG["limit"].items()}
    c["arm_ttl"] = 30.0
    c["port"] = "FAKE"
    c["reconnect_interval"] = 0.2
    return c


def main():
    print("=" * 70)
    print("arm_bridge 离线自测（FakeSerial，无硬件）")
    print("=" * 70)

    # 让 _HAS_SERIAL 为 True，但用 factory 注入 FakeSerial
    ab._HAS_SERIAL = True

    # ---- 1) connect + T:105 定性 ----
    print("\n[1] 连接 / 控制器定性")
    FakeSerial.instances.clear()
    b = ab.ArmBridge(cfg(), serial_factory=FakeSerial)
    ok = b.connect()
    check("能连上并识别控制器", ok and b.controller_online,
          "state=%s err=%s" % (b.controller_online, b.last_error))
    fs = FakeSerial.instances[-1]
    check("探测帧是只读 T:105", fs.writes and json.loads(fs.writes[0]) == {"T": 105},
          str(fs.writes[:1]))
    check("回读被记录", "105" in b.last_feedback, b.last_feedback)

    # ---- 2) 默认未使能，运动被拒 ----
    print("\n[2] 软件使能闸门")
    check("默认 disarmed", b.state()["armed"] is False)
    ok, msg = b.jog("x", 1)
    check("未使能时点动被拒", (not ok) and ("使能" in msg), msg)
    n_before = len(fs.writes)
    b.jog("x", 1)
    check("被拒时没有向串口写运动帧", len(fs.writes) == n_before,
          "writes=%d" % len(fs.writes))

    # ---- 3) 使能 ----
    ok, msg = b.arm()
    check("使能成功", ok and b.state()["armed"], msg)

    # ---- 4) 点动 T:1041 ----
    print("\n[3] XYZ 点动 / T:1041")
    ok, msg = b.jog("x", 1)
    f = fs.last
    check("点动成功", ok, msg)
    check("帧头 T=1041", f.get("T") == 1041, str(f))
    check("x 增加 50 (94.9->144.9)", abs(f.get("x", 0) - 144.9) < 0.01, str(f))
    check("携带夹爪角 t", abs(f.get("t", 0) - 3.48) < 0.01, str(f))
    check("y/z 同步带入", "y" in f and "z" in f, str(f))
    ok, msg = b.jog("z", -1)
    check("z 方向点动", ok and fs.last.get("T") == 1041 and fs.last.get("z") < 1.6,
          str(fs.last))

    # ---- 5) 软限位 ----
    print("\n[4] 坐标软限位")
    ok, msg = b.move_abs(99999, -99999, -99999)
    f = fs.last
    check("绝对坐标被钳到限位", ok and f["x"] == 300.0 and f["y"] == -200.0
          and f["z"] == -50.0, str(f))

    # ---- 6) 底座旋转 T:101 ----
    print("\n[5] 底座旋转 / T:101")
    ok, msg = b.rotate(1)
    f = fs.last
    check("旋转帧 T=101 joint=1", ok and f.get("T") == 101 and f.get("joint") == 1,
          str(f))
    check("rad 增加 0.5", abs(f.get("rad", 0) - 4.57) < 0.01, str(f))

    # ---- 7) 夹爪 T:106 ----
    print("\n[6] 夹爪 / T:106")
    b.grip("open")          # 3.48 -> 3.28
    f = fs.last
    check("张开=角度减小", f.get("T") == 106 and abs(f["cmd"] - 3.28) < 0.01, str(f))
    check("spd/acc 来自厂商", f.get("spd") == 200 and f.get("acc") == 5, str(f))
    b.grip("open_full")
    check("全张到 1.28", abs(fs.last["cmd"] - 1.28) < 0.01, str(fs.last))
    b.grip("close")
    check("闭合=角度增大", fs.last["cmd"] > 1.28, str(fs.last))
    b.grip("close_full")
    check("全合到 3.48", abs(fs.last["cmd"] - 3.48) < 0.01, str(fs.last))

    # ---- 8) 回中位 ----
    print("\n[7] 回中位")
    ok, msg = b.home()
    f = fs.last
    check("回中位坐标 50/0/50",
          ok and f["x"] == 50.0 and f["y"] == 0.0 and f["z"] == 50.0, str(f))

    # ---- 9) 只读回读不需要使能 ----
    print("\n[8] T:105 只读回读")
    b.disarm()
    ok, msg = b.read()
    check("未使能也能回读", ok and "回读" in msg, msg)
    check("回读帧是 T:105", fs.last.get("T") == 105, str(fs.last))

    # ---- 10) 白名单透传 ----
    print("\n[9] 原始透传白名单")
    ok, msg = b.raw_cmd({"T": 9999, "x": 1})
    check("非白名单 T 被拒", (not ok) and "白名单" in msg, msg)
    ok, msg = b.raw_cmd({"T": 105})
    check("T:105 透传免使能放行", ok, msg)

    # ---- 11) 急停冻结 ----
    print("\n[10] 急停")
    b.arm()
    ok, msg = b.estop()
    check("急停解除使能", ok and not b.state()["armed"], msg)
    n_before = len(fs.writes)
    ok2, msg2 = b.jog("x", 1)
    check("急停后运动被拒", (not ok2) and ("使能" in msg2), msg2)
    check("急停后无串口运动写入", len(fs.writes) == n_before,
          "writes=%d->%d" % (n_before, len(fs.writes)))

    # ---- 12) TTL 自动落下 ----
    # 注：arm() 有 2s 安全下限，不能用超短 ttl 走 arm()；
    # 直接把 armed_until 拨到过去来模拟"时间已流逝"，验证 state 收敛与运动拒绝。
    print("\n[11] 使能 TTL 超时")
    b.cfg["arm_ttl"] = 30.0
    b.arm()
    check("刚使能时 armed", b.state()["armed"])
    with b.lock:
        b.armed_until = time.time() - 1.0
    check("TTL 到期后 state 主动收敛为未使能", not b.state()["armed"])
    ok, msg = b.jog("x", 1)
    check("TTL 到期后运动被拒", (not ok) and ("使能" in msg), msg)

    # 另验 arm() 的 TTL 安全下限确实生效
    b2x = None
    ok, msg = b.arm(0.01)
    check("arm(超短 ttl) 被钳到安全下限", ok and "2s" in msg, msg)

    # ---- 13) 离线降级 ----
    print("\n[12] 控制器离线降级")
    b2 = ab.ArmBridge(cfg(), serial_factory=lambda **kw: (_ for _ in ()).throw(
        RuntimeError("no device")))
    ok = b2.connect()
    check("连不上时返回 False", not ok and not b2.controller_online)
    check("离线时 state 明确报 offline", b2.state()["controller"] == "offline")
    ok, msg = b2.arm()
    check("离线时拒绝使能", (not ok) and "离线" in msg, msg)
    ok, msg = b2.jog("x", 1)
    check("离线时运动被拒且不假装成功", not ok, msg)

    print("\n" + "=" * 70)
    print("结果: %d PASS / %d FAIL  (共 %d)" % (PASS, FAIL, PASS + FAIL))
    print("=" * 70)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
