"""
GO2 WebRTC 连接封装（Windows + aiortc 1.16 + go2_webrtc_connect 0.2.1 实测可用）。

集中处理了本机实测踩到的坑：
1. 清 http_proxy —— 否则发往 192.168.123.* 的信令请求被本地代理劫持成 502。
2. 跳过已失效的 8081 旧信令，直接走 9991 加密握手。
3. make_local_request 加 timeout —— 避免 9991 偶发挂起时同步阻塞事件循环。
4. 【核心竞态修复】预置 pendingRemoteDescription + 不 await setRemoteDescription：
   库在 async 的 get_answer_from_local_peer 里跑同步 requests，冻结事件循环，
   把 setLocalDescription 调度的 __connect() 挤压到 setRemoteDescription 中途
   （__remoteIce 已填、__currentRemoteDescription 未赋值）才执行，
   __remoteRtp() 读 __remoteDescription().media 抛 NoneType.media，
   ICE/DTLS/SCTP 从此永不启动、数据通道永远 connecting。
   预置 pending 让 __remoteRtp() 拿得到 media，连接即可正常建立；
   同时本机上 setRemoteDescription 会卡在 add_remote_candidates 的 gather 约
   25 秒，但数据通道在此期间已由 __connect() 启动并完成 validation，
   因此让它在后台跑、只等 data_channel_opened 即可。
5. wait_datachannel_open 换成不 sys.exit 的版本（原实现超时会打挂事件循环）。
6. 连接后打开视频通道 + 关流量节省；状态同时订 rt/sportmodestate 与
   rt/lf/sportmodestate（GO2 实测推后者）。
7. 【视频解码容错】GO2 只在约每 8 帧发一个带 SPS/PPS 的 IDR，中间的 P 帧
   送进 av.CodecContext 会抛 InvalidDataError 并把解码器置成永久错误态。
   patch H264Decoder.decode：收到 SPS+PPS 时重建 codec，未就绪时跳过 P 帧。
8. 【自己收视频轨】因 setRemoteDescription 卡住，aiortc 的 emit("track")
   永远不触发，库的 track_handler 不会执行。改为遍历 getTransceivers() 拿
   receiver.track，自己起协程循环 recv()。
"""
import asyncio
import logging
import os
import threading
import time
from typing import Callable, Optional

# ---- 坑 1：清代理 ----
for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
           "all_proxy", "ALL_PROXY"):
    os.environ.pop(_k, None)

logging.getLogger("aiortc").setLevel(logging.WARNING)
logging.getLogger("aioice").setLevel(logging.WARNING)
# go2_webrtc_driver 每收到一帧 sportmodestate/lowstate 都会 logging.info()
# 直接打到 root logger（约 20+ 条/秒），长期运行会疯狂刷盘。统一压到 WARNING，
# 只保留真正的告警；诊断时把这里改回 INFO 即可。
logging.getLogger().setLevel(logging.WARNING)

import requests as _requests
import go2_webrtc_driver.unitree_auth as _ua
from go2_webrtc_driver.webrtc_driver import Go2WebRTCConnection, WebRTCConnectionMethod
from go2_webrtc_driver.webrtc_datachannel import WebRTCDataChannel as _DC
from go2_webrtc_driver.constants import RTC_TOPIC, SPORT_CMD
from aiortc.rtcpeerconnection import RTCPeerConnection as _PC
from aiortc import sdp as _sdp

# ---- 坑 2：跳过 8081 旧信令 ----
_ua.send_sdp_to_local_peer_old_method = lambda ip, sdp: None

# ---- 坑 3：本地信令请求加超时（必须保持同步，改异步会破坏 aiortc 时序）----
def _make_local_request(path, body=None, headers=None, timeout=8):
    try:
        response = _requests.post(url=path, data=body, headers=headers, timeout=timeout)
        response.raise_for_status()
        return response if response.status_code == 200 else None
    except _requests.exceptions.RequestException as e:
        logging.getLogger().warning("本地信令请求失败: %s", e)
        return None


_ua.make_local_request = _make_local_request

# ---- 坑 4：核心竞态修复 ----
_orig_set_remote = _PC.setRemoteDescription
_orig_connect = _PC._RTCPeerConnection__connect
_pending_tasks = set()


def _track(t):
    _pending_tasks.add(t)
    t.add_done_callback(_pending_tasks.discard)


async def _set_remote(self, desc):
    if desc.type == "answer":
        try:
            parsed = _sdp.SessionDescription.parse(desc.sdp)
            parsed.type = "answer"
            # __remoteDescription() = pending or current，让中途执行的 __connect()
            # 在 __remoteRtp() 里能拿到 .media，不再崩在 NoneType.media
            self._RTCPeerConnection__pendingRemoteDescription = parsed
        except Exception as e:
            logging.getLogger().warning("预置 pendingRemoteDescription 失败: %s", e)

    # 不 await 原始实现：本机实测它会卡在 add_remote_candidates 的 gather 约 25s。
    _track(asyncio.ensure_future(_orig_set_remote(self, desc)))

    # 让后台任务先跑到第一个 await（1050 的 gather），此时 961-983 行的
    # __remoteIce / __remoteDtls 已填充完毕。
    await asyncio.sleep(0)

    # 显式补一次完整 __connect()：因为原始 setRemoteDescription 卡在 gather，
    # 1057 行的第二次调度永远到不了；而 setLocalDescription 调度的那次又因
    # 上面这次让出而提前空跑了。必须自己触发，ICE/DTLS/SCTP 才会启动。
    _track(asyncio.ensure_future(_orig_connect(self)))


_PC.setRemoteDescription = _set_remote

# ---- 坑 5：不 sys.exit 的等待 ----
async def _wait_open(self, timeout=20):
    t0 = time.time()
    while not self.data_channel_opened:
        if time.time() - t0 > timeout:
            return False
        await asyncio.sleep(0.1)
    return True


_DC.wait_datachannel_open = _wait_open

# ---- 坑 8：GO2 视频流缺参数集的容错 ----
# 机器人在相邻两个 IDR 之间只发 NAL type 1 的 P 帧（不带 SPS/PPS，约每 8 帧
# 一个 IDR）。把这些帧送进 av.CodecContext 会抛 InvalidDataError 并把解码器
# 置成永久错误态，导致后面带 SPS/PPS 的合法 IDR 也解不出帧（实测把同一个
# IDR 独立交给 PyAV 可正常解出 1280x720）。
# 做法：解码器拿到参数集前跳过 P 帧；收到 SPS/PPS 时重建解码器。
import av as _av
from aiortc.codecs.h264 import H264Decoder as _H264Decoder

_orig_h264_decode = _H264Decoder.decode


def _h264_decode_safe(self, encoded_frame):
    d = encoded_frame.data
    nals = {d[i + 4] & 0x1F for i in range(len(d) - 4)
            if d[i:i + 4] == b"\x00\x00\x00\x01"}
    has_params = {7, 8} <= nals
    ready = getattr(self, "_go2_ready", False)
    if has_params:
        self.codec = _av.CodecContext.create("h264", "r")
        self._go2_ready = True
        ready = True
    if not ready:
        return []
    try:
        return _orig_h264_decode(self, encoded_frame)
    except Exception:
        self._go2_ready = False
        self.codec = _av.CodecContext.create("h264", "r")
        return []


_H264Decoder.decode = _h264_decode_safe

ROBOT_IP = "192.168.123.161"


class Go2Link:
    """同步封装：内部跑一个后台 asyncio 事件循环，供 Tkinter 等主线程调用。"""

    def __init__(self, ip: str = ROBOT_IP):
        self.ip = ip
        self.conn: Optional[Go2WebRTCConnection] = None
        self.loop = asyncio.new_event_loop()

        def _loop_exc(loop, ctx):
            exc = ctx.get("exception")
            if isinstance(exc, asyncio.CancelledError):
                return
            logging.getLogger().warning("事件循环异常: %s %r",
                                        ctx.get("message"), exc)

        self.loop.set_exception_handler(_loop_exc)
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(2)

        # 状态
        self.state = {}                       # 运动状态 sportmodestate
        self.low = {}                        # lowstate（含电量）
        self.frame = None                    # 最新一帧 ndarray(bgr24)
        self.frame_time = 0.0
        self.frame_count = 0
        self.track_seen = 0
        self.connected = False
        self.video_error = None
        self._frame_lock = threading.Lock()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        self.loop.run_forever()

    def _coro(self, coro, timeout=15):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout)

    # ---------- 连接 ----------
    def connect(self, retries=2, timeout=20) -> bool:
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                return self._coro(self._connect_once(), timeout)
            except BaseException as e:  # 库内部失败时会 sys.exit(1) -> SystemExit
                last_err = "%s: %s" % (type(e).__name__, e)
                print("[link] 第 %d 次连接失败: %s" % (attempt, last_err), flush=True)
                self._cleanup()
                time.sleep(1.0)
        print("[link] 连接重试耗尽: %s" % last_err, flush=True)
        return False

    def _cleanup(self):
        try:
            self._coro(self._disconnect(), 6)
        except Exception:
            pass
        self.conn = None
        self.connected = False

    async def _connect_once(self):
        conn = Go2WebRTCConnection(WebRTCConnectionMethod.LocalSTA, ip=self.ip)
        self.conn = conn  # 先挂上，失败时 _cleanup 才能 close 掉半初始化的 pc
        await conn.connect()

        if not conn.datachannel.data_channel_opened:
            raise RuntimeError("数据通道未在超时内打开（validation 未完成）")

        self.connected = True

        # 坑 9：原始 setRemoteDescription 卡在 add_remote_candidates 的 gather，
        # 1053 行的 emit("track") 永远到不了，库的 on_track / track_handler
        # 不会触发，解码出的帧全堆在队列里没人取。
        # 直接从 transceiver 拿 RemoteStreamTrack，自己循环 recv() 收帧。
        async def consume_video(track):
            self.track_seen += 1
            while True:
                try:
                    f = await track.recv()
                except Exception as e:
                    self.video_error = "%s: %s" % (type(e).__name__, e)
                    return
                try:
                    arr = f.to_ndarray(format="bgr24")
                    with self._frame_lock:
                        self.frame = arr
                        self.frame_time = time.time()
                        self.frame_count += 1
                except Exception as e:
                    self.video_error = "帧转换: %s" % e

        for _t in conn.pc.getTransceivers():
            _trk = getattr(_t.receiver, "track", None)
            if _t.kind == "video" and _trk is not None:
                _track(asyncio.ensure_future(consume_video(_trk)))

        # 状态订阅
        # GO2 实测推 rt/lf/sportmodestate，部分固件用 rt/sportmodestate，两个都订
        for _topic in (RTC_TOPIC["SPORT_MOD_STATE"],
                       RTC_TOPIC["LF_SPORT_MOD_STATE"]):
            conn.datachannel.pub_sub.subscribe(
                _topic, lambda m: self.state.update(m.get("data") or {}))
        conn.datachannel.pub_sub.subscribe(
            RTC_TOPIC["LOW_STATE"],
            lambda m: self.low.update(m.get("data") or {}),
        )

        # 坑 7：打开视频 + 关流量节省
        try:
            conn.video.switchVideoChannel(True)
        except Exception as e:
            self.video_error = "switchVideoChannel: %s" % e
        try:
            await conn.datachannel.disableTrafficSaving(True)
        except Exception as e:
            self.video_error = "disableTrafficSaving: %s" % e

        return True

    # ---------- 视频 ----------
    def get_frame(self):
        with self._frame_lock:
            return self.frame

    # ---------- 运动指令 ----------
    def sport(self, api_id: int, parameter: dict = None, timeout=5):
        payload = {"api_id": api_id}
        if parameter is not None:
            payload["parameter"] = parameter
        return self._coro(
            self.conn.datachannel.pub_sub.publish_request_new(
                RTC_TOPIC["SPORT_MOD"], payload),
            timeout,
        )

    def _post_nowait(self, options: dict):
        """把一条 request 直接 send 出去，不注册/等待 response future。

        publish_request_new 内部 return await future：一旦某次响应丢失就会卡到
        timeout(5s)，把 10Hz 控制循环拖死。这里复刻它的 payload 构造，改走
        publish_without_callback（纯 channel.send），发射即走。
        """
        import json as _json
        import random as _random
        from go2_webrtc_driver.constants import DATA_CHANNEL_TYPE

        gen_id = int(time.time() * 1000) % 2147483648 + _random.randint(0, 1000)
        payload = {
            "header": {"identity": {
                "id": options.get("id", gen_id),
                "api_id": options["api_id"],
            }},
            "parameter": "",
        }
        if options.get("parameter") is not None:
            p = options["parameter"]
            payload["parameter"] = p if isinstance(p, str) else _json.dumps(p)

        # channel.send 必须在后台 loop 线程里调用（aiortc 非线程安全）
        async def _send():
            try:
                self.conn.datachannel.pub_sub.publish_without_callback(
                    RTC_TOPIC["SPORT_MOD"], payload,
                    DATA_CHANNEL_TYPE["REQUEST"])
            except Exception as e:
                logging.getLogger().warning("nowait 发送失败: %s", e)

        try:
            asyncio.run_coroutine_threadsafe(_send(), self.loop)
        except Exception as e:
            logging.getLogger().warning("nowait 提交失败: %s", e)

    def sport_nowait(self, api_id: int, parameter: dict = None):
        """发射即走的运动/动作指令，不等响应，适合 10Hz 高频重发。"""
        if not self.is_alive():
            return
        options = {"api_id": api_id}
        if parameter is not None:
            options["parameter"] = parameter
        self._post_nowait(options)

    def move_nowait(self, vx: float, vy: float, vyaw: float):
        self.sport_nowait(SPORT_CMD["Move"], {"x": vx, "y": vy, "z": vyaw})

    def stop_nowait(self):
        self.sport_nowait(SPORT_CMD["StopMove"], None)

    def move(self, vx: float, vy: float, vyaw: float, timeout=5):
        return self.sport(SPORT_CMD["Move"], {"x": vx, "y": vy, "z": vyaw}, timeout)

    def stop(self, timeout=5):
        return self.sport(SPORT_CMD["StopMove"], None, timeout)

    def stand_up(self, timeout=5):
        return self.sport(SPORT_CMD["StandUp"], None, timeout)

    def stand_down(self, timeout=5):
        return self.sport(SPORT_CMD["StandDown"], None, timeout)

    def balance_stand(self, timeout=5):
        return self.sport(SPORT_CMD["BalanceStand"], None, timeout)

    def damp(self, timeout=5):
        return self.sport(SPORT_CMD["Damp"], None, timeout)

    def recovery(self, timeout=5):
        return self.sport(SPORT_CMD["RecoveryStand"], None, timeout)

    # ---------- 状态 ----------
    def battery(self):
        bms = self.low.get("bms_state") or {}
        return bms.get("soc") or self.low.get("soc")

    def mode(self):
        return self.state.get("mode")

    def status(self) -> dict:
        """给前端轮询用的状态快照（纯读，不阻塞事件循环）。"""
        imu = self.state.get("imu_state") or {}
        low_imu = self.low.get("imu_state") or {}
        bms = self.low.get("bms_state") or {}
        return {
            "connected": self.is_alive(),
            "battery": self.battery(),
            "mode": self.mode(),
            "gait": self.state.get("gait_type"),
            "velocity": self.state.get("velocity"),
            "frame_count": self.frame_count,
            "track_seen": self.track_seen,
            "frame_age": (round(time.time() - self.frame_time, 2)
                          if self.frame_time else None),
            "video_error": self.video_error,
            # ---- 加装机械臂后做负载/失稳监控用的字段 ----
            "rpy": imu.get("rpy") or low_imu.get("rpy"),
            "body_height": self.state.get("body_height"),
            "foot_force": self.low.get("foot_force") or self.state.get("foot_force"),
            "power_v": self.low.get("power_v"),
            "current": bms.get("current"),
            "motors": self._motor_summary(),
        }

    def is_alive(self, frame_timeout=3.0):
        """真实连通性判断，而不是一个只会置 True 的标志。

        之前 self.connected 只在 connect() 成功后置 True，物理断线
        （拔网线 / 机器人关机）后永远保持 True，前端会误以为还能控制——
        加装机械臂后这是很危险的假象。这里用「PC 连接状态 + 最近是否还在收帧」
        双重判断：数据通道断了或超过 frame_timeout 没有新视频帧，就算离线。
        """
        if not self.connected or not self.conn:
            return False
        try:
            pc = self.conn.pc
            state = getattr(pc, "connectionState", None)
            if state in ("failed", "closed", "disconnected"):
                return False
        except Exception:
            pass
        # 视频帧是持续到达的，停帧是断线最灵敏的信号
        if self.frame_time and (time.time() - self.frame_time) > frame_timeout:
            return False
        return True

    def _motor_summary(self):
        """电机温度摘要：加装机械臂后负重上升，电机温度是最灵敏的过载信号。"""
        ms = self.low.get("motor_state") or []
        temps = [m["temperature"] for m in ms
                 if isinstance(m.get("temperature"), (int, float))
                 and m["temperature"] > 0]
        if not temps:
            return None
        return {"count": len(temps), "max": max(temps),
                "avg": round(sum(temps) / len(temps), 1)}

    # ---------- 负载 / 姿态监控（加装机械臂后使用）----------
    def load_watch(self, roll_limit=12.0, pitch_limit=12.0,
                   force_ratio_limit=1.35):
        """评估当前是否适合承载机械臂作业。

        判据不是“称重量”，而是三件事：
          1. 机身姿态角 —— 臂伸出去后重心偏移会先表现成俯仰/横滚角变化，
             超过阈值说明已经接近倾覆边缘（比等到翻倒再反应早得多）。
          2. 足端支撑力分布 —— 单侧占比过高说明重心严重偏向一侧。
          3. 电机温度 —— 负重上升后关节电机持续出力，温度是最灵敏的过载信号。

        返回 dict，ok=False 时应立即收臂或停止。
        """
        import math
        rpy = (self.state.get("imu_state") or {}).get("rpy") \
            or (self.low.get("imu_state") or {}).get("rpy")
        if not rpy or len(rpy) < 3:
            return {"ok": None, "reason": "姿态数据未就绪"}

        roll, pitch = math.degrees(rpy[0]), math.degrees(rpy[1])
        ff = self.low.get("foot_force") or []
        ff = [f for f in ff if isinstance(f, (int, float))]
        total = sum(ff) if ff else 0
        imbalance = None
        if len(ff) == 4 and total > 0:
            # 左右两足占比，0.5 表示完全均衡
            left = (ff[0] + ff[1]) / total if total else 0
            imbalance = round(max(left, 1 - left), 3)

        motors = self._motor_summary()
        max_temp = motors["max"] if motors else None

        problems = []
        if abs(roll) > roll_limit:
            problems.append("横滚 %.1f° 超限(%.0f°)" % (roll, roll_limit))
        if abs(pitch) > pitch_limit:
            problems.append("俯仰 %.1f° 超限(%.0f°)" % (pitch, pitch_limit))
        if imbalance is not None and imbalance > force_ratio_limit / 2:
            problems.append("左右受力不均 %.0f%%" % (imbalance * 100))
        if max_temp is not None and max_temp >= 75:
            problems.append("电机温度 %d°C 偏高" % max_temp)

        return {
            "ok": not problems,
            "roll_deg": round(roll, 2),
            "pitch_deg": round(pitch, 2),
            "foot_force": ff,
            "imbalance": imbalance,
            "max_motor_temp": max_temp,
            "body_height": self.state.get("body_height"),
            "problems": problems,
            "reason": "；".join(problems) if problems else "姿态与负载正常",
        }

    # ---------- 关闭 ----------
    def close(self):
        try:
            self._coro(self._disconnect(), 5)
        except Exception:
            pass

    async def _disconnect(self):
        if self.conn:
            await self.conn.disconnect()
        self.connected = False
