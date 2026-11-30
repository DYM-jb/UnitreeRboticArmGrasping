# -*- coding: utf-8 -*-
"""证明 nowait 路径真的把包从 WebRTC 数据通道发出去了。

不依赖服务状态，直接对 go2_link 打点：
  - 包住 publish_without_callback，统计真实 channel.send 的调用和 JSON 内容
  - 同时确认这些东西没有污染 future_resolver（那才是 10Hz 卡死的元凶）
全程只用零速度 Move，机器狗不产生位移。
"""
import time

from go2_link import Go2Link

sent = []


def main():
    link = Go2Link()
    print("[*] 连接 ...", flush=True)
    t0 = time.time()
    ok = link.connect(retries=3, timeout=20)
    print("[%s] 连接 %s (%.1fs)" % ("ok" if ok else "FAIL", ok, time.time() - t0),
          flush=True)
    if not ok:
        return

    # 拿到实际使用的 pub_sub 对象并打点
    ps = link.conn.datachannel.pub_sub
    real_pwc = ps.publish_without_callback

    def spy(topic=None, data=None, msg_type=None, **kw):
        sent.append({"topic": topic, "type": msg_type, "data": data})
        return real_pwc(topic, data, msg_type, **kw)

    ps.publish_without_callback = spy

    # 打点 future_resolver：nowait 不应注册任何待响应 future
    # （publish_request_new 会 save_resolve，一旦响应丢失就永远挂着）
    fr = ps.future_resolver
    pending_before = len(fr.pending_callbacks)

    print("\n[1] 连发 20 次 Move(0,0,0)（nowait）", flush=True)
    t = time.time()
    for _ in range(20):
        link.move_nowait(0.0, 0.0, 0.0)
        time.sleep(1.0 / 10.0)      # 模拟 10Hz
    dt = time.time() - t

    moves = [s for s in sent if s["type"] == "req"
             and s["data"]["header"]["identity"]["api_id"] == 1008]
    print("      耗时 %.2fs（20 次@10Hz 期望约 2.0s）" % dt, flush=True)
    print("      channel.send 实际调用: %d 次，其中 Move(api_id=1008): %d 次"
          % (len(sent), len(moves)), flush=True)
    if moves:
        print("      最后一条 payload: %s" % moves[-1]["data"], flush=True)

    print("\n[2] 连发 20 次 StopMove（nowait）", flush=True)
    sent.clear()
    for _ in range(20):
        link.stop_nowait()
        time.sleep(1.0 / 10.0)
    stops = [s for s in sent if s["type"] == "req"
             and s["data"]["header"]["identity"]["api_id"] == 1003]
    print("      channel.send 实际调用: %d 次，其中 StopMove(api_id=1003): %d 次"
          % (len(sent), len(stops)), flush=True)

    pending_after = len(fr.pending_callbacks)
    print("\n[3] future_resolver.pending_callbacks: %d -> %d"
          % (pending_before, pending_after), flush=True)

    # 结论
    ok_all = (len(moves) == 20 and len(stops) == 20
              and pending_after == pending_before)
    print("\n===== %s =====" % ("nowait 路径验证通过" if ok_all else "存在问题"),
          flush=True)
    print("  20/20 Move 与 20/20 StopMove 均真实 send；"
          "未向 future_resolver 注册待响应项（不会卡 10Hz 循环）" if ok_all else "",
          flush=True)

    link.close()
    print("[*] 已断开", flush=True)


if __name__ == "__main__":
    main()
