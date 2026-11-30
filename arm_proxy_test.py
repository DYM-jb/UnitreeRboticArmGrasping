# -*- coding: utf-8 -*-
"""端到端代理自测（本机，无硬件、无需连机器人）：
  真起一个 arm_bridge HTTP 服务(FakeSerial 在线) → go2_console 的 /api/arm/*
  反向代理 → 验证转发/闸门/离线降级/原 GO2 路由不受影响。
用项目 venv 运行（含 flask/PIL/go2_link）。
"""
import json
import sys
import threading
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import arm_bridge as ab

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


class FakeSerial:
    def __init__(self, port=None, baudrate=None, timeout=None, dsrdtr=None):
        self.port = port
        self.in_waiting = 0
        self._buf = b""
        self.writes = []
        FakeSerial.last = self

    def setRTS(self, v): pass
    def setDTR(self, v): pass
    def reset_input_buffer(self): self._buf = b""; self.in_waiting = 0
    def reset_output_buffer(self): pass

    def write(self, data):
        frame = data.decode("utf-8", "replace").strip()
        self.writes.append(frame)
        t = json.loads(frame).get("T")
        reply = ('{"T":105,"x":94.9,"y":-8.3,"z":1.6,"t":3.48}\n' if t == 105
                 else '{"T":%s,"ok":1}\n' % t)
        self._buf = reply.encode("utf-8")
        self.in_waiting = len(self._buf)
        return len(data)

    def flush(self): pass
    def read(self, n):
        d, self._buf = self._buf, b""
        self.in_waiting = 0
        return d
    def close(self): pass


def make_cfg():
    c = dict(ab.DEFAULT_CFG)
    c["init"] = dict(ab.DEFAULT_CFG["init"])
    c["step"] = dict(ab.DEFAULT_CFG["step"])
    c["gripper"] = dict(ab.DEFAULT_CFG["gripper"])
    c["home"] = dict(ab.DEFAULT_CFG["home"])
    c["limit"] = {k: list(v) for k, v in ab.DEFAULT_CFG["limit"].items()}
    c["port"] = "FAKE"
    return c


def main():
    print("=" * 70)
    print("go2_console /api/arm/* 代理端到端自测")
    print("=" * 70)

    ab._HAS_SERIAL = True
    bridge = ab.ArmBridge(make_cfg(), serial_factory=FakeSerial)
    bridge.connect()
    fs = FakeSerial.last

    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ab.Handler)
    srv.daemon_threads = True
    srv.bridge = bridge
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("\n[*] 本地 arm_bridge 起到 127.0.0.1:%d (controller=%s)" %
          (port, "online" if bridge.controller_online else "offline"))

    import go2_console as gc
    gc.ARM_HOST = "127.0.0.1"
    gc.ARM_PORT = port
    gc.ARM_TIMEOUT = 3.0
    c = gc.app.test_client()

    print("\n[1] 页面与原有 GO2 路由不受影响")
    r = c.get("/")
    html = r.data.decode("utf-8", "replace")
    check("GET / 返回 200", r.status_code == 200)
    check("页面含机械臂抓取面板", "机械臂 · 抓取控制" in html)
    check("页面含 /api/arm 前端逻辑", "api/arm/state" in html)
    check("原 GO2 急停按钮仍在", 'id="estop"' in html)
    r = c.get("/api/status")
    check("GET /api/status 未报错(link=None 时)", r.status_code == 200, str(r.data[:120]))
    r = c.post("/api/keys", json={"keys": []})
    check("POST /api/keys 心跳正常", r.status_code == 200 and r.get_json().get("ok"))

    print("\n[2] 反向代理转发 /api/arm/*")
    r = c.get("/api/arm/state")
    s = r.get_json()
    check("GET /api/arm/state 代理成功", r.status_code == 200 and s.get("controller") == "online",
          str(s)[:160])
    check("状态包含 pos", "pos" in s and "x" in s["pos"], str(s.get("pos")))
    check("状态含协议标注", "1041" in str(s.get("proto", "")), str(s.get("proto")))

    print("\n[3] 未知动作被本地拦截（不转发）")
    r = c.get("/api/arm/hack")
    check("未知 GET 动作 400", r.status_code == 400, str(r.status_code))
    r = c.post("/api/arm/hack", json={})
    check("未知 POST 动作 400", r.status_code == 400, str(r.status_code))

    print("\n[4] 经代理的使能闸门 + 运动指令")
    r = c.post("/api/arm/jog", json={"axis": "x", "dir": 1})
    check("未使能时点动被拒(经代理)", r.get_json().get("ok") is False, str(r.get_json().get("msg")))
    r = c.post("/api/arm/arm", json={})
    check("经代理使能成功", r.get_json().get("ok") and r.get_json().get("armed"), str(r.get_json().get("msg")))
    r = c.post("/api/arm/jog", json={"axis": "x", "dir": 1})
    ok = r.get_json()
    check("经代理点动成功", ok.get("ok"), str(ok.get("msg")))
    check("FakeSerial 收到 T:1041 帧", any(json.loads(w).get("T") == 1041 for w in fs.writes),
          str(fs.writes[-3:]))
    r = c.post("/api/arm/estop", json={})
    check("经代理急停解除使能", r.get_json().get("armed") is False)
    n = len(fs.writes)
    c.post("/api/arm/jog", json={"axis": "x", "dir": 1})
    check("急停后无新运动帧写入", len(fs.writes) == n, "%d->%d" % (n, len(fs.writes)))

    print("\n[5] 转发层不可达时离线降级")
    gc.ARM_PORT = 1                    # 几乎必然无服务
    gc.ARM_TIMEOUT = 1.0
    r = c.get("/api/arm/state")
    s = r.get_json()
    check("不可达时返回 200 而非 500", r.status_code == 200, str(r.status_code))
    check("返回 offline 结构化状态", s.get("offline") is True and s.get("controller") == "offline",
          str(s)[:160])
    check("离线时 armed=False", s.get("armed") is False)

    srv.shutdown()
    print("\n" + "=" * 70)
    print("结果: %d PASS / %d FAIL  (共 %d)" % (PASS, FAIL, PASS + FAIL))
    print("=" * 70)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
