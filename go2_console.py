# -*- coding: utf-8 -*-
"""
GO2 浏览器控制台 —— 网线直连下的实时视频 + 键盘操控（零额外安装）。

复用已跑通的 go2_link.Go2Link + 环境里现成的 flask / Pillow / numpy，
不需要 tkinter / OpenCV / PyQt。启动后自动打开浏览器：

    ./.venv/Scripts/python.exe go2_console.py
    ./.venv/Scripts/python.exe go2_console.py --port 8080 --no-browser
    ./.venv/Scripts/python.exe go2_console.py --host 0.0.0.0   # 允许同网段其他设备访问

链路：
    浏览器 --(HTTP /api/keys, 每 100ms 全量上报)--> 本进程 --(10Hz Move)--> GO2
    GO2 --(WebRTC H264)--> go2_link 最新帧 --(JPEG 缓存 / MJPEG)--> 浏览器 <img>

安全设计（重要，机器狗会真实走动）：
    1. 前端每 100ms 上报「当前按住的键」全量集合，同时兼作心跳；
       后端看门狗超过 1.0s 收不到心跳就清空按键并连发 StopMove。
       浏览器卡死 / 切走 / 断网 / 关标签页都不会让狗一直走。
    2. 松键 100ms 内自动 StopMove；失焦 / 页面隐藏立即松键。
    3. 空格 = 急停；红色急停按钮；页面卸载用 sendBeacon 再发一次 StopMove。
    4. 默认速度很保守（0.35 m/s），速度档最高 1.6 倍。
    5. 进程退出（Ctrl+C / atexit）时也会 stop + disconnect。
"""
import argparse
import atexit
import io
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
import webbrowser

from flask import Flask, Response, jsonify, request
from PIL import Image, ImageDraw

from go2_link import Go2Link, SPORT_CMD

# ---------------------------------------------------------------- 全局状态
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.WARNING)

link: Go2Link = None
RUN = threading.Event()          # set() == 运行中

_state_lock = threading.Lock()
held = set()                     # 前端上报的按键 code 集合
speed_scale = 1.0                # 速度档倍率
last_heartbeat = 0.0             # 最近一次 /api/keys 时间
moving = False                   # 当前是否在下发 Move
last_cmd_vel = (0.0, 0.0, 0.0)  # 最近下发的 (vx, vy, vyaw)
_watchdog_fired = False

# ---- 自动重连：网页常驻，狗上线(WiFi 连上/开机)后自动连，无需手动重启程序 ----
GO2_IP = "192.168.12.1"
LINK_LOCK = threading.Lock()          # 保护全局 link 的替换
_reconnect_busy = False               # 防止并发重连
_last_reconnect_try = 0.0             # 上次尝试时间戳，做节流
RECONNECT_INTERVAL = 5.0              # 断线时探测间隔(秒)

# 定量位移任务：{键, 到期时间戳}。到点由控制循环自动清除，复用同一看门狗。
_timed_key = {"code": None, "until": 0.0}
DIRECTION_KEYS = {"w": "KeyW", "s": "KeyS", "a": "KeyA", "d": "KeyD",
                  "q": "KeyQ", "e": "KeyE",
                  "forward": "KeyW", "back": "KeyS", "left": "KeyA",
                  "right": "KeyD", "turn_left": "KeyQ", "turn_right": "KeyE"}
MOVE_FOR_MAX = 5.0  # 单次定量位移最长 5 秒，防失控

_jpeg = None                     # 最新一帧 JPEG（多客户端共享，只编码一次）
_jpeg_lock = threading.Lock()

# 保守的基础速度（GO2 Move 参数单位 m/s、rad/s）
VX = 0.35
VY = 0.35
VYAW = 0.6
# 浏览器在标签页失焦/后台时会把 setInterval 降频到 ~1000ms，
# 1.0s 太贴边会误判"失联"把按住的按键清掉（换网开 WLAN 面板时必现）。
# 放宽到 3s：既能容忍浏览器节流，切走页面后也最多 3s 自动停，仍安全。
HEARTBEAT_TIMEOUT = 3.0
CONTROL_HZ = 10

ACTIONS = {
    "stand_up": SPORT_CMD["StandUp"],
    "stand_down": SPORT_CMD["StandDown"],
    "balance_stand": SPORT_CMD["BalanceStand"],
    "recovery": SPORT_CMD["RecoveryStand"],
    "sit": SPORT_CMD["Sit"],
    "damp": SPORT_CMD["Damp"],
    "hello": SPORT_CMD["Hello"],
}

# ---------------------------------------------------------------- 机械臂转发层（路线 B）
# 浏览器只访问本控制台，由它把 /api/arm/* 反向代理到树莓派上的 arm_bridge.py。
# 好处：浏览器无需直连树莓派、无 CORS、手机/电脑只记一个地址；
#       GO2 控制与机械臂控制在同一页面、同一安全模型下。
ARM_HOST = "192.168.12.101"      # 树莓派在狗热点 15729 的 WiFi(wlan0) 地址（单 WiFi 场景）
ARM_PORT = 8090                  # arm_bridge.py 监听端口
ARM_TIMEOUT = 3.0                # 代理超时，避免树莓派不可达时拖慢控制台


# ---------------------------------------------------------------- 占位图
def _placeholder():
    img = Image.new("RGB", (640, 360), (24, 30, 41))
    d = ImageDraw.Draw(img)
    d.text((24, 168), "Waiting for GO2 video ...", fill=(150, 163, 184))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=75)
    return buf.getvalue()


_jpeg = _placeholder()

# ---------------------------------------------------------------- 后台线程
def control_loop():
    """10Hz：按键集合 -> Move；松键 / 心跳超时 -> StopMove。"""
    global moving, last_cmd_vel, _watchdog_fired
    tick = 1.0 / CONTROL_HZ
    next_t = time.time()
    while RUN.is_set():
        now = time.time()
        with _state_lock:
            keys = set(held)
            scale = speed_scale
            hb = last_heartbeat

        # --- 看门狗 1：前端失联即停 ---
        if now - hb > HEARTBEAT_TIMEOUT:
            if keys:
                with _state_lock:
                    held.clear()
            if moving or not _watchdog_fired:
                link.stop_nowait()
                link.stop_nowait()
                moving = False
                last_cmd_vel = (0.0, 0.0, 0.0)
                _watchdog_fired = True
                logging.warning("心跳超时(%.1fs)，已自动停止运动", now - hb)
            keys = set()
        else:
            _watchdog_fired = False

        # --- 看门狗 2：机器人掉线即清状态 ---
        # 物理断线（拔网线/关机）时 WebRTC 不一定立刻报错，
        # 必须自己判定，否则界面会显示「已连接」但指令全石沉大海。
        if not link.is_alive():
            if moving or keys:
                with _state_lock:
                    held.clear()
                moving = False
                last_cmd_vel = (0.0, 0.0, 0.0)
                logging.warning("检测到机器人离线，已停止下发指令")
            next_t += tick
            time.sleep(max(0.0, next_t - time.time()))
            continue

        # --- 定量位移：到点自动清除定时键（无论前端是否还在发心跳） ---
        now_t = time.time()
        with _state_lock:
            tk_code = _timed_key["code"]
            if tk_code and now_t >= _timed_key["until"]:
                held.discard(tk_code)
                _timed_key["code"] = None
                _timed_key["until"] = 0.0
                keys.discard(tk_code)
                logging.info("定量位移到时，已自动停止")

        # --- 按键 -> 速度 ---
        vx = vy = vyaw = 0.0
        if "KeyW" in keys or "ArrowUp" in keys:
            vx += VX
        if "KeyS" in keys or "ArrowDown" in keys:
            vx -= VX
        if "KeyA" in keys or "ArrowLeft" in keys:
            vy += VY
        if "KeyD" in keys or "ArrowRight" in keys:
            vy -= VY
        if "KeyQ" in keys:
            vyaw += VYAW
        if "KeyE" in keys:
            vyaw -= VYAW
        vx, vy, vyaw = vx * scale, vy * scale, vyaw * scale

        if vx or vy or vyaw:
            link.move_nowait(vx, vy, vyaw)
            moving = True
            last_cmd_vel = (vx, vy, vyaw)
        elif moving:
            link.stop_nowait()
            moving = False
            last_cmd_vel = (0.0, 0.0, 0.0)

        next_t += tick
        time.sleep(max(0.0, next_t - time.time()))


def video_pump():
    """把 go2_link 的最新 BGR 帧编码成 JPEG，供 MJPEG 生成器共享。"""
    global _jpeg
    last_ft = -1.0
    while RUN.is_set():
        try:
            f = link.get_frame()
            ft = link.frame_time
            if f is not None and ft != last_ft:
                last_ft = ft
                rgb = f[:, :, ::-1].copy()      # BGR -> RGB，且变连续
                img = Image.fromarray(rgb)
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=82)
                with _jpeg_lock:
                    _jpeg = buf.getvalue()
        except Exception as e:
            logging.warning("JPEG 编码失败: %s", e)
        time.sleep(1.0 / 25.0)


def _dog_reachable(ip, port=9991, timeout=0.6):
    """TCP 探测狗的 WebRTC 信令端口，判断狗是否开机/同网段可达。"""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def try_reconnect(force=False):
    """在后台建立到 GO2 的新连接并原子替换全局 link。返回是否成功。
    用新的 Go2Link 实例：旧实例的事件循环/连接难以安全复用。
    """
    global link, _reconnect_busy, _last_reconnect_try
    with LINK_LOCK:
        if _reconnect_busy:
            return False
        now = time.time()
        if not force and (now - _last_reconnect_try) < RECONNECT_INTERVAL:
            return False
        # 已经在线就不重复连
        try:
            if link is not None and link.is_alive():
                return True
        except Exception:
            pass
        _last_reconnect_try = now
        _reconnect_busy = True

    success = False
    new_link = None
    try:
        if not _dog_reachable(GO2_IP):
            print("[reconnect] 狗 %s:9991 不可达，跳过（未开机/未连 WiFi）" % GO2_IP,
                  flush=True)
            return False
        print("[reconnect] 探测到狗上线，正在连接 %s ..." % GO2_IP, flush=True)
        new_link = Go2Link(ip=GO2_IP)
        ok = new_link.connect(retries=2, timeout=15)
        if ok:
            with LINK_LOCK:
                old = link
                link = new_link            # 原子替换，control/video 线程自动读到新实例
            success = True
            try:
                if old is not None:
                    old.close()
            except Exception:
                pass
            print("[reconnect] ✔ 已连接 GO2，数据通道: %s" %
                  (getattr(new_link.conn.datachannel, "data_channel_opened", "?")
                   if new_link.conn else "?"), flush=True)
        else:
            print("[reconnect] ✘ 连接失败，稍后自动重试", flush=True)
    except Exception as e:
        logging.warning("自动重连异常: %s %s", type(e).__name__, e)
    finally:
        if new_link is not None and not success:
            try:
                new_link.close()
            except Exception:
                pass
        with LINK_LOCK:
            _reconnect_busy = False
    return success


def connection_guard():
    """守护线程：断线时每 5s 探测狗是否上线，上线即自动重连。
    狗关机/未连 WiFi 时零副作用，用户连上狗热点后无需手动重启程序。
    """
    global last_heartbeat
    while RUN.is_set():
        alive = False
        try:
            alive = link.is_alive() if link is not None else False
        except Exception:
            pass
        if not alive:
            try_reconnect()
        # 维持心跳基线，避免狗刚连上时控制循环误判前端失联
        with _state_lock:
            if last_heartbeat == 0.0:
                last_heartbeat = time.time()
        time.sleep(1.0)


def mjpeg_stream():
    """multipart/x-mixed-replace 推流；无新帧时重发上一帧保持连接。"""
    while RUN.is_set():
        with _jpeg_lock:
            data = _jpeg
        if data:
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n"
                b"Content-Length: " + str(len(data)).encode() + b"\r\n"
                b"Cache-Control: no-store\r\n\r\n" + data + b"\r\n"
            )
        time.sleep(1.0 / 20.0)


# ---------------------------------------------------------------- 路由
@app.route("/")
def index():
    # 禁缓存：Edge --app 模式会强缓存 HTML，导致改版后仍显示旧界面。
    # 每次都带 no-store，确保重开窗口/刷新即拿到最新版。
    resp = app.make_response(HTML)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@app.route("/video_feed")
def video_feed():
    return Response(
        mjpeg_stream(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )


@app.route("/api/keys", methods=["POST"])
def api_keys():
    """前端每 100ms 全量上报按住的键，同时兼作心跳。"""
    global last_heartbeat
    data = request.get_json(silent=True) or {}
    ks = data.get("keys", [])
    if not isinstance(ks, list):
        ks = []
    with _state_lock:
        held.clear()
        held.update(str(k) for k in ks)
        # 定量位移的定时键不能被前端全量上报冲掉；只要没到期就补回。
        if _timed_key["code"] and time.time() < _timed_key["until"]:
            held.add(_timed_key["code"])
        last_heartbeat = time.time()
    return jsonify(ok=True)


@app.route("/api/cmd", methods=["POST"])
def api_cmd():
    global speed_scale
    data = request.get_json(silent=True) or {}
    cmd = str(data.get("cmd", ""))

    if cmd == "estop" or cmd == "stop":
        with _state_lock:
            held.clear()
            _timed_key["code"] = None
            _timed_key["until"] = 0.0
        link.stop_nowait()
        link.stop_nowait()
        return jsonify(ok=True, cmd=cmd, note="已清空按键并停止")

    if cmd == "move_for":
        # 定量位移：把一个方向键注入 held 集合，到 seconds 后由控制循环
        # 自动清除。复用既有 10Hz 循环与看门狗；时长上限 5s 防失控。
        direction = str(data.get("dir", "")).lower()
        code = DIRECTION_KEYS.get(direction)
        if not code:
            return jsonify(ok=False, cmd=cmd,
                           error="未知方向 %s（可用 w/s/a/d/q/e）" % direction), 400
        try:
            seconds = float(data.get("seconds", 0.5))
        except (TypeError, ValueError):
            return jsonify(ok=False, cmd=cmd, error="seconds 必须是数字"), 400
        if seconds <= 0 or seconds > MOVE_FOR_MAX:
            return jsonify(ok=False, cmd=cmd,
                           error="seconds 超出范围 (0, %.1f]" % MOVE_FOR_MAX), 400
        with _state_lock:
            held.add(code)
            _timed_key["code"] = code
            _timed_key["until"] = time.time() + seconds
            last_heartbeat = time.time()   # 续一次心跳，避免刚注入就被看门狗清掉
        return jsonify(ok=True, cmd=cmd, direction=direction, code=code,
                       seconds=seconds, note="定量位移已注入，到时自动停止")

    if cmd == "speed":
        try:
            v = float(data.get("value", 1.0))
        except (TypeError, ValueError):
            v = 1.0
        v = max(0.3, min(1.8, v))
        with _state_lock:
            speed_scale = v
        return jsonify(ok=True, cmd=cmd, value=v)

    if cmd in ACTIONS:
        # 离散动作不频繁，用同步 sport() 拿回 code=0 供前端显示
        try:
            r = link.sport(ACTIONS[cmd], None, timeout=3)
            status = (r or {}).get("header", {}).get("status", {}) \
                if isinstance(r, dict) else {}
            return jsonify(ok=True, cmd=cmd, code=status.get("code"),
                           raw=str(r)[:300])
        except Exception as e:
            return jsonify(ok=False, cmd=cmd, error="%s: %s" %
                           (type(e).__name__, e)), 200

    return jsonify(ok=False, error="unknown cmd: %s" % cmd), 400


@app.route("/api/status")
def api_status():
    s = link.status() if link else {}
    with _state_lock:
        s["speed_scale"] = speed_scale
        s["held"] = sorted(held)
        hb = last_heartbeat
    s["cmd_vel"] = [round(x, 3) for x in last_cmd_vel]
    s["heartbeat_age"] = round(time.time() - hb, 2)
    with LINK_LOCK:
        s["reconnecting"] = bool(_reconnect_busy)
    return jsonify(s)


@app.route("/api/reconnect", methods=["POST"])
def api_reconnect():
    """手动触发重连（页面「重连」按钮）。异步执行，避免卡住请求。"""
    already = False
    with LINK_LOCK:
        already = _reconnect_busy
    if already:
        return jsonify(ok=True, started=False, note="正在重连中，请稍候")
    threading.Thread(target=try_reconnect, kwargs={"force": True},
                     name="reconnect-manual", daemon=True).start()
    return jsonify(ok=True, started=True, note="已开始连接 GO2")


# ---------------------------------------------------------------- 机械臂反向代理
# 只放行固定动作，避免任意路径转发；树莓派不可达时返回 offline 而非 500。
ARM_GET_ACTIONS = {"state", "health"}
ARM_POST_ACTIONS = {"arm", "disarm", "estop", "jog", "move", "trajectory",
                    "rotate", "grip", "home", "read", "cmd", "rescan"}


def _arm_offline(action, err):
    return jsonify(ok=False, action=action, offline=True,
                   controller="offline", armed=False,
                   msg="机械臂转发层不可达: %s" % err,
                   pos={"x": None, "y": None, "z": None, "rot": None, "grip": None})


@app.route("/api/arm/<path:action>", methods=["GET", "POST"])
def api_arm(action):
    action = action.strip("/").split("/")[0]
    if request.method == "GET":
        if action not in ARM_GET_ACTIONS:
            return jsonify(ok=False, error="unknown arm action: %s" % action), 400
        url = "http://%s:%d/api/arm/%s" % (ARM_HOST, ARM_PORT, action)
        req = urllib.request.Request(url, method="GET")
    else:
        if action not in ARM_POST_ACTIONS:
            return jsonify(ok=False, error="unknown arm action: %s" % action), 400
        body = request.get_json(silent=True) or {}
        url = "http://%s:%d/api/arm/%s" % (ARM_HOST, ARM_PORT, action)
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=ARM_TIMEOUT) as r:
            raw = r.read().decode("utf-8", "replace")
        return Response(raw, mimetype="application/json")
    except urllib.error.HTTPError as e:
        return _arm_offline(action, "HTTP %s" % e.code)
    except Exception as e:
        return _arm_offline(action, "%s: %s" % (type(e).__name__, e))


# ---------------------------------------------------------------- 页面
HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Unitree GO2 + 机械臂 联合控制台</title>
<style>
:root{
  --bg:#f4f5f7; --card:#fff; --line:#e6e8ec; --line-soft:#f0f1f3;
  --text:#1f2329; --muted:#8a9099; --blue:#3370ff; --blue-bg:#eaf1ff;
  --red:#e54545; --green:#22a06b; --amber:#f7b500; --amber-bg:#fffbe6;
  --radius:10px; --shadow:0 1px 2px rgba(0,0,0,.03);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-size:13px;line-height:1.5;-webkit-font-smoothing:antialiased}
button{font-family:inherit;font-size:12px;color:var(--text);cursor:pointer;
  background:#fff;border:1px solid var(--line);border-radius:6px;padding:6px 10px;transition:.12s}
button:hover{background:#f7f8fa;border-color:#d5d8dd}
button:active{transform:translateY(1px)}
button.on{background:var(--blue-bg);border-color:var(--blue);color:var(--blue)}
button:disabled{opacity:.45;cursor:not-allowed;transform:none}
input[type=text],select{font-family:inherit;font-size:12px;padding:6px 8px;border:1px solid var(--line);
  border-radius:6px;background:#fff;color:var(--text);outline:none}
.topbar{display:flex;align-items:center;gap:14px;padding:12px 20px;background:#fff;
  border-bottom:1px solid var(--line);flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px}
.brand h1{font-size:16px;font-weight:600;margin:0}
.brand .sep{width:1px;height:16px;background:var(--line)}
.tag{font-size:11px;padding:2px 8px;border-radius:20px;background:#f2f3f5;color:var(--muted)}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;vertical-align:1px}
.dot.off{background:#c4c8cf}.dot.ok{background:var(--green)}
.chips{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.chip{border:1px solid var(--line);border-radius:6px;padding:3px 9px;font-size:11px;background:#fff;color:var(--muted)}
.chip b{color:var(--text);font-weight:500}
.ip{font-size:11px;color:var(--muted)}
#reconnBtn{border:1px solid var(--line);border-radius:6px;padding:3px 10px;font-size:11px;
  background:#fff;color:var(--text);cursor:pointer}
#reconnBtn:hover{background:var(--bg);border-color:var(--accent,#2563eb)}
#reconnBtn:disabled{opacity:.5;cursor:default}
.spacer{flex:1}
.hb{font-size:11px;color:var(--muted)}.hb b{color:var(--text);font-weight:500}
.targetbar{display:flex;align-items:center;gap:12px;margin:14px 14px 0;padding:10px 14px;
  background:#fff;border:1px solid var(--line);border-radius:var(--radius);flex-wrap:wrap}
.kgrp{display:flex;align-items:center;gap:6px;font-size:11px;color:var(--muted)}
.kgrp b{color:var(--text);font-weight:500;background:#f2f3f5;border:1px solid var(--line);
  border-bottom-width:2px;border-radius:4px;padding:1px 5px;font-family:ui-monospace,Menlo,Consolas,monospace}
.kgrp.arm b{background:#e9f7f0;border-color:#bfe3d2;color:#1c8a5d}
.vline{width:1px;height:16px;background:var(--line)}
.tnote{font-size:11px;color:var(--muted)}
.estop-mini{background:var(--red);color:#fff;border-color:var(--red);font-size:11px;padding:6px 14px}
.estop-mini:hover{background:#d93b3b;border-color:#d93b3b}
.estop-mini.active{background:#7a1f1f;border-color:#7a1f1f}
.main{display:grid;grid-template-columns:minmax(380px,1.45fr) 250px 250px;gap:14px;padding:14px;align-items:start}
@media(max-width:1150px){.main{grid-template-columns:1fr 1fr}.stage{grid-column:1/-1}}
@media(max-width:720px){.main{grid-template-columns:1fr}.stage{grid-column:auto}}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow)}
.card-h{font-size:12px;font-weight:600;padding:11px 14px;border-bottom:1px solid var(--line-soft);
  display:flex;align-items:center;justify-content:space-between;gap:8px}
.card-b{padding:14px}
.stage{display:flex;flex-direction:column;gap:14px;min-width:0}
.video{height:318px;background:#171a21;border-radius:8px;position:relative;overflow:hidden;color:#8b93a3}
.video img{width:100%;height:100%;object-fit:contain;display:none}
.video.live img{display:block}
.hud{position:absolute;top:10px;left:12px;right:12px;display:flex;justify-content:space-between;
  font-size:10px;color:#c3c9d4;font-variant-numeric:tabular-nums;z-index:2;pointer-events:none}
.hud .pill{background:rgba(255,255,255,.08);border-radius:4px;padding:3px 7px}
.wait{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:12px;color:#697085}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
@media(max-width:520px){.stats{grid-template-columns:repeat(2,1fr)}}
.stat{background:#fff;border:1px solid var(--line);border-radius:8px;padding:11px 12px}
.stat .k{font-size:11px;color:var(--muted)}
.stat .v{font-size:16px;font-weight:600;margin-top:5px;font-variant-numeric:tabular-nums}
.stat .v small{font-size:11px;color:var(--muted);font-weight:400;margin-left:2px}
.safety{background:var(--amber-bg);border:1px solid #f5e2a0;border-radius:8px;padding:10px 12px;
  font-size:11px;color:#8a6d1f;line-height:1.7}
.safety b{color:#7a5c0a}
.section{margin-bottom:14px}.section:last-child{margin-bottom:0}
.s-title{font-size:11px;color:var(--muted);margin:0 0 8px;display:flex;justify-content:space-between;align-items:center}
.pad{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.pad button{padding:9px 0;text-align:center;font-size:12px;font-variant-numeric:tabular-nums;background:#fff}
.pad button.on{background:var(--blue-bg);border-color:var(--blue);color:var(--blue)}
.pad .gap{visibility:hidden;background:transparent;border-color:transparent}
.seg{display:flex;gap:6px}.seg button{flex:1;padding:6px 0}
.actions{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.actions button{padding:7px 0}
.hint{font-size:10px;color:var(--muted);line-height:1.7;margin:10px 0 0}
.readout{font-size:10px;color:var(--muted);font-variant-numeric:tabular-nums;
  background:#f7f8fa;border-radius:6px;padding:7px 9px;margin-top:10px;line-height:1.8;word-break:break-all}
.readout b{color:var(--text);font-weight:500}
.jrow{display:flex;align-items:center;gap:8px;margin-bottom:9px}
.jrow span.jn{width:34px;font-size:11px;color:var(--muted)}
.jrow .jv{width:52px;text-align:right;font-size:11px;font-variant-numeric:tabular-nums}
.grip{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.grip button{padding:9px 0}
.arm-flag{font-size:10px;padding:2px 7px;border-radius:5px}
.arm-flag.live{background:#e9f7f0;color:#1c8a5d;border:1px solid #bfe3d2}
.arm-flag.off{background:#f2f3f5;color:var(--muted);border:1px solid var(--line)}
.posebox{margin:0 14px 14px}
.p-grid{display:grid;grid-template-columns:1.2fr 1fr 1fr;gap:14px;align-items:start}
@media(max-width:1100px){.p-grid{grid-template-columns:1fr}}
.pose-list{display:flex;flex-wrap:wrap;gap:8px;max-height:196px;overflow:auto;margin-top:10px}
.pose-item{border:1px solid var(--line);border-radius:8px;padding:9px 10px;min-width:136px;background:#fff}
.pose-item .pn{font-weight:600;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:6px}
.pose-item .pn span{color:var(--muted);font-weight:400;font-size:10px}
.pose-item .pc{font-size:10px;color:var(--muted);font-variant-numeric:tabular-nums;margin-top:4px;line-height:1.6}
.pose-item .pb{display:flex;gap:5px;margin-top:8px}
.pose-item .pb button{font-size:10px;padding:3px 7px}
.tfrow{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.tfrow label{font-size:10px;color:var(--muted);display:block;margin-bottom:4px}
.tfrow select{width:100%}
.seq-list{display:flex;flex-direction:column;gap:5px;max-height:170px;overflow:auto;margin-top:6px}
.seq-item{border:1px solid var(--line);border-radius:8px;padding:7px 9px;background:#fff;cursor:pointer;font-size:12px;display:flex;align-items:center;gap:7px;user-select:none}
.seq-item.on{border-color:var(--blue);background:var(--blue-bg)}
.seq-item.missing{opacity:.55;border-style:dashed}
.seq-item .no{font-size:10px;color:var(--muted);min-width:16px;text-align:center}
.seq-item .nm{font-weight:600;flex:1}
.seq-item .xy{font-size:9px;color:var(--muted);font-variant-numeric:tabular-nums}
.seq-item .seq-del{border:none;background:transparent;color:var(--muted);font-size:16px;line-height:1;padding:0 3px;cursor:pointer}
.seq-item .seq-del:hover{color:#c0392b}
.seq-hint{font-size:10px;color:var(--muted);margin-top:8px;line-height:1.6;word-break:break-all}
.chk{display:flex;align-items:center;gap:6px;font-size:11px;color:var(--muted);margin-top:10px}
.progress{height:6px;background:#f0f1f3;border-radius:4px;overflow:hidden;margin-top:12px}
.progress i{display:block;height:100%;width:0;background:var(--blue);transition:width .06s linear}
.tfstat{font-size:10px;color:var(--muted);margin-top:7px;font-variant-numeric:tabular-nums}
.coop{margin:0 14px 14px}
.coop-grid{display:grid;grid-template-columns:1fr 1fr 300px;gap:14px}
@media(max-width:1100px){.coop-grid{grid-template-columns:1fr}}
.tasks{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.task{border:1px solid var(--line);border-radius:8px;padding:11px 12px;cursor:pointer;transition:.12s}
.task:hover{border-color:#c9d4ff;background:#fbfcff}
.task.run{border-color:var(--blue);background:var(--blue-bg)}
.task .tn{font-weight:600;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:6px}
.task .td{font-size:10px;color:var(--muted);margin-top:4px;line-height:1.6}
.steps{display:flex;flex-direction:column;gap:5px;max-height:205px;overflow:auto}
.step{display:flex;align-items:center;gap:8px;padding:6px 9px;border:1px solid var(--line-soft);
  border-radius:6px;font-size:11px;color:var(--muted)}
.step .idx{width:17px;height:17px;border-radius:50%;background:#f0f1f3;color:#9aa0a8;
  display:flex;align-items:center;justify-content:center;font-size:10px;flex:none}
.step.done{color:var(--text)}.step.done .idx{background:var(--blue-bg);color:var(--blue)}
.step.now{border-color:var(--blue);background:var(--blue-bg);color:var(--blue)}
.step.now .idx{background:var(--blue);color:#fff}
.step .who{font-size:10px;padding:1px 5px;border-radius:4px;margin-left:auto;flex:none}
.who.dog{background:#eef3ff;color:#3b6fd4}.who.arm{background:#e9f7f0;color:#1c8a5d}
.logbox{background:#171a21;border-radius:8px;padding:10px 11px;height:205px;overflow:auto;
  color:#aab2c0;font-size:10.5px;line-height:1.85;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.logbox .t{color:#5c6474}
.foot{text-align:center;color:#a3a8b0;font-size:10px;padding:2px 0 16px}
.mini{font-size:10px;color:var(--muted)}
</style>
</head>
<body>

<header class="topbar">
  <div class="brand">
    <h1>Unitree GO2 控制台</h1><span class="sep"></span><h1>机械臂控制台</h1><span class="tag">联合版 · 真实指令</span>
  </div>
  <div class="chips">
    <span class="chip" id="dogChip"><span class="dot off" id="dogDot"></span>GO2 <b id="dogState">连接中…</b></span>
    <span class="ip" id="ipLabel">192.168.12.1 · 狗热点 WiFi</span>
    <span class="chip" id="armChip"><span class="dot off" id="armDot"></span>机械臂 <b id="armState">未连接</b></span>
    <button id="reconnBtn" title="重新连接 GO2（连上狗WiFi后也可点此立即连）">⟳ 重连</button>
  </div>
  <div class="spacer"></div>
  <div class="hb">心跳 <b id="hb">--</b> s</div>
</header>

<div class="targetbar">
  <span class="kgrp">GO2 <b>W</b><b>A</b><b>S</b><b>D</b><b>Q</b><b>E</b></span>
  <span class="vline"></span>
  <span class="kgrp arm">机械臂 <b>7</b><b>8</b><b>9</b><b>4</b><b>5</b><b>6</b></span>
  <span class="vline"></span>
  <span class="tnote">两组键<b>可同时按下</b>，各控各的 · <b>1</b> 张开 / <b>3</b> 闭合夹爪 · <b>2</b> 速度 · <b>空格</b> 急停</span>
  <span class="spacer"></span>
  <button class="estop-mini" id="estopTop">■ 急停 STOP</button>
</div>

<div class="main">
  <section class="stage">
    <div class="card">
      <div class="card-h"><span>实时画面 · GO2</span><span class="mini" id="camStat">等待视频流</span></div>
      <div class="card-b" style="padding:12px">
        <div class="video" id="video">
          <img id="mjpeg" src="/video_feed" alt="GO2 video">
          <div class="hud">
            <span class="pill" id="fps">-- fps</span>
            <span class="pill" id="vel">v 0.00 / 0.00 / 0.00</span>
          </div>
          <div class="wait" id="wait">Waiting for GO2 video...</div>
        </div>
      </div>
    </div>
    <div class="stats">
      <div class="stat"><div class="k">电量 SOC</div><div class="v" id="soc">--<small>%</small></div></div>
      <div class="stat"><div class="k">运动模式 / 步态</div><div class="v" id="mode" style="font-size:14px">-- / --</div></div>
      <div class="stat"><div class="k">视频帧累计</div><div class="v" id="frames">--</div></div>
      <div class="stat"><div class="k">心跳延迟</div><div class="v" id="latency">--<small>s</small></div></div>
      <div class="stat"><div class="k">末端坐标 (mm)</div><div class="v" id="tcpStat" style="font-size:13px">--</div></div>
      <div class="stat"><div class="k">夹爪角度</div><div class="v" id="gripStat" style="font-size:14px">--</div></div>
      <div class="stat"><div class="k">联合作业</div><div class="v" id="taskStat" style="font-size:13px">空闲</div></div>
      <div class="stat"><div class="k">机械臂使能</div><div class="v" id="armGateStat" style="font-size:13px">未使能</div></div>
    </div>
    <div class="safety">
      <b>安全提示：</b>操控前确认机器人站立、场地无障碍、有人在旁看护；松开按键自动停；<b>空格</b>或急停同时切断 GO2 与机械臂；切走窗口 / 关闭页面会自动松开按键并急停。形态变换前清空机械臂活动范围内的人与障碍物。
    </div>
  </section>

  <aside class="card">
    <div class="card-h">GO2 · 移动 / 转向 <span class="mini">WASD / QE</span></div>
    <div class="card-b">
      <p class="s-title">平移 / 转向 · 按住连续移动</p>
      <div class="pad" id="dogPad">
        <button class="gap"></button><button class="mkey" data-k="w">W 前进</button><button class="gap"></button>
        <button class="mkey" data-k="a">A 左移</button><button class="mkey" data-k="s">S 后退</button><button class="mkey" data-k="d">D 右移</button>
        <button class="mkey" data-k="q">Q 左转</button><button class="gap"></button><button class="mkey" data-k="e">E 右转</button>
      </div>
      <p class="s-title" style="margin-top:14px">定量位移（点一下走一小段）</p>
      <div class="actions" id="dogNudge">
        <button data-dir="w">前进</button><button data-dir="s">后退</button><button data-dir="a">左移</button>
        <button data-dir="d">右移</button><button data-dir="q">左转</button><button data-dir="e">右转</button>
      </div>
      <p class="hint">按住 = 连续移动，松开即停 · 点「定量位移」= 走 0.5 秒</p>
      <div class="section" style="margin-top:14px">
        <p class="s-title">速度档 <span id="dogSpLabel" style="color:var(--text)">标准 ×1.0</span></p>
        <div class="seg" id="dogSpeeds">
          <button data-sp="0.5">慢 0.5x</button>
          <button class="on" data-sp="1.0">标准 1.0x</button>
          <button data-sp="1.6">快 1.6x</button>
        </div>
      </div>
      <div class="section">
        <p class="s-title">动作（真实下发）</p>
        <div class="actions" id="dogActions">
          <button data-cmd="stand_up">站起</button><button data-cmd="stand_down">趴下</button><button data-cmd="balance_stand">平衡站立</button>
          <button data-cmd="recovery">恢复站立</button><button data-cmd="sit">坐下</button><button data-cmd="damp">阻尼</button>
        </div>
      </div>
      <div class="readout" id="dogRead">速度倍率 <b id="dogSpRead">×1.0</b> · 状态取自 <b>/api/status</b></div>
    </div>
  </aside>

  <aside class="card">
    <div class="card-h">机械臂 · 夹取控制 <span class="mini">789 / 456</span></div>
    <div class="card-b">
      <div class="section">
        <span class="arm-flag off" id="armCtrl">控制器 离线</span>
        <span class="arm-flag off" id="armGate">未使能</span>
        <span class="mini" id="armTtl"></span>
      </div>
      <div class="section">
        <p class="s-title">点动 · 步长 <span id="armStepV" style="color:var(--text)">10 mm</span></p>
        <div class="pad" id="armPad">
          <button class="mkey" data-jog="y-">7 左移</button><button class="mkey" data-jog="x+">8 前伸</button><button class="mkey" data-jog="y+">9 右移</button>
          <button class="mkey" data-jog="z-">4 下降</button><button class="mkey" data-jog="x-">5 回缩</button><button class="mkey" data-jog="z+">6 上升</button>
        </div>
        <div class="seg" style="margin-top:8px">
          <button id="armStepDown">步长 −</button><button id="armStepUp">步长 +</button>
        </div>
        <div class="readout" id="armRead">X <b id="arm_x">--</b> · Y <b id="arm_y">--</b> · Z <b id="arm_z">--</b><br>底座 <b id="arm_rot">--</b> rad · 夹爪 <b id="arm_grip">--</b></div>
      </div>
      <div class="section">
        <p class="s-title">使能闸门 <span class="mini">运动前必须先使能</span></p>
        <div class="grip">
          <button id="armArm" style="border-color:#bfe3d2;color:#1c8a5d">使能控制</button>
          <button id="armDisarm" disabled>失能</button>
        </div>
      </div>
      <div class="section">
        <p class="s-title">夹爪 <span class="mini">按 1 张开 / 3 闭合</span></p>
        <div class="grip">
          <button data-grip="open">张开</button><button data-grip="close">闭合</button>
        </div>
      </div>
      <div class="section">
        <p class="s-title">位姿 / 归位</p>
        <div class="actions" style="grid-template-columns:repeat(2,1fr)" id="armMoves">
          <button id="armHome">归位 HOME</button><button id="armReadBtn">回读位置</button>
        </div>
      </div>
      <div class="section">
        <p class="s-title">底座旋转</p>
        <div class="grip">
          <button data-rot="-1">左转 ↺</button><button data-rot="1">右转 ↻</button>
        </div>
      </div>
      <div class="readout" id="arm_log">等待机械臂状态…</div>
    </div>
  </aside>
</div>

<section class="card posebox">
  <div class="card-h">机械臂 · 位置记录模式 <span class="mini">记录当前真实位置为形态，再让形态一自动变换为形态二</span></div>
  <div class="card-b p-grid">
    <div>
      <p class="s-title">记录当前形态（读取真实末端坐标）</p>
      <div style="display:flex;gap:8px">
        <input type="text" id="poseName" placeholder="形态名称（留空自动命名）" style="flex:1;min-width:0">
        <button id="poseRecord">● 记录</button>
      </div>
      <p class="s-title" style="margin-top:12px">已保存形态 <span id="poseCount" class="mini">0 个</span></p>
      <div class="pose-list" id="poseList"><span class="mini" style="padding:14px 2px">还没有形态，先把机械臂移到目标位置再点「记录」</span></div>
      <div class="seg" style="margin-top:10px"><button id="poseClear">清空形态</button></div>
    </div>
    <div>
      <p class="s-title">形态动作序列（真实轨迹下发）</p>
      <div class="mini" style="line-height:1.6">点形态加入动作列表（按加入顺序执行），点 × 手动移除；开启循环后跑完一圈从头再来。列表与形态会自动保存，重启不丢。</div>
      <div class="seq-list" id="seqList"></div>
      <div class="seg" style="margin-top:8px"><button id="seqAll">全选</button><button id="seqNone">全不选</button></div>
      <div class="seq-hint" id="seqHint">序列：--</div>
      <div class="jrow" style="margin-top:12px">
        <span class="jn">点间隔</span><input type="range" id="tfSpeed" min="2" max="50" value="6"><span class="jv" id="tfSpeedV">60 ms</span>
      </div>
      <label class="chk"><input type="checkbox" id="tfLoop" checked> 循环序列（跑完一圈从头再来）</label>
      <label class="chk"><input type="checkbox" id="arrEnable" checked> 每段到位后再继续（物理回读确认，推荐）</label>
      <div class="jrow" style="margin-top:8px">
        <span class="jn">到位容差</span><input type="number" id="arrTol" min="1" max="30" value="3" style="width:52px"><span class="mini">mm</span>
        <span class="jn" style="margin-left:10px">最长等待</span><input type="number" id="arrTimeout" min="3" max="60" value="8" style="width:52px"><span class="mini">s</span>
      </div>
      <div class="seg" style="margin-top:12px">
        <button id="tfStart" style="background:var(--blue-bg);border-color:var(--blue);color:var(--blue)">▶ 开始变换</button>
        <button id="tfStop">停止</button>
      </div>
      <div class="progress"><i id="tfBar"></i></div>
      <div class="tfstat" id="tfStat">就绪 · 加入至少 2 个动作后开始（需先使能）</div>
    </div>
    <div>
      <p class="s-title">变换过程</p>
      <div class="readout" id="tfRead" style="margin-top:0">起始 <b>--</b><br>目标 <b>--</b><br>进度 <b>0%</b></div>
      <p class="s-title" style="margin-top:14px">形态数据（末端坐标 / 夹爪）</p>
      <div class="readout" id="poseData" style="margin-top:0">尚未记录形态</div>
    </div>
  </div>
</section>

<section class="card coop">
  <div class="card-h">联合作业 · 狗与臂协同序列 <span class="mini">点击任务查看步骤，可单步或自动运行（每步下发真实指令）</span></div>
  <div class="card-b coop-grid">
    <div>
      <p class="s-title">任务模板</p>
      <div class="tasks">
        <div class="task run" data-task="pick">
          <div class="tn">接近并夹取 <button class="runBtn" style="padding:3px 9px">执行</button></div>
          <div class="td">前进 → 张爪 → 下降 → 夹取 → 抬起 → 后退</div>
        </div>
        <div class="task" data-task="place">
          <div class="tn">放置并复位 <button class="runBtn" style="padding:3px 9px">执行</button></div>
          <div class="td">前进 → 放料位 → 张爪 → 抬臂 → 后退复位</div>
        </div>
      </div>
      <p class="s-title" style="margin-top:14px">执行控制</p>
      <div class="seg">
        <button id="runTask">▶ 运行当前任务</button><button id="stepTask">单步 →</button><button id="stopTask">停止</button>
      </div>
      <p class="hint">协同任务会真实驱动狗与机械臂，运行前确认场地无障碍、机械臂已使能。</p>
    </div>
    <div>
      <p class="s-title">步骤序列 <span id="stepCount" class="mini"></span></p>
      <div class="steps" id="steps"></div>
    </div>
    <div>
      <p class="s-title">执行日志</p>
      <div class="logbox" id="logbox"><div><span class="t">[--:--:--]</span> 系统就绪，等待指令</div></div>
    </div>
  </div>
</section>

<div class="foot">GO2 + Arm 联合控制台 · 所有按钮均下发真实指令，状态来自设备实时反馈</div>

<script>
(function(){
  "use strict";
  var $=function(id){return document.getElementById(id)};

  // ===== 日志 =====
  function pad(n){return n<10?'0'+n:''+n}
  function now(){var d=new Date();return pad(d.getHours())+':'+pad(d.getMinutes())+':'+pad(d.getSeconds())}
  function log(m,who){
    var box=$('logbox'),d=document.createElement('div');
    var c=who==='dog'?'#7fa8ff':who==='arm'?'#6fd6a8':who==='warn'?'#f0b849':who==='ok'?'#7fd6a0':'';
    d.innerHTML='<span class="t">['+now()+']</span> <span style="color:'+(c||'#aab2c0')+'">'+esc(m)+'</span>';
    box.appendChild(d);box.scrollTop=box.scrollHeight;
    while(box.childNodes.length>200)box.removeChild(box.firstChild);
  }
  function esc(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}

  // ===== 通用 POST =====
  function post(url,body,beacon){
    var payload=JSON.stringify(body||{});
    if(beacon&&navigator.sendBeacon){navigator.sendBeacon(url,new Blob([payload],{type:'application/json'}));return}
    fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:payload,keepalive:true}).catch(function(){});
  }
  function armPost(act,body){
    return fetch('/api/arm/'+act,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})})
      .then(function(r){return r.json()}).catch(function(e){return {ok:false,offline:true,msg:'代理失败:'+e}});
  }
  function dogCmd(body){post('/api/cmd',body)}

  // ================= GO2 移动（按住走 / 松开停，真实 /api/keys）=================
  var held={};
  var MOVE={KeyW:'w',KeyS:'s',KeyA:'a',KeyD:'d',KeyQ:'q',KeyE:'e',
    ArrowUp:'w',ArrowDown:'s',ArrowLeft:'a',ArrowRight:'d'};
  var KEYCODE={w:'KeyW',s:'KeyS',a:'KeyA',d:'KeyD',q:'KeyQ',e:'KeyE'};
  function reportKeys(){post('/api/keys',{keys:Object.keys(held)})}
  // 持续心跳：每 100ms 全量上报 held，兼作后端看门狗心跳。
  // 始终上报（不再看 document.hidden）：切走页面时 blur/visibilitychange
  // 会 releaseAll() 把 held 清空，所以狗照样停；但心跳不断，避免浏览器后台
  // 节流导致看门狗误判。配合后端 3s 阈值双保险。
  setInterval(reportKeys,100);
  function setKeyVisuals(){
    document.querySelectorAll('#dogPad .mkey').forEach(function(b){
      var code=KEYCODE[b.dataset.k];
      b.classList.toggle('on',!!held[code]);
    });
  }
  function pressKey(code){
    if(estop){return}
    if(!held[code]){held[code]=true;setKeyVisuals();reportKeys()}
  }
  function releaseKey(code){
    if(held[code]){delete held[code];setKeyVisuals();reportKeys()}
  }
  function releaseAll(){held={};setKeyVisuals();reportKeys()}

  document.querySelectorAll('#dogPad .mkey').forEach(function(b){
    var code=KEYCODE[b.dataset.k];
    b.addEventListener('mousedown',function(e){e.preventDefault();pressKey(code)});
    b.addEventListener('mouseup',function(){releaseKey(code)});
    b.addEventListener('mouseleave',function(){releaseKey(code)});
    b.addEventListener('touchstart',function(e){e.preventDefault();pressKey(code)},{passive:false});
    b.addEventListener('touchend',function(e){e.preventDefault();releaseKey(code)},{passive:false});
  });

  // 键盘：狗 WASD/QE + 方向键，臂 789456（臂：按住持续走、松开停）
  var ARMKEY={'7':['y',-1],'8':['x',1],'9':['y',1],'4':['z',-1],'5':['x',-1],'6':['z',1]};
  document.addEventListener('keydown',function(e){
    if(e.target&&/INPUT|TEXTAREA|SELECT/.test(e.target.tagName))return;
    var raw=e.key,k=raw.length===1?raw.toLowerCase():raw;
    var code=e.code||'';
    // 个别浏览器/布局拿不到 e.code 时，用字母键回退拼出 KeyW 这类 code
    if(!MOVE[code]&&k.length===1)code='Key'+k.toUpperCase();
    if(k===' '||code==='Space'){e.preventDefault();toggleEstop();return}
    if(k==='g'){e.preventDefault();toggleGrip();return}
    // 夹爪专用键：1=张开，3=闭合（原 1/3 速度档改为 2 单键循环）
    if(k==='1'){e.preventDefault();keyGrip('open');return}
    if(k==='3'){e.preventDefault();keyGrip('close');return}
    if(k==='2'){e.preventDefault();cycleSpeed();return}
    if(e.repeat)return;
    // 0 号键：夹爪一键开/关 toggle，张开/闭合途中再按立即反向
    if(k==='0'){e.preventDefault();keyGripToggle();return}
    // MOVE 表以 e.code(KeyW/ArrowUp…) 为键，统一归一到 KEYCODE 的 code 存进 held
    if(MOVE[code]){e.preventDefault();pressKey(KEYCODE[MOVE[code]])}
    else if(ARMKEY[k]){e.preventDefault();startArmHold(k,ARMKEY[k][0],ARMKEY[k][1])}
  });
  document.addEventListener('keyup',function(e){
    var raw=e.key,k=raw.length===1?raw.toLowerCase():raw;
    var code=e.code||'';
    if(!MOVE[code]&&k.length===1)code='Key'+k.toUpperCase();
    if(MOVE[code]){e.preventDefault();releaseKey(KEYCODE[MOVE[code]])}
    else if(ARMKEY[k]){stopArmKey(k)}
  });
  window.addEventListener('blur',function(){releaseAll();stopAllArmHold()});
  document.addEventListener('visibilitychange',function(){if(document.hidden){releaseAll();stopAllArmHold()}});
  window.addEventListener('beforeunload',function(){
    post('/api/keys',{keys:[]},true);
    post('/api/cmd',{cmd:'estop'},true);
  });

  // 定量位移（真实 /api/cmd move_for）
  document.querySelectorAll('#dogNudge button').forEach(function(b){
    b.addEventListener('click',function(){
      if(estop){log('急停中，拒绝移动','warn');return}
      var dir=b.dataset.dir;
      dogCmd({cmd:'move_for',dir:dir,seconds:0.5});
      log('GO2 定量位移 '+dir.toUpperCase()+' 0.5s','dog');
    });
  });

  // 速度档
  function setSpeed(v){
    dogCmd({cmd:'speed',value:v});
    document.querySelectorAll('#dogSpeeds button').forEach(function(b){
      b.classList.toggle('on',parseFloat(b.dataset.sp)===v);
    });
    $('dogSpLabel').textContent='标准 ×'+v.toFixed(1);
    $('dogSpRead').textContent='×'+v.toFixed(1);
    log('GO2 速度 ×'+v.toFixed(1),'dog');
  }
  document.querySelectorAll('#dogSpeeds button').forEach(function(b){
    b.addEventListener('click',function(){setSpeed(parseFloat(b.dataset.sp))});
  });

  // 动作
  document.querySelectorAll('#dogActions button').forEach(function(b){
    b.addEventListener('click',function(){
      if(estop){log('急停中，拒绝动作','warn');return}
      dogCmd({cmd:b.dataset.cmd});
      log('GO2 动作: '+b.textContent,'dog');
    });
  });

  // ================= 急停（狗 + 臂）=================
  var estop=false;
  function toggleEstop(){
    estop=!estop;
    var b=$('estopTop');
    b.classList.toggle('active',estop);
    b.textContent=estop?'■ 已急停 · 点击解除':'■ 急停 STOP';
    if(estop){
      releaseAll();stopAllArmHold();
      dogCmd({cmd:'estop'});
      armPost('estop').then(function(){armPoll();log('机械臂急停','warn')});
      stopTransform('急停中断');stopTask();
      log('急停触发：GO2 + 机械臂已停止','warn');
    }else{
      log('急停解除','ok');
    }
  }
  $('estopTop').addEventListener('click',toggleEstop);

  // ================= 狗状态轮询（真实 /api/status）=================
  var lastFrames=null,lastT=0;
  function pollStatus(){
    fetch('/api/status').then(function(r){return r.json()}).then(function(s){
      var on=!!s.connected;
      $('dogDot').className='dot '+(on?'ok':'off');
      $('dogState').textContent=on?'已连接':(s.reconnecting?'连接中…':'未连接 · 等待狗上线');
      $('dogChip').title=on?'WebRTC 已连接':'未连上：连上狗热点15729后会自动连接，或点「重连」';
      var rb=$('reconnBtn');
      if(rb){rb.disabled=!!s.reconnecting;rb.textContent=s.reconnecting?'连接中…':'⟳ 重连'}
      $('soc').innerHTML=(s.battery==null?'--':s.battery)+'<small>%</small>';
      $('mode').textContent=(s.mode==null?'--':s.mode)+' / '+(s.gait==null?'--':s.gait);
      $('frames').textContent=(s.frame_count==null?'--':s.frame_count);
      var ha=s.heartbeat_age;
      $('latency').innerHTML=(ha==null?'--':Number(ha).toFixed(2))+'<small>s</small>';
      $('hb').textContent=ha==null?'--':Number(ha).toFixed(2);
      var v=s.cmd_vel||[0,0,0];
      $('vel').textContent='v '+v[0].toFixed(2)+' / '+v[1].toFixed(2)+' / '+v[2].toFixed(2);
      var fc=s.frame_count||0,tn=performance.now();
      if(lastFrames===null){lastFrames=fc;lastT=tn}
      else if(tn-lastT>=1000){
        $('fps').textContent=(((fc-lastFrames)*1000/(tn-lastT))).toFixed(1)+' fps';
        lastFrames=fc;lastT=tn;
      }
      var camOk=on&&fc>0;
      $('video').classList.toggle('live',camOk);
      $('wait').style.display=camOk?'none':'flex';
      $('camStat').textContent=camOk?'视频流已连接':(on?'等待视频流':'狗未连接');
    }).catch(function(){});
    setTimeout(pollStatus,500);
  }
  pollStatus();
  $('reconnBtn').addEventListener('click',function(){
    fetch('/api/reconnect',{method:'POST'}).then(function(r){return r.json()})
      .then(function(s){log(s.note||'已触发重连',s.started?'dog':'warn')})
      .catch(function(){log('重连请求失败','warn')});
  });

  // ================= 机械臂（真实 /api/arm/*）=================
  var armEnabled=false, armBusy=false, armOnline=false;
  var armPos={x:null,y:null,z:null,rot:null,grip:null};
  var armStep=10;
  var moveEls=document.querySelectorAll('[data-jog],[data-rot],[data-grip]');

  function renderArm(s){
    if(!s)return;
    armOnline=(s.controller==='online');
    var armed=!!s.armed;
    armEnabled=armOnline&&armed;
    $('armCtrl').textContent=armOnline?('控制器 在线'):'控制器 离线';
    $('armCtrl').className='arm-flag '+(armOnline?'live':'off');
    $('armGate').textContent=armed?'已使能':'未使能';
    $('armGate').className='arm-flag '+(armed?'live':'off');
    $('armTtl').textContent=armed?('使能剩余 '+(s.arm_ttl_left||0)+'s'):'';
    $('armGateStat').textContent=armed?'已使能':'未使能';
    $('armArm').disabled=!armOnline||armed;
    $('armDisarm').disabled=!armed;
    $('armDot').className='dot '+(armOnline?'ok':'off');
    $('armState').textContent=armOnline?(armed?'已使能':'在线'):'未连接';
    var p=s.pos||{};
    armPos.x=p.x;armPos.y=p.y;armPos.z=p.z;armPos.rot=p.rot;armPos.grip=p.grip;
    $('arm_x').textContent=p.x==null?'--':p.x;
    $('arm_y').textContent=p.y==null?'--':p.y;
    $('arm_z').textContent=p.z==null?'--':p.z;
    $('arm_rot').textContent=p.rot==null?'--':p.rot;
    $('arm_grip').textContent=p.grip==null?'--':p.grip;
    $('tcpStat').textContent=(p.x==null)?'--':[p.x,p.y,p.z].map(function(n){return Number(n).toFixed(1)}).join(', ');
    $('gripStat').textContent=p.grip==null?'--':Number(p.grip).toFixed(2);
    var canMove=armEnabled&&!armBusy&&!TF.active;
    moveEls.forEach(function(b){b.disabled=!canMove});
    $('armHome').disabled=!canMove;
    if(s.offline){$('arm_log').textContent='转发层不可达：'+(s.msg||'')}
    else if(!armOnline){$('arm_log').textContent='控制器离线：请检查 USB/供电'}
    else if(!armed){$('arm_log').textContent='控制器在线，点「使能控制」后即可运动'}
  }
  function armPoll(){
    fetch('/api/arm/state').then(function(r){return r.json()}).then(function(s){
      renderArm(s);
      if(!s.offline&&s.controller==='online'&&!s.armed&&!document._armHinted){
        document._armHinted=true;log('机械臂控制器在线，请先点「使能控制」','arm');
      }
    }).catch(function(e){
      $('armCtrl').textContent='控制器 离线';$('armCtrl').className='arm-flag off';
      moveEls.forEach(function(b){b.disabled=true});
    });
  }
  function doArm(act,body,label){
    if(armBusy)return;
    armBusy=true;
    moveEls.forEach(function(b){b.disabled=true});
    armPost(act,body).then(function(s){
      renderArm(s);
      $('arm_log').textContent=(s.ok?'✔ ':'✘ ')+(s.msg||label||act);
      if(label)log((s.ok?'✔ ':'✘ ')+label+'：'+(s.msg||''),s.ok?'arm':'warn');
    }).finally(function(){armBusy=false;armPoll()});
  }
  function reenableMoves(){armPoll()}

  $('armArm').addEventListener('click',function(){doArm('arm',{},'机械臂使能')});
  $('armDisarm').addEventListener('click',function(){doArm('disarm',{},'机械臂失能')});
  $('armHome').addEventListener('click',function(){if(armEnabled)doArm('home',{},'机械臂归位')});
  $('armReadBtn').addEventListener('click',function(){armPost('read',{}).then(function(s){$('arm_log').textContent=s.msg||'';armPoll()})});
  document.querySelectorAll('[data-grip]').forEach(function(b){
    b.addEventListener('click',function(){if(armEnabled)doArm('grip',{action:b.dataset.grip},'夹爪 '+(b.dataset.grip==='open'?'张开':'闭合'))});
  });
  document.querySelectorAll('[data-rot]').forEach(function(b){
    b.addEventListener('click',function(){if(armEnabled)doArm('rotate',{dir:parseInt(b.dataset.rot,10)},'底座旋转')});
  });
  // 按住持续点动：held 集合记录按住的方向，定时器每 150ms 发一次 jog，松开即停
  var armHeld={};
  var armHoldTimer=null;
  function armJogOnce(axis,dir){
    if(!armEnabled||TF.active)return;
    doArm('jog',{axis:axis,dir:dir,step:armStep},'点动 '+axis+(dir>0?'+':'-'));
  }
  function armHoldTick(){
    var any=false;
    Object.keys(armHeld).forEach(function(k){
      if(!armHeld[k])return;
      any=true;
      if(!armEnabled||TF.active){stopAllArmHold();return}
      // 绕过 doArm 的 armBusy 去重，直接用 armPost 保证连续脉冲不被吞
      armPost('jog',{axis:armHeld[k][0],dir:armHeld[k][1],step:armStep});
    });
    if(!any)stopAllArmHold();
  }
  function startArmHold(k,axis,dir){
    if(!armEnabled||TF.active){if(TF.active)log('形态变换中，点动暂停','warn');return}
    armHeld[k]=[axis,dir];
    armJogOnce(axis,dir);               // 立即走一步，之后交给定时器连续走
    if(!armHoldTimer)armHoldTimer=setInterval(armHoldTick,150);
  }
  function stopArmKey(k){delete armHeld[k]}
  function stopAllArmHold(){
    if(armHoldTimer){clearInterval(armHoldTimer);armHoldTimer=null}
    armHeld={};
  }
  document.querySelectorAll('[data-jog]').forEach(function(b){
    var v=b.dataset.jog,ax=v.slice(0,1),di=(v.slice(1)==='+'?1:-1);
    b.addEventListener('mousedown',function(e){e.preventDefault();startArmHold('btn'+v,ax,di)});
    b.addEventListener('mouseup',function(){stopArmKey('btn'+v)});
    b.addEventListener('mouseleave',function(){stopArmKey('btn'+v)});
    b.addEventListener('touchstart',function(e){e.preventDefault();startArmHold('btn'+v,ax,di)},{passive:false});
    b.addEventListener('touchend',function(e){e.preventDefault();stopArmKey('btn'+v)},{passive:false});
  });
  $('armStepUp').addEventListener('click',function(){armStep=Math.min(200,armStep+5);$('armStepV').textContent=armStep+' mm'});
  $('armStepDown').addEventListener('click',function(){armStep=Math.max(1,armStep-5);$('armStepV').textContent=armStep+' mm'});
  function toggleGrip(){
    if(!armEnabled||TF.active)return;
    var cur=Number(armPos.grip||0);
    doArm('grip',{action:cur>50?'open':'close'},'夹爪切换');
  }
  // 夹爪专用键：1=张开，3=闭合（无需按状态判断，按哪个键就是哪个动作）
  function keyGrip(action){
    if(!armEnabled||TF.active)return;
    doArm('grip',{action:action},'夹爪 '+(action==='open'?'张开':'闭合'));
  }
  // 0 号键：夹爪一键全开/全闭 toggle。运动中再按可打断并反向：
  // 关键是不走 doArm（armBusy 忙锁会吞掉反向指令），直接 armPost 下发；
  // 下位机 open_full/close_full 走到底，新 T:106 会覆盖进行中的动作。
  var gripToggleNext='open_full';
  function keyGripToggle(){
    if(!armEnabled||TF.active||estop)return;
    var act=gripToggleNext;
    gripToggleNext=(act==='open_full')?'close_full':'open_full';
    var label='夹爪 '+(act==='open_full'?'全开':'全闭');
    armPost('grip',{action:act}).then(function(s){
      renderArm(s);
      $('arm_log').textContent=(s.ok?'✔ ':'✘ ')+(s.msg||label);
      log((s.ok?'✔ ':'✘ ')+label+(s.msg?'：'+s.msg:''),s.ok?'arm':'warn');
      armPoll();
    }).catch(function(e){log('夹爪指令失败：'+e,'warn')});
  }
  // 速度档循环：按键 2 在 0.5→1.0→1.6 之间轮换
  var speedSteps=[0.5,1.0,1.6],speedIdx=1;
  function cycleSpeed(){speedIdx=(speedIdx+1)%speedSteps.length;setSpeed(speedSteps[speedIdx])}
  setInterval(armPoll,1000);
  armPoll();

  // ================= 形态记录 + 真实轨迹变换 =================
  var poses=[];
  var TF={active:false,timer:null};
  var SEQ={sel:[],init:false};   // 动作序列：形态 id 数组，按加入顺序=执行顺序
  // 本地持久化：形态 + 动作序列重启不丢，只有手动删除才移除
  var LS_POSE='go2_poses_v1', LS_SEQ='go2_seq_v1';
  function savePersist(){
    try{localStorage.setItem(LS_POSE,JSON.stringify(poses))}catch(e){}
    try{localStorage.setItem(LS_SEQ,JSON.stringify(SEQ.sel))}catch(e){}
  }
  function loadPersist(){
    try{
      var p=JSON.parse(localStorage.getItem(LS_POSE)||'[]');
      if(Array.isArray(p))poses=p.filter(function(x){return x&&x.tcp&&x.tcp.length>=3});
    }catch(e){}
    try{
      var s=JSON.parse(localStorage.getItem(LS_SEQ)||'[]');
      if(Array.isArray(s)){SEQ.sel=s.map(String);SEQ.init=true}
    }catch(e){}
  }
  function cn(n){var a=['一','二','三','四','五','六','七','八','九','十'];return n<=10?a[n-1]:('形态'+n)}
  function poseById(id){for(var i=0;i<poses.length;i++){if(String(poses[i].id)===String(id))return poses[i]}return null}
  function getSequence(){return SEQ.sel.map(function(id){return poseById(id)}).filter(Boolean)}
  function toggleSeq(id,on){
    if(on){if(SEQ.sel.indexOf(id)<0)SEQ.sel.push(String(id))}
    else{SEQ.sel=SEQ.sel.filter(function(x){return x!==String(id)})}
    savePersist();renderPoses();
  }
  function removeSeq(id){SEQ.sel=SEQ.sel.filter(function(x){return x!==String(id)});savePersist();renderPoses()}
  function updateSeqHint(){
    var seq=getSequence();
    var legs=Math.max(0,seq.length-($('tfLoop').checked?0:1));
    $('seqHint').textContent='序列：'+(seq.length?seq.map(function(p){return p.name}).join(' → '):'--')
      +'（'+seq.length+' 个动作 / '+legs+' 段'+(seq.length?'，'+seq[seq.length-1].name+' → '+seq[0].name:'')+'）';
  }
  function renderPoses(){
    var box=$('poseList');
    if(!poses.length){box.innerHTML='<span class="mini" style="padding:14px 2px">还没有形态，先把机械臂移到目标位置再点「记录」</span>'}
    else{
      box.innerHTML='';
      poses.forEach(function(p){
        var d=document.createElement('div');d.className='pose-item';
        var inSeq=SEQ.sel.indexOf(String(p.id))>=0;
        d.innerHTML='<div class="pn">'+esc(p.name)+' <span>'+p.tcp.map(function(n){return Number(n).toFixed(0)}).join(',')+'</span></div>'+
          '<div class="pc">夹爪 '+Number(p.grip).toFixed(2)+'</div>'+
          '<div class="pb"><button class="apply">应用</button><button class="addseq">'+(inSeq?'移出序列':'加入序列')+'</button><button class="del">删除</button></div>';
        d.querySelector('.addseq').onclick=function(){toggleSeq(String(p.id),SEQ.sel.indexOf(String(p.id))<0)};
        d.querySelector('.apply').onclick=function(){
          if(!armEnabled){log('请先使能机械臂','warn');return}
          if(TF.active)stopTransform('已暂停');
          // 先到位，再复原夹爪角度（串行，避免被 doArm 的 armBusy 去重吞掉）
          armPost('move',{x:p.tcp[0],y:p.tcp[1],z:p.tcp[2]}).then(function(s){
            $('arm_log').textContent=(s.ok?'✔ ':'✘ ')+'应用形态 '+p.name+'：'+(s.msg||'');
            log((s.ok?'✔ ':'✘ ')+'应用形态 '+p.name+'：'+(s.msg||''),s.ok?'arm':'warn');
            if(p.grip!=null){
              return armPost('grip',{action:'set',value:Number(p.grip)}).then(function(g){
                log((g.ok?'✔ ':'✘ ')+'复原夹爪 '+Number(p.grip).toFixed(2)+'：'+(g.msg||''),g.ok?'arm':'warn');
              });
            }
          }).catch(function(e){log('应用形态失败:'+e,'warn')}).finally(function(){armPoll()});
        };
        d.querySelector('.del').onclick=function(){
          poses=poses.filter(function(x){return x!==p});
          SEQ.sel=SEQ.sel.filter(function(x){return x!==String(p.id)});  // 形态删了，动作列表同步移除
          savePersist();renderPoses();
        };
        box.appendChild(d);
      });
    }
    $('poseCount').textContent=poses.length+' 个';
    // 首次且有形态但未初始化序列：默认全部加入（按记录顺序）
    if(!SEQ.init&&poses.length){SEQ.sel=poses.map(function(p){return String(p.id)});SEQ.init=true;savePersist()}
    var sbox=$('seqList');
    var seq=getSequence();
    if(!seq.length){sbox.innerHTML='<span class="mini" style="padding:14px 2px">动作列表为空 · 点左侧形态加入，或「全选」</span>'}
    else{
      // 动作列表：严格按 SEQ.sel 顺序展示，序号即执行顺序
      sbox.innerHTML=seq.map(function(p,i){
        return '<div class="seq-item on" data-seq="'+p.id+'">'
          +'<span class="no">'+(i+1)+'</span><span class="nm">'+esc(p.name)+'</span>'
          +'<span class="xy">'+p.tcp.map(function(n){return Number(n).toFixed(0)}).join(',')+'</span>'
          +'<button class="seq-del" data-seqdel="'+p.id+'" title="移除此动作">×</button></div>';
      }).join('');
      // × 只能手动删除单个动作
      sbox.querySelectorAll('.seq-del').forEach(function(btn){
        btn.onclick=function(ev){ev.stopPropagation();removeSeq(btn.dataset.seqdel)};
      });
    }
    updateSeqHint();
    $('poseData').innerHTML=poses.length?poses.map(function(p){
      return esc(p.name)+'：<b>'+p.tcp.map(function(n){return Number(n).toFixed(1)}).join(', ')+'</b> · 夹爪 '+Number(p.grip).toFixed(2);
    }).join('<br>'):'尚未记录形态';
  }
  $('poseRecord').addEventListener('click',function(){
    if(armPos.x==null){log('读不到末端坐标，请确认机械臂在线','warn');return}
    var nm=$('poseName').value.trim()||('形态'+cn(poses.length+1));
    poses.push({id:Date.now()+Math.random(),name:nm,tcp:[armPos.x,armPos.y,armPos.z],grip:armPos.grip});
    $('poseName').value='';savePersist();renderPoses();log('已记录形态 '+nm+' ('+[armPos.x,armPos.y,armPos.z].map(function(n){return Number(n).toFixed(0)})+')','arm');
  });
  $('poseClear').addEventListener('click',function(){
    if(!window.confirm('确定清空所有形态和动作列表？此操作不可恢复。'))return;
    stopTransform('已停止');poses=[];SEQ.sel=[];SEQ.init=false;savePersist();renderPoses();
  });
  $('seqAll').addEventListener('click',function(){SEQ.sel=poses.map(function(p){return String(p.id)});savePersist();renderPoses()});
  $('seqNone').addEventListener('click',function(){SEQ.sel=[];savePersist();renderPoses()});
  $('tfLoop').addEventListener('change',updateSeqHint);
  $('tfSpeed').addEventListener('input',function(){$('tfSpeedV').textContent=(Number(this.value)*10)+' ms'});
  function setBar(k){$('tfBar').style.width=(k*100).toFixed(0)+'%'}
  function tfRead(a,b,k){$('tfRead').innerHTML='起始 <b>'+esc(a.name)+'</b><br>目标 <b>'+esc(b.name)+'</b><br>进度 <b>'+(k*100).toFixed(0)+'%</b>'}
  function buildPoints(a,b,n){
    var pts=[];
    for(var i=1;i<=n;i++){
      var k=i/n;
      pts.push([a.tcp[0]+(b.tcp[0]-a.tcp[0])*k,
                a.tcp[1]+(b.tcp[1]-a.tcp[1])*k,
                a.tcp[2]+(b.tcp[2]-a.tcp[2])*k]);
    }
    return pts;
  }
  function stopTransform(msg){
    if(TF.timer){clearTimeout(TF.timer);TF.timer=null}
    TF.active=false;
    $('tfStart').disabled=false;
    if(msg)$('tfStat').textContent=msg;
  }
  function beginTransform(swap){
    if(estop){log('请先解除急停','warn');return}
    if(TF.active){log('变换进行中','warn');return}
    if(!armEnabled){log('请先使能机械臂','warn');return}
    var fi=$('fromPose').value,ti=$('toPose').value;
    if(swap){var x=fi;fi=ti;ti=x;$('fromPose').value=fi;$('toPose').value=ti}
    var a=poseById(fi),b=poseById(ti);
    if(!a||!b){log('请选择起始和目标形态','warn');return}
    if(a===b){log('起始与目标不能相同','warn');return}
    var interval=Number($('tfSpeed').value)/100;    // 滑块value 2~50 → 0.02~0.5s（显示=value*10 ms，秒=显示ms/1000=value/100）
    var durEstimate=Math.max(600,20*interval*1000);
    var N=Math.min(60,Math.max(10,Math.round(durEstimate/(interval*1000)/2)));
    var pts=buildPoints(a,b,N);
    TF.active=true;$('tfStart').disabled=true;
    $('tfStat').textContent='变换中：'+a.name+' → '+b.name;
    tfRead(a,b,0);setBar(0);
    log('形态变换（真实轨迹 '+N+' 点）：'+a.name+' → '+b.name,'arm');
    armPost('trajectory',{points:pts,interval:interval}).then(function(s){
      if(s.ok){
        setBar(1);tfRead(a,b,1);
        $('tfStat').textContent='完成：'+a.name+' → '+b.name;
        log('变换完成：'+a.name+' → '+b.name,'ok');
        // 变换完成后复原目标形态的夹爪角度
        if(b.grip!=null){
          armPost('grip',{action:'set',value:Number(b.grip)}).then(function(g){
            log((g.ok?'✔ ':'✘ ')+'变换后复原夹爪 '+Number(b.grip).toFixed(2),g.ok?'arm':'warn');
          });
        }
      }else{
        $('tfStat').textContent='变换失败/中断：'+(s.msg||'');
        log('变换失败：'+(s.msg||''),'warn');
      }
      armPoll();
      if($('tfLoop').checked&&!estop&&s.ok){
        $('tfStat').textContent='往返中 · 0.6s 后反向';
        // 关键：反向调用前必须清掉 active，否则 beginTransform 开头
        // 的 if(TF.active) return 会直接拦掉，导致只往返一次就停。
        TF.timer=setTimeout(function(){
          TF.timer=null;
          TF.active=false;
          beginTransform(true);
        },600);
      }else{
        TF.active=false;$('tfStart').disabled=false;
      }
    }).catch(function(e){
      TF.active=false;$('tfStart').disabled=false;
      $('tfStat').textContent='变换请求失败:'+e;log('变换请求失败:'+e,'warn');
    });
  }
  // 解析 T:105 回读文本里的实际坐标 JSON（回读可能含多条，取最后一条含 x/y/z 的）
  function parseReadPos(msg){
    var txt=String(msg||''),best=null,re=/\{[^{}]*\}/g,m;
    while((m=re.exec(txt))!==null){
      try{var o=JSON.parse(m[0]);
        if(o&&typeof o.x==='number'&&typeof o.y==='number'&&typeof o.z==='number')best=o;
      }catch(e){}
    }
    return best;  // {x,y,z,t,...} 物理实际坐标，或 null
  }
  // 等待机械臂物理到位：轮询回读坐标，连续 2 次距目标 <= tol(mm) 才算到位。
  // 超时 timeoutMs 后视为到位并告警，避免回读异常时无限卡住。
  function waitArrival(target, tol, timeoutMs, cb){
    var start=Date.now(),hits=0,tries=0;
    function poll(){
      if(!TF.active||estop){cb(false,'已停止');return}
      tries++;
      armPost('read',{}).then(function(s){
        if(!TF.active||estop){cb(false,'已停止');return}
        var p=parseReadPos(s.msg);
        var dist=null;
        if(p){
          var dx=p.x-target[0],dy=p.y-target[1],dz=p.z-target[2];
          dist=Math.sqrt(dx*dx+dy*dy+dz*dz);
        }
        if(dist!=null&&dist<=tol){
          hits++;
          if(hits>=2){cb(true,dist);return}
        }else{
          hits=0;
        }
        if(Date.now()-start>=timeoutMs){cb(false,dist);return}
        TF.timer=setTimeout(poll,250);   // 回读本身约1s，间隔250ms即可
      }).catch(function(){cb(false,null)});
    }
    poll();
  }
  // 多形态动作序列：按加入顺序依次走真实轨迹，每段物理到位后再进下一段，跑完一圈可从头循环
  function beginSequence(){
    if(estop){log('请先解除急停','warn');return}
    if(TF.active){log('变换进行中','warn');return}
    if(!armEnabled){log('请先使能机械臂','warn');return}
    var seq=getSequence();
    if(seq.length<2){log('请至少加入 2 个形态到动作列表','warn');return}
    var interval=Number($('tfSpeed').value)/100;    // value 2~50 → 0.02~0.5s
    var loop=$('tfLoop').checked;
    var tol=Number($('arrTol').value)||3;           // 到位容差 mm
    var timeoutMs=Math.max(3000,(Number($('arrTimeout').value)||8)*1000);
    var checkArrival=$('arrEnable').checked;        // 是否等待物理到位
    var durEstimate=Math.max(600,20*interval*1000);
    var N=Math.min(60,Math.max(10,Math.round(durEstimate/(interval*1000)/2)));
    var legs=loop?seq.length:seq.length-1;
    var idx=0;
    TF.active=true;$('tfStart').disabled=true;
    log('动作序列启动：'+seq.map(function(p){return p.name}).join(' → ')+(loop?'（循环）':'')+(checkArrival?' · 每段到位再继续':''),'arm');
    function nextLeg(delay){
      idx++;
      if(idx>=legs){
        if(loop){idx=0;TF.timer=setTimeout(leg,delay);$('tfStat').textContent='序列循环中 · 下一圈准备';}
        else{stopTransform('序列完成：'+seq.length+' 个动作 / '+legs+' 段');}
      }else{
        TF.timer=setTimeout(leg,delay);
      }
    }
    function leg(){
      if(!TF.active||estop){stopTransform('已停止');return}
      var a=seq[idx%seq.length],b=seq[(idx+1)%seq.length];
      $('tfStat').textContent='序列 '+(idx+1)+'/'+legs+'：'+a.name+' → '+b.name;
      tfRead(a,b,idx/legs);setBar(idx/legs);
      log('第 '+(idx+1)+'/'+legs+' 段：'+a.name+' → '+b.name,'arm');
      armPost('trajectory',{points:buildPoints(a,b,N),interval:interval}).then(function(s){
        if(!TF.active||estop){stopTransform('已停止');return}
        if(!s.ok){stopTransform('序列中断：'+(s.msg||''));log('序列失败：'+(s.msg||''),'warn');return}
        setBar((idx+1)/legs);
        function finishSegment(arrivedNote){
          // 到位后复原目标形态夹爪角度
          if(b.grip!=null){
            armPost('grip',{action:'set',value:Number(b.grip)}).then(function(g){
              log((g.ok?'✔ ':'✘ ')+'复原夹爪 '+Number(b.grip).toFixed(2),g.ok?'arm':'warn');
            });
          }
          log('第 '+(idx+1)+' 段完成：'+a.name+' → '+b.name+(arrivedNote||''),'ok');
          armPoll();nextLeg(300);
        }
        if(checkArrival){
          $('tfStat').textContent='等待 '+b.name+' 到位（物理回读）…';
          waitArrival(b.tcp,tol,timeoutMs,function(ok,dist){
            if(!TF.active||estop){stopTransform('已停止');return}
            if(ok){
              finishSegment(' · 已到位'+(dist!=null?'('+dist.toFixed(1)+'mm)':''));
            }else{
              log('⚠ 等待 '+b.name+' 到位超时/回读失败'+(dist!=null?'(距 '+dist.toFixed(1)+'mm)':'')+'，继续下一段','warn');
              finishSegment(' · 到位未确认（超时）');
            }
          });
        }else{
          finishSegment('');
        }
      }).catch(function(e){stopTransform('序列请求失败:'+e)});
    }
    leg();
  }
  $('tfStart').addEventListener('click',function(){beginSequence()});
  $('tfStop').addEventListener('click',function(){
    stopTransform('已手动停止');
    armPost('estop',{}).then(function(){armPoll()});
    log('形态变换已停止并发急停','warn');
  });

  // ================= 协同任务（每步真实指令）=================
  var TASKS={
    pick:{name:'接近并夹取',steps:[
      {t:'GO2 前进 0.5s',w:'dog',fn:function(){dogCmd({cmd:'move_for',dir:'w',seconds:0.5})}},
      {t:'机械臂张开夹爪',w:'arm',fn:function(){armPost('grip',{action:'open_full'})}},
      {t:'末端下降 40mm',w:'arm',fn:function(){armPost('jog',{axis:'z',dir:-1,step:40})}},
      {t:'闭合夹爪',w:'arm',fn:function(){armPost('grip',{action:'close_full'})}},
      {t:'末端抬起 40mm',w:'arm',fn:function(){armPost('jog',{axis:'z',dir:1,step:40})}},
      {t:'GO2 后退 0.5s',w:'dog',fn:function(){dogCmd({cmd:'move_for',dir:'s',seconds:0.5})}}
    ]},
    place:{name:'放置并复位',steps:[
      {t:'GO2 前进 0.5s',w:'dog',fn:function(){dogCmd({cmd:'move_for',dir:'w',seconds:0.5})}},
      {t:'末端下降 40mm',w:'arm',fn:function(){armPost('jog',{axis:'z',dir:-1,step:40})}},
      {t:'张开夹爪释放',w:'arm',fn:function(){armPost('grip',{action:'open_full'})}},
      {t:'末端抬起 40mm',w:'arm',fn:function(){armPost('jog',{axis:'z',dir:1,step:40})}},
      {t:'GO2 后退 0.5s',w:'dog',fn:function(){dogCmd({cmd:'move_for',dir:'s',seconds:0.5})}}
    ]}
  };
  var S={task:'pick',steps:[],cur:0,timer:null};
  function renderSteps(){
    var box=$('steps');box.innerHTML='';
    S.steps.forEach(function(s,i){
      var d=document.createElement('div');
      d.className='step'+(i<S.cur?' done':i===S.cur?' now':'');
      d.innerHTML='<span class="idx">'+(i<S.cur?'✓':i+1)+'</span><span>'+esc(s.t)+'</span><span class="who '+s.w+'">'+(s.w==='dog'?'GO2':'ARM')+'</span>';
      box.appendChild(d);
    });
    $('stepCount').textContent=S.steps.length+' 步';
  }
  function loadTask(k){
    S.task=k;S.steps=TASKS[k].steps;S.cur=0;renderSteps();
    document.querySelectorAll('.task').forEach(function(x){x.classList.toggle('run',x.dataset.task===k)});
    $('taskStat').textContent=TASKS[k].name;
  }
  function doStep(){
    if(estop){log('请先解除急停','warn');return false}
    if(TF.active){log('形态变换进行中，请先停止','warn');return false}
    if(S.cur>=S.steps.length){log('任务完成','ok');$('taskStat').textContent='完成';return false}
    var s=S.steps[S.cur];
    s.fn();
    $('taskStat').textContent=TASKS[S.task].name+' · '+(S.cur+1)+'/'+S.steps.length;
    log('步骤 '+(S.cur+1)+': '+s.t,s.w);
    S.cur++;renderSteps();return true;
  }
  function stopTask(){
    if(S.timer){clearInterval(S.timer);S.timer=null;$('taskStat').textContent='已停止';log('任务已停止','warn')}
  }
  function runTask(){
    if(S.timer)stopTask();
    if(!armEnabled&&S.task==='pick'){log('提示：机械臂未使能，臂步骤可能不执行','warn')}
    log('开始任务：'+TASKS[S.task].name,'ok');
    S.timer=setInterval(function(){if(!estop&&!doStep())stopTask()},1200);
  }
  document.querySelectorAll('.task').forEach(function(x){x.onclick=function(e){
    if(e.target.classList.contains('runBtn'))return;
    loadTask(x.dataset.task);log('已选择任务：'+TASKS[x.dataset.task].name);
  }});
  document.querySelectorAll('.runBtn').forEach(function(b){b.onclick=function(){
    loadTask(b.closest('.task').dataset.task);runTask();
  }});
  $('runTask').addEventListener('click',runTask);
  $('stepTask').addEventListener('click',function(){if(S.cur>=S.steps.length)S.cur=0;doStep()});
  $('stopTask').addEventListener('click',stopTask);

  // 初始化：先恢复持久化的形态与动作列表，再渲染
  loadPersist();
  loadTask('pick');renderPoses();
  log('控制台就绪：状态来自设备实时反馈'+(poses.length?' · 已恢复 '+poses.length+' 个形态':'')+'，'+getSequence().length+' 个动作','ok');
})();

</script>
</body>
</html>
"""

# ---------------------------------------------------------------- 启停
def shutdown():
    if not RUN.is_set():
        return
    RUN.clear()
    try:
        with _state_lock:
            held.clear()
        link.stop_nowait()
        link.stop_nowait()
        time.sleep(0.2)       # 给后台 loop 一点时间把 StopMove 真正发出去
        link.close()
    except Exception as e:
        logging.warning("关闭时异常: %s", e)
    print("[*] 已停止运动并断开 GO2", flush=True)


atexit.register(shutdown)


def main():
    global link, GO2_IP, ARM_HOST, ARM_PORT
    p = argparse.ArgumentParser(description="GO2 浏览器控制台")
    p.add_argument("--ip", default="192.168.12.1", help="GO2 机载 IP（狗热点 15729 场景）")
    p.add_argument("--host", default="127.0.0.1", help="控制台监听地址")
    p.add_argument("--port", type=int, default=8080, help="控制台端口")
    p.add_argument("--arm-host", default=ARM_HOST, help="机械臂转发层(树莓派)地址")
    p.add_argument("--arm-port", type=int, default=ARM_PORT, help="机械臂转发层端口")
    p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = p.parse_args()

    ARM_HOST = args.arm_host
    ARM_PORT = args.arm_port
    GO2_IP = args.ip

    # WARNING 起步：go2_webrtc_driver 每帧都 logging.info 打状态，
    # 用 INFO 会把 20+ 条/秒的状态 JSON 全写进日志（几秒就上 MB）。
    # 启动进度用 print 走 stdout，安全告警用 logging.warning 仍可见。
    logging.basicConfig(level=logging.WARNING,
                        format="[%(levelname)s] %(message)s")
    logging.getLogger().setLevel(logging.WARNING)

    # 网页立即启动；连接 GO2 交给后台守护线程：
    # 狗未开机/未连 WiFi 时页面照样能开，等狗上线后自动连接，无需重启程序。
    link = Go2Link(ip=GO2_IP)
    print("[*] 控制台启动中，GO2 目标 %s（后台自动连接）" % GO2_IP, flush=True)

    with _state_lock:
        last_heartbeat = time.time()
    RUN.set()
    threading.Thread(target=control_loop, name="ctrl", daemon=True).start()
    threading.Thread(target=video_pump, name="video", daemon=True).start()
    threading.Thread(target=connection_guard, name="conn-guard", daemon=True).start()

    url = "http://127.0.0.1:%d/" % args.port
    print("[*] 控制台已启动: %s" % url, flush=True)
    print("[*] 按键 WASD/QE 移动，空格急停，Ctrl+C 退出", flush=True)
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    try:
        app.run(host=args.host, port=args.port,
                threaded=True, use_reloader=False, debug=False)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown()


if __name__ == "__main__":
    main()
