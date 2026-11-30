# -*- coding: utf-8 -*-
"""端到端验证 go2_console：状态 / 视频流 / 按键->Move / 松键->Stop / 急停 / 看门狗。

直连 127.0.0.1，用标准库 http.client，完全绕过代理环境变量。
移动键只保持约 0.25s 且降到 0.5 档，单次稀松 Move 不足以让狗持续行走。
"""
import http.client
import json
import time

HOST, PORT = "127.0.0.1", 8080


def req(method, path, body=None, timeout=6):
    c = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if payload else {}
    c.request(method, path, body=payload, headers=headers)
    r = c.getresponse()
    data = r.read()
    code = r.status
    c.close()
    return code, data


def status():
    code, data = req("GET", "/api/status")
    return code, json.loads(data.decode("utf-8"))


def cmd(name, **kw):
    body = {"cmd": name}
    body.update(kw)
    code, data = req("POST", "/api/cmd", body)
    return code, json.loads(data.decode("utf-8"))


def keys(ks):
    code, data = req("POST", "/api/keys", {"keys": ks})
    return code, json.loads(data.decode("utf-8"))


def jpeg_size(data):
    i = data.find(b"\xff\xd8")
    if i < 0:
        return None
    j = i + 2
    sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6,
           0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while j < len(data) - 9:
        if data[j] != 0xFF:
            j += 1
            continue
        m = data[j + 1]
        if m in sof:
            h = int.from_bytes(data[j + 5:j + 7], "big")
            w = int.from_bytes(data[j + 7:j + 9], "big")
            return (w, h)
        if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7:
            j += 2
            continue
        seg = int.from_bytes(data[j + 2:j + 4], "big")
        if seg < 2:
            break
        j += 2 + seg
    return None


def check(cond, label, extra=""):
    print("  [%s] %s %s" % ("ok" if cond else "FAIL", label, extra), flush=True)
    return bool(cond)


def main():
    results = []

    # 1. 等服务就绪
    print("[1] 等待控制台就绪 ...", flush=True)
    s = None
    for i in range(40):
        try:
            code, s = status()
            break
        except Exception:
            time.sleep(0.5)
    if s is None:
        print("  [FAIL] 服务未起来，看 console.log", flush=True)
        return
    print("  [ok] /api/status 200", flush=True)

    # 2. 连接 / 状态
    print("\n[2] 连接与状态", flush=True)
    results.append(check(s.get("connected") is True, "WebRTC 已连接"))
    print("       电量=%s%% mode=%s gait=%s 帧数=%s 视频错误=%s" % (
        s.get("battery"), s.get("mode"), s.get("gait"),
        s.get("frame_count"), s.get("video_error")), flush=True)
    results.append(check(s.get("battery") is not None, "电量可读"))

    # 3. 视频帧在增长
    print("\n[3] 视频帧", flush=True)
    f0 = s.get("frame_count") or 0
    time.sleep(1.5)
    _, s2 = status()
    f1 = s2.get("frame_count") or 0
    results.append(check(f1 > f0, "帧数持续增长", "(%d -> %d)" % (f0, f1)))

    # 4. MJPEG 流能拿到真实尺寸帧（不是 640x360 占位图）
    print("\n[4] MJPEG 视频流", flush=True)
    try:
        c = http.client.HTTPConnection(HOST, PORT, timeout=8)
        c.request("GET", "/video_feed")
        r = c.getresponse()
        chunk = r.read(262144)
        code = r.status
        c.close()
        sz = jpeg_size(chunk)
        results.append(check(code == 200 and b"\xff\xd8" in chunk,
                             "返回 200 且含 JPEG 数据",
                             "(读取 %d 字节)" % len(chunk)))
        print("       Content-Type: multipart/x-mixed-replace, 解析尺寸=%s" % (sz,),
              flush=True)
        results.append(check(sz is not None and sz[0] >= 1000,
                             "真实画面 1280x720 而非占位图"))
    except Exception as e:
        results.append(check(False, "MJPEG 读取", "%s: %s" % (type(e).__name__, e)))

    # 5. 速度档
    print("\n[5] 速度档下发", flush=True)
    _, r5 = cmd("speed", value=0.5)
    results.append(check(r5.get("ok") is True and abs(r5.get("value", 0) - 0.5) < 1e-6,
                         "设为 0.5 档"))

    # 6. 按键 -> Move（短促、低档）
    print("\n[6] 按键 -> Move（约 0.25s，0.5 档）", flush=True)
    keys(["KeyW"])
    time.sleep(0.25)
    _, s6 = status()
    held6 = s6.get("held") or []
    v6 = s6.get("cmd_vel") or [0, 0, 0]
    print("       held=%s cmd_vel=%s" % (held6, v6), flush=True)
    results.append(check("KeyW" in held6, "按键状态已上报"))
    results.append(check(v6[0] > 0, "前进速度已计算并下发",
                         "(vx=%.3f)" % v6[0]))

    # 7. 松键 -> 自动 StopMove
    print("\n[7] 松键 -> 自动 StopMove", flush=True)
    keys([])
    time.sleep(0.3)
    _, s7 = status()
    v7 = s7.get("cmd_vel") or [0, 0, 0]
    print("       held=%s cmd_vel=%s" % (s7.get("held"), v7), flush=True)
    results.append(check(not s7.get("held"), "按键已清空"))
    results.append(check(all(abs(x) < 1e-6 for x in v7), "速度归零"))

    # 8. 急停
    print("\n[8] 急停", flush=True)
    keys(["KeyW", "KeyA"])   # 故意留两个键，验证 estop 会清空
    time.sleep(0.1)
    _, r8 = cmd("estop")
    time.sleep(0.2)
    _, s8 = status()
    results.append(check(r8.get("ok") is True, "estop 接口返回 ok"))
    results.append(check(not s8.get("held") and
                         all(abs(x) < 1e-6 for x in (s8.get("cmd_vel") or [0, 0, 0])),
                         "急停后按键清空且速度归零"))

    # 9. 看门狗：停止心跳 1.4s
    # 用一个「不在 MOVE 映射里」的占位键来验证「超时清空按键」，
    # 这样 held 非空但不会真的产生速度，机器狗全程零位移。
    print("\n[9] 看门狗（停止心跳 1.4s，占位键不产生运动）", flush=True)
    keys(["ProbeWatchdogKey"])
    time.sleep(1.4)          # 不再上报，超过 HEARTBEAT_TIMEOUT=1.0
    _, s9 = status()
    print("       heartbeat_age=%s held=%s cmd_vel=%s" % (
        s9.get("heartbeat_age"), s9.get("held"), s9.get("cmd_vel")), flush=True)
    results.append(check((s9.get("heartbeat_age") or 0) > 1.0, "心跳已超时"))
    results.append(check(not s9.get("held") and
                         all(abs(x) < 1e-6 for x in (s9.get("cmd_vel") or [0, 0, 0])),
                         "超时后自动清空按键并停止"))

    # 汇总
    ok = sum(1 for x in results if x)
    print("\n===== 汇总: %d/%d 通过 =====" % (ok, len(results)), flush=True)
    print("控制台地址: http://127.0.0.1:%d/" % PORT, flush=True)


if __name__ == "__main__":
    main()
