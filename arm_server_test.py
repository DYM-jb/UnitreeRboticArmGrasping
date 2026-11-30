# -*- coding: utf-8 -*-
"""控制台集成测试：用假总线顶替硬件，验证 HTTP 链路与安全逻辑。

证明（在没有真舵机的情况下）：
  1. 页面能正常返回、/api/state 能读到 6 个关节状态
  2. 上扭矩 / 点动 / 软限位 / 夹爪 / 回中 / 急停 全链路走通
  3. 卸力状态下拒绝运动指令
  4. 急停后轮询不会把「已急停」告警冲掉；重新上扭矩会清掉它

跑法：python3 arm_server_test.py
"""
import json
import sys
import threading
import time
import urllib.request

import arm_bus
from arm_bus import checksum

PORT = 18081


class FakeSerial:
    """多 ID 假串口：模拟一条总线上 ID 1~6 的 ST3215。

    只应答存在的 ID 的 PING（贴近真实扫描结果），并维护位置/扭矩/
    夹爪负载，使「上扭矩安全顺序」「夹爪按负载停」等逻辑可被验证。
    """

    VALID_IDS = (1, 2, 3, 4, 5, 6)

    def __init__(self, **kw):
        self.written = []
        self.rx = bytearray()
        self.positions = {}
        self.torque = {}
        self.grip_load = 0

    # ---- pyserial 接口
    def reset_input_buffer(self):
        pass

    def flush(self):
        pass

    def close(self):
        pass

    def read(self, n=1):
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def write(self, frame):
        frame = bytes(frame)
        self.written.append(frame)
        self._respond(frame)
        return len(frame)

    # ---- 假舵机逻辑
    def _push(self, sid, data, err=0):
        body = bytes([sid, len(data) + 2, err]) + bytes(data)
        self.rx += b"\xff\xff" + body + bytes([checksum(body)])

    def _respond(self, f):
        if len(f) < 6 or f[0] != 0xFF or f[1] != 0xFF:
            return
        sid, ln, instr = f[2], f[3], f[4]
        params = f[5:5 + ln - 2]
        if sid == 0xFE:                 # 广播 SYNC_WRITE 不回包
            return
        if instr == 0x01:               # PING：只有存在的 ID 才应答
            if sid in self.VALID_IDS:
                self._push(sid, b"")
        elif instr == 0x02:             # READ
            addr, n = params[0], params[1]
            if addr == 0x38 and n >= 8:  # 位置/速度/负载/电压/温度
                p = self.positions.get(sid, 2048)
                load = self.grip_load if sid == 6 else 0
                self._push(sid, bytes([p & 0xFF, (p >> 8) & 0xFF,
                                       0, 0,
                                       load & 0xFF, (load >> 8) & 0xFF,
                                       121, 32]))
            elif addr == 0x28:           # Torque_Enable
                self._push(sid, bytes([self.torque.get(sid, 0) & 0xFF]))
            elif addr == 0x41:           # 状态字节：0 = 正常
                self._push(sid, b"\x00")
            elif addr == 0x42:           # Moving
                self._push(sid, b"\x00")
            else:
                self._push(sid, bytes(n))
        elif instr == 0x03:             # WRITE
            if params:
                addr = params[0]
                if addr == 0x28 and len(params) > 1:
                    self.torque[sid] = params[1]
                elif addr == 0x2A and len(params) >= 3:
                    pos = params[1] | (params[2] << 8)
                    self.positions[sid] = pos
                    if sid == 6:        # 夹爪闭合到 ~1700 后模拟夹住物体
                        self.grip_load = 420 if abs(pos - 1700) < 250 else 0
            self._push(sid, b"")


results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print("  %s %s%s" % ("[PASS]" if cond else "[FAIL]", name,
                        ("  " + detail) if detail else ""))


def http(method, path, payload=None):
    url = "http://127.0.0.1:%d%s" % (PORT, path)
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read().decode("utf-8")


def main():
    # 1) 把 pyserial 的 Serial 换成假串口
    arm_bus.serial.Serial = lambda *a, **kw: FakeSerial(**kw)

    print("=" * 62)
    print("控制台集成测试（假总线，无需硬件）")
    print("=" * 62)

    import arm_server as srv
    # 2) 当前电脑没有串口，给 do_connect() 一个虚拟端口
    srv.list_serial_ports = lambda: [{"device": "FAKE",
                                       "desc": "fake bus", "hwid": "fake"}]
    srv.CFG["port"] = "FAKE"

    ok, msg = srv.do_connect()
    check("假总线上能连上", ok, msg)
    if not ok:
        return 1

    threading.Thread(target=srv.poll_loop, daemon=True).start()
    server = srv.Server(("127.0.0.1", PORT), srv.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.4)

    print("\n[1] 页面")
    st, html = http("GET", "/")
    check("GET / 返回 200", st == 200, str(st))
    check("页面含标题", "机械臂控制台" in html)
    check("页面含急停按钮", "btnEstop" in html)

    print("\n[2] 状态")
    st, body = http("GET", "/api/state")
    s = json.loads(body)
    check("connected = True", s.get("connected") is True)
    check("servos 有 6 个关节", len(s.get("servos") or {}) == 6,
          str(len(s.get("servos") or {})))
    check("默认是卸力", s.get("torque_on") is False, str(s.get("torque_on")))

    print("\n[3] 卸力状态下应拒绝运动")
    st, body = http("POST", "/", {"cmd": "joint", "id": 2, "pos": 1500})
    r = json.loads(body)
    check("拒绝点动并提示先上扭矩", r.get("ok") is False and "扭矩" in (r.get("msg") or ""),
          r.get("msg"))

    print("\n[4] 上扭矩")
    st, body = http("POST", "/", {"cmd": "enable"})
    r = json.loads(body)
    check("enable 返回 ok", r.get("ok") is True, r.get("msg"))
    time.sleep(0.35)
    st, body = http("GET", "/api/state")
    check("状态变为已上扭矩", json.loads(body).get("torque_on") is True)

    print("\n[5] 点动与软限位")
    st, body = http("POST", "/", {"cmd": "joint", "id": 2, "pos": 1500})
    check("正常点动 ok", json.loads(body).get("ok") is True)
    st, body = http("POST", "/", {"cmd": "joint", "id": 2, "pos": 9999})
    r = json.loads(body)
    check("越上界被夹到 max=3600", r.get("pos") == 3600, str(r.get("pos")))
    st, body = http("POST", "/", {"cmd": "joint", "id": 2, "pos": -500})
    r = json.loads(body)
    check("越下界被夹到 min=500", r.get("pos") == 500, str(r.get("pos")))

    print("\n[6] 夹爪与回中")
    st, body = http("POST", "/", {"cmd": "grip", "action": "close"})
    check("夹爪闭合 ok", json.loads(body).get("ok") is True)
    st, body = http("POST", "/", {"cmd": "home"})
    check("回中位 ok", json.loads(body).get("ok") is True)

    print("\n[7] 急停")
    st, body = http("POST", "/", {"cmd": "estop"})
    check("estop 返回 ok", json.loads(body).get("ok") is True)
    time.sleep(0.6)               # 让 poll_loop 至少跑两轮，验证告警不被冲掉
    st, body = http("GET", "/api/state")
    s = json.loads(body)
    check("急停后已卸力", s.get("torque_on") is False)
    check("急停告警在轮询后仍保留", bool(s.get("alarm")), s.get("alarm"))

    print("\n[8] 重新上扭矩应清掉急停告警")
    st, body = http("POST", "/", {"cmd": "enable"})
    check("再次 enable ok", json.loads(body).get("ok") is True)
    time.sleep(0.35)
    st, body = http("GET", "/api/state")
    s = json.loads(body)
    check("恢复上扭矩", s.get("torque_on") is True)
    check("急停告警已清除", not s.get("alarm"), s.get("alarm"))

    server.shutdown()
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print("\n" + "=" * 62)
    print("汇总: %d/%d 通过" % (passed, total))
    print("=" * 62)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
