# -*- coding: utf-8 -*-
"""
arm_bridge.py —— 机械臂 HTTP 转发层（跑在树莓派上，路线 B）

把浏览器/GO2 控制台的 HTTP 请求翻译成厂商下位机控制器的 JSON 串口指令。
协议严格来自现场读到的厂商程序 /home/unitree/zulin/jixiebi.py（已实测），
绝不臆造指令码：

    {"T":1041,"x":..,"y":..,"z":..,"t":..}   XYZT 末端直控 (mm / rad)
    {"T":101,"joint":1,"rad":..,"spd":0,"acc":10}   底座旋转 (rad)
    {"T":106,"cmd":..,"spd":200,"acc":5}      夹爪 (rad, 1.28张 ~ 3.48合)
    {"T":105}                                 只读位置回读 (不触发运动)

串口：默认 /dev/ttyUSB1 @ 115200（厂商 jixiebi.py 的 SERIAL_PORT），
      ttyUSB0 是 UWB 模块 (gensui.py)，本服务默认不碰它。

安全设计（"别损坏部件"）：
  1) 默认 disarmed：必须显式 POST /api/arm/arm 使能，才会下发运动指令。
  2) 使能带 TTL（默认 30s）自动落下；每次成功运动刷新，防止"使能后忘关"。
  3) 急停 /api/arm/estop = 立即解除使能 + 拒绝后续运动；不下发任何未验证的
     硬件急停码（下位机未提供，贸然发未知码有风险）。厂商指令是离散点位，
     不再发新点位即不再动。
  4) 坐标软限位钳制；原始透传仅放行白名单 T 值 {101,105,106,1041}。
  5) 控制器串口未就绪时服务照常可用，状态明确报 controller:offline，
     后台每 5s 自动重连；绝不假装成功、绝不向 UWB 口写数据。

运行：
    python3 arm_bridge.py                      # 监听 0.0.0.0:8090
    python3 arm_bridge.py --listen 8090 --port /dev/ttyUSB1
只用标准库 http.server + pyserial；pyserial 缺失时仍能起服务（controller offline），
便于在不接硬件的机器上做逻辑自测。
"""
import argparse
import glob
import json
import os
import sys
import threading
import time

# pyserial 可选：缺失时降级为"无串口"，服务仍可起，方便离线自测
try:
    import serial
    from serial import SerialException
    _HAS_SERIAL = True
except Exception:                                    # pragma: no cover
    serial = None
    SerialException = Exception
    _HAS_SERIAL = False

try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:                                  # py2 兜底（实际用不到）
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer as ThreadingHTTPServer

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "arm_bridge_config.json")

# 厂商验证过的指令码白名单（原始透传用）
CMD_WHITELIST = {101, 105, 106, 1041}

DEFAULT_CFG = {
    "port": "/dev/ttyUSB1",
    "baud": 115200,
    "host": "0.0.0.0",
    "listen": 8090,
    # 厂商初始状态 (jixiebi.py 全局量)
    "init": {"x": 94.9, "y": -8.3, "z": 1.6, "rot": 4.07, "grip": 3.48},
    # 点动步进 (厂商 move_step / rot_step / gripper_step_angle)
    "step": {"move": 50.0, "rot": 0.5, "grip": 0.2},
    "gripper": {"open": 1.28, "close": 3.48, "spd": 200, "acc": 5},
    "home": {"x": 50.0, "y": 0.0, "z": 50.0},
    # 坐标软限位（保守占位，需按实测标定；防止误下发离谱坐标）
    "limit": {"x": [-50.0, 300.0], "y": [-200.0, 200.0], "z": [-50.0, 250.0]},
    "arm_ttl": 30.0,
    "auto_detect": False,       # 默认不向其它串口写探测帧（避免碰 UWB 口）
    "cmd_whitelist": [101, 105, 106, 1041],
    "reconnect_interval": 5.0,
    # 底座旋转模式：false(默认)=下发带符号相对增量 ±rot_step，左右必相反；
    # true=旧逻辑(基于 self.rot 累加下发绝对角，遇下位机钳位会左右同向)。
    "rot_absolute": False,
}


def log(msg):
    print("[arm_bridge %s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def load_config():
    cfg = dict(DEFAULT_CFG)
    cfg["init"] = dict(DEFAULT_CFG["init"])
    cfg["step"] = dict(DEFAULT_CFG["step"])
    cfg["gripper"] = dict(DEFAULT_CFG["gripper"])
    cfg["home"] = dict(DEFAULT_CFG["home"])
    cfg["limit"] = {k: list(v) for k, v in DEFAULT_CFG["limit"].items()}
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user = json.load(f)
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
            log("已加载配置 %s" % CONFIG_PATH)
        else:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_CFG, f, ensure_ascii=False, indent=2)
            log("已生成默认配置 %s（请按体检结果标定 limit/step）" % CONFIG_PATH)
    except Exception as e:
        log("配置读取失败，用内置默认：%s" % e)
    return cfg


class ArmBridge:
    """单例串口 + 状态 + 软件使能闸门。所有串口读写与状态变更都加锁串行化。"""

    def __init__(self, cfg, serial_factory=None):
        self.cfg = cfg
        self._factory = serial_factory            # 测试注入；None 时用 pyserial
        self.lock = threading.RLock()
        self.ser = None
        self.port_online = None                  # 当前连上的端口
        self.controller_online = False          # T:105 是否有 JSON 应答
        self.last_feedback = ""                 # 最近一次回读原文
        self.last_error = ""
        self.last_cmd = None                    # 最近下发的指令（脱敏展示）
        self.cmd_count = 0
        self.start_time = time.time()

        i = cfg["init"]
        self.x = float(i["x"])
        self.y = float(i["y"])
        self.z = float(i["z"])
        self.rot = float(i["rot"])               # 底座 rad
        self.gripper_angle = float(i["grip"])             # 夹爪 rad

        self.armed = False
        self.armed_until = 0.0
        self._stop = threading.Event()

    # ------------------------------------------------------------ 串口层
    def _open(self, port):
        """打开串口；成功返回 ser 对象，失败返回 None。RTS/DTR 拉低避免复位控制器。"""
        if not _HAS_SERIAL and self._factory is None:
            return None
        try:
            if self._factory is not None:
                ser = self._factory(port=port, baudrate=self.cfg["baud"],
                                    timeout=1, dsrdtr=None)
            else:
                ser = serial.Serial(port=port, baudrate=self.cfg["baud"],
                                    timeout=1, dsrdtr=None)
            try:
                ser.setRTS(False)
                ser.setDTR(False)
            except Exception:
                pass
            time.sleep(0.1)
            try:
                ser.reset_input_buffer()
                ser.reset_output_buffer()
            except Exception:
                pass
            return ser
        except Exception as e:
            self.last_error = "%s: %s" % (type(e).__name__, e)
            return None

    def _raw_send(self, ser, obj, wait=0.25):
        """按厂商 send_command 的节奏写一帧 JSON+\\n 并读回响应。调用者持锁。"""
        line = json.dumps(obj, separators=(",", ":")) + "\n"
        try:
            try:
                ser.reset_input_buffer()
                ser.reset_output_buffer()
            except Exception:
                pass
            ser.write(line.encode("utf-8"))
            try:
                ser.flush()
            except Exception:
                pass
            time.sleep(wait)
            resp = b""
            try:
                n = getattr(ser, "in_waiting", 0)
                if n:
                    resp = ser.read(n)
            except Exception:
                pass
            return resp.decode("utf-8", "replace")
        except Exception as e:
            raise RuntimeError("串口写失败: %s: %s" % (type(e).__name__, e))

    def _probe_port(self, port):
        """只读 T:105 定性：机械臂控制器会回 JSON，UWB/其它不会。返回 (ser, txt, ok)。"""
        ser = self._open(port)
        if ser is None:
            return None, "", False
        try:
            txt = self._raw_send(ser, {"T": 105}, wait=1.0)
            ok = ("{" in txt and ("T" in txt or "x" in txt or "X" in txt
                                  or "pos" in txt.lower()))
            return ser, txt, ok
        except Exception as e:
            self.last_error = str(e)
            try:
                ser.close()
            except Exception:
                pass
            return None, "", False

    def connect(self, quiet=False):
        """尝试连配置端口；auto_detect 打开时才扫描其它串口做定性。
        quiet=True 用于后台自动重连：抑制重复的候选/失败日志，只在成功恢复时打一条。"""
        with self.lock:
            self._close_locked()
            cfg = self.cfg
            candidates = [cfg["port"]]
            if cfg.get("auto_detect"):
                others = sorted(set(glob.glob("/dev/ttyUSB*") +
                                    glob.glob("/dev/ttyACM*")))
                for p in others:
                    if p not in candidates and p != "/dev/ttyUSB0":
                        candidates.append(p)     # 默认排除已知 UWB 口
            if not quiet:
                log("串口探测候选: %s" % candidates)
            for p in candidates:
                ser, txt, ok = self._probe_port(p)
                if ok:
                    self.ser = ser
                    self.port_online = p
                    self.controller_online = True
                    self.last_feedback = txt.strip()[:400]
                    self.last_error = ""
                    log("控制器已就绪: %s  回读=%s" % (p, self.last_feedback[:120]))
                    return True
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
            self.controller_online = False
            self.port_online = None
            if not quiet:
                log("控制器未就绪（%s）；服务继续，状态报 offline" %
                    (self.last_error or "候选端口均无 JSON 应答"))
            return False

    def _close_locked(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None

    def rescan(self):
        return self.connect()

    def reconnect_loop(self):
        """后台：offline 时每隔 N 秒重连配置端口，用户接好线/上电后自动恢复。
        失败静默（不刷日志），成功由 connect() 打一条「控制器已就绪」即可追踪。"""
        interval = float(self.cfg.get("reconnect_interval", 5.0))
        while not self._stop.is_set():
            self._stop.wait(interval)
            if self._stop.is_set():
                break
            if not self.controller_online:
                self.connect(quiet=True)

    # ------------------------------------------------------------ 闸门
    def _check_armed(self):
        if not self.armed:
            return "未使能：请先点「使能控制」"
        if time.time() > self.armed_until:
            self.armed = False
            return "使能已超时，请重新使能"
        if not self.controller_online or self.ser is None:
            return "控制器离线：串口未就绪，指令未下发"
        return None

    def arm(self, ttl=None):
        with self.lock:
            if not self.controller_online:
                return False, "控制器离线，无法使能（请先接好机械臂控制器 USB/供电）"
            t = float(ttl) if ttl is not None else float(self.cfg["arm_ttl"])
            t = max(2.0, min(120.0, t))
            self.armed = True
            self.armed_until = time.time() + t
            return True, "已使能，有效期 %.0fs" % t

    def disarm(self):
        with self.lock:
            self.armed = False
            self.armed_until = 0.0
            return True, "已解除使能"

    def estop(self):
        with self.lock:
            self.armed = False
            self.armed_until = 0.0
            # 不下发任何未验证的硬件急停码；厂商为离散点位，停止下发即不再动
            return True, "急停：已解除使能并冻结运动；未向串口下发任何指令"

    # ------------------------------------------------------------ 指令下发
    def _dispatch(self, obj, wait=0.25, require_armed=True):
        """统一下发口。持锁 + 闸门检查 + 记录。返回 (ok, msg)。"""
        with self.lock:
            if require_armed:
                err = self._check_armed()
                if err:
                    return False, err
            if self.ser is None:
                return False, "串口未打开，指令未下发"
            try:
                txt = self._raw_send(self.ser, obj, wait=wait)
            except Exception as e:
                self.controller_online = False
                self.armed = False
                return False, str(e)
            if txt.strip():
                self.last_feedback = txt.strip()[:400]
            self.last_cmd = obj
            self.cmd_count += 1
            # 每次成功运动刷新 TTL
            self.armed_until = time.time() + float(self.cfg["arm_ttl"])
            return True, "已下发 %s" % json.dumps(obj, ensure_ascii=False)

    def _move_xyzt(self, x, y, z):
        """下发 T:1041；带夹爪角 t（厂商要求 XYZT 一起给，保持夹爪不变）。"""
        L = self.cfg["limit"]
        x = max(L["x"][0], min(L["x"][1], float(x)))
        y = max(L["y"][0], min(L["y"][1], float(y)))
        z = max(L["z"][0], min(L["z"][1], float(z)))
        obj = {"T": 1041, "x": round(x, 2), "y": round(y, 2),
               "z": round(z, 2), "t": round(self.gripper_angle, 3)}
        # 运动类高频指令写入即返回，不逐条等回读（厂商参考实现
        # wait_for_completion=False）。回读只用于 read/health；否则每条
        # 固定等 250ms，前端每 150ms 一条会在锁上堆积，手感严重滞后。
        ok, msg = self._dispatch(obj, wait=0.04)
        if ok:
            self.x, self.y, self.z = x, y, z
        return ok, msg

    def jog(self, axis, direction, step=None):
        with self.lock:
            err = self._check_armed()
            if err:
                return False, err
            d = 1 if direction >= 0 else -1
            # step 可选：前端可传自定义步长（mm），钳制在 1~200，
            # 不传则用配置默认值，保持原有行为不变。
            if step is None:
                s = float(self.cfg["step"]["move"])
            else:
                try:
                    s = float(step)
                except (TypeError, ValueError):
                    return False, "step 必须是数字"
                if s <= 0 or s > 200:
                    return False, "step 超出范围(0,200]mm: %s" % step
            nx, ny, nz = self.x, self.y, self.z
            if axis == "x":
                nx += s * d
            elif axis == "y":
                ny += s * d
            elif axis == "z":
                nz += s * d
            else:
                return False, "未知轴 axis=%s（应为 x/y/z）" % axis
            return self._move_xyzt(nx, ny, nz)

    def move_abs(self, x, y, z):
        with self.lock:
            err = self._check_armed()
            if err:
                return False, err
            return self._move_xyzt(x, y, z)

    def trajectory(self, points, interval=0.06):
        """按坐标序列逐点下发，用于 A→B 形态变换的真实轨迹。

        安全约束：
          - 需要已使能；每一点都过 _move_xyzt 的软限位钳制；
          - 点数上限 200、间隔 20~500ms，避免失控长跑；
          - 每点之间检查 self.armed，急停(disarm/estop)能立即中断；
          - 急停由前端另发 /estop；本方法只负责"点序列 + 软限位 + 可中断"。
        返回 (ok, msg, done_count)，done_count 为已实际下发的点数。
        """
        if not isinstance(points, list) or not points:
            return False, "points 必须是非空数组", 0
        if len(points) > 200:
            return False, "points 点数超过上限 200", 0
        try:
            iv = float(interval)
        except (TypeError, ValueError):
            return False, "interval 必须是数字", 0
        if iv < 0.02 or iv > 0.5:
            return False, "interval 超出范围 [0.02,0.5]s: %s" % interval, 0

        norm = []
        for p in points:
            if not isinstance(p, (list, tuple)) or len(p) < 3:
                return False, "每个点必须是 [x,y,z]，收到: %s" % (p,), 0
            try:
                norm.append((float(p[0]), float(p[1]), float(p[2])))
            except (TypeError, ValueError):
                return False, "点坐标必须是数字: %s" % (p,), 0

        done = 0
        for i, (x, y, z) in enumerate(norm):
            # 每点前检查使能：急停后 armed=False，立即中断，不再下发新点
            with self.lock:
                if not self.armed:
                    return False, "轨迹已中断：未使能或已急停（已下发 %d/%d 点）" % (done, len(norm)), done
                ok, msg = self._move_xyzt(x, y, z)
                if not ok:
                    return False, "轨迹在第 %d 点失败：%s" % (i + 1, msg), done
                done += 1
            if i < len(norm) - 1:
                time.sleep(iv)
        return True, "轨迹完成，已下发 %d 点" % done, done

    def rotate(self, direction):
        with self.lock:
            err = self._check_armed()
            if err:
                return False, err
            d = 1 if direction >= 0 else -1
            step = float(self.cfg["step"]["rot"])
            if self.cfg.get("rot_absolute", False):
                # 旧逻辑：本地累加绝对角。某些下位机会把超范围角钳到端点，
                # 导致左右两个目标都落在同一端 -> 表现为左右同向。
                nr = self.rot + step * d
                rad = round(nr, 3)
            else:
                # 默认：下发带符号的相对量 ±step。无论下位机把 rad 当绝对
                # 还是增量，一正一负的目标必然驱动底座朝相反方向转。
                rad = round(step * d, 3)
                nr = self.rot + step * d
            obj = {"T": 101, "joint": 1, "rad": rad, "spd": 0, "acc": 10}
            ok, msg = self._dispatch(obj, wait=0.04)
            if ok:
                self.rot = nr
            return ok, msg

    def grip(self, action, data=None):
        with self.lock:
            err = self._check_armed()
            if err:
                return False, err
            g = self.cfg["gripper"]
            lo, hi = float(g["open"]), float(g["close"])
            step = float(self.cfg["step"]["grip"])
            na = self.gripper_angle
            if action == "open":
                na = max(lo, na - step)      # 张开 = 角度减小
            elif action == "close":
                na = min(hi, na + step)      # 闭合 = 角度增大
            elif action == "open_full":
                na = lo
            elif action == "close_full":
                na = hi
            elif action == "set":
                # 直接设绝对角度（用于形态复原），钳制到 [lo, hi] 安全范围
                try:
                    target = float(data.get("value"))
                except (TypeError, ValueError):
                    return False, "set 动作需要 value 角度值"
                na = max(lo, min(hi, target))
            else:
                return False, "未知夹爪动作 action=%s" % action
            obj = {"T": 106, "cmd": round(na, 3),
                   "spd": int(g["spd"]), "acc": int(g["acc"])}
            ok, msg = self._dispatch(obj, wait=0.15)
            if ok:
                self.gripper_angle = na
            return ok, msg

    def home(self):
        with self.lock:
            err = self._check_armed()
            if err:
                return False, err
            h = self.cfg["home"]
            return self._move_xyzt(h["x"], h["y"], h["z"])

    def read(self):
        """只读 T:105，不需要使能。"""
        with self.lock:
            if self.ser is None:
                return False, "串口未打开，无法回读"
            ok, msg = self._dispatch({"T": 105}, wait=1.0, require_armed=False)
            return ok, ("回读: " + (self.last_feedback or "(无应答)")) if ok else msg

    def raw_cmd(self, obj):
        """原始透传，仅放行白名单 T 值，且需要使能（除 T:105）。"""
        if not isinstance(obj, dict) or "T" not in obj:
            return False, "缺少 T 字段"
        t = obj["T"]
        wl = set(self.cfg.get("cmd_whitelist", list(CMD_WHITELIST)))
        if t not in wl:
            return False, "T=%s 不在白名单，拒绝下发" % t
        return self._dispatch(obj, require_armed=(t != 105))

    # ------------------------------------------------------------ 状态
    def state(self):
        with self.lock:
            now = time.time()
            # TTL 到期主动收敛 armed 标志，不必等到下一次运动请求
            if self.armed and now > self.armed_until:
                self.armed = False
                self.armed_until = 0.0
            armed = self.armed
            return {
                "ok": True,
                "controller": "online" if self.controller_online else "offline",
                "port": self.port_online,
                "port_config": self.cfg["port"],
                "baud": self.cfg["baud"],
                "armed": armed,
                "arm_ttl_left": round(max(0.0, self.armed_until - now), 1) if armed else 0,
                "pos": {"x": round(self.x, 2), "y": round(self.y, 2),
                        "z": round(self.z, 2), "rot": round(self.rot, 3),
                        "grip": round(self.gripper_angle, 3)},
                "limits": self.cfg["limit"],
                "last_feedback": self.last_feedback,
                "last_error": self.last_error,
                "last_cmd": self.last_cmd,
                "cmd_count": self.cmd_count,
                "uptime": round(time.time() - self.start_time, 1),
                "pyserial": _HAS_SERIAL,
                "proto": "JSON/115200 · T:1041/101/106/105 (厂商实测)",
            }


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "ArmBridge/1.0"

    def log_message(self, fmt, *args):
        # 静默常规访问日志，只留告警
        pass

    def _send(self, code, obj, cors=True):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(200, {"ok": True})

    def do_GET(self):
        b = self.server.bridge
        path = self.path.split("?")[0]
        if path == "/api/arm/state" or path == "/api/state" or path == "/":
            self._send(200, b.state())
        elif path == "/api/arm/health":
            self._send(200, {"ok": True, "controller":
                             "online" if b.controller_online else "offline"})
        else:
            self._send(404, {"ok": False, "error": "unknown GET path: %s" % path})

    def do_POST(self):
        b = self.server.bridge
        path = self.path.split("?")[0]
        data = {}
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n > 0:
                data = json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}")
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}

        if not path.startswith("/api/arm/"):
            self._send(404, {"ok": False, "error": "unknown POST path: %s" % path})
            return
        act = path[len("/api/arm/"):].strip("/")

        try:
            if act == "arm":
                ok, msg = b.arm(data.get("ttl"))
            elif act == "disarm":
                ok, msg = b.disarm()
            elif act == "estop":
                ok, msg = b.estop()
            elif act == "jog":
                ok, msg = b.jog(str(data.get("axis", "")),
                                _to_f(data.get("dir", 0)), data.get("step"))
            elif act == "move":
                ok, msg = b.move_abs(data.get("x"), data.get("y"), data.get("z"))
            elif act == "trajectory":
                ok, msg, _done = b.trajectory(data.get("points"),
                                              data.get("interval", 0.06))
            elif act == "rotate":
                ok, msg = b.rotate(_to_f(data.get("dir", 0)))
            elif act == "grip":
                ok, msg = b.grip(str(data.get("action", "")), data)
            elif act == "home":
                ok, msg = b.home()
            elif act == "read":
                ok, msg = b.read()
            elif act == "cmd":
                ok, msg = b.raw_cmd(data)
            elif act == "rescan":
                r = b.rescan()
                ok, msg = True, ("控制器已就绪" if r else "仍未检测到控制器")
            else:
                ok, msg = False, "未知动作: %s" % act
        except (TypeError, ValueError) as e:
            ok, msg = False, "参数错误: %s" % e
        except Exception as e:
            ok, msg = False, "内部错误: %s: %s" % (type(e).__name__, e)

        out = {"ok": ok, "action": act, "msg": msg}
        out.update(b.state())
        # state() 自带 "ok":True（表示查询本身成功），会覆盖动作结果；
        # 必须写回真实 ok，否则前端会把"未使能/离线被拒"误判成成功。
        out["ok"] = ok
        self._send(200, out)   # 业务失败也用 200，前端读 ok 字段


def _to_f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def main():
    p = argparse.ArgumentParser(description="机械臂 HTTP 转发层 (路线 B)")
    p.add_argument("--host", default=None, help="监听地址，默认配置里的 0.0.0.0")
    p.add_argument("--listen", type=int, default=None, help="监听端口，默认 8090")
    p.add_argument("--port", default=None, help="串口，默认 /dev/ttyUSB1")
    p.add_argument("--baud", type=int, default=None, help="波特率，默认 115200")
    p.add_argument("--no-connect", action="store_true", help="启动时不探测串口")
    args = p.parse_args()

    cfg = load_config()
    if args.host:
        cfg["host"] = args.host
    if args.listen:
        cfg["listen"] = args.listen
    if args.port:
        cfg["port"] = args.port
    if args.baud:
        cfg["baud"] = args.baud

    bridge = ArmBridge(cfg)
    if not args.no_connect:
        bridge.connect()

    httpd = ThreadingHTTPServer((cfg["host"], int(cfg["listen"])), Handler)
    httpd.daemon_threads = True
    httpd.bridge = bridge

    t = threading.Thread(target=bridge.reconnect_loop, name="reconnect", daemon=True)
    t.start()

    log("HTTP 服务已启动: http://%s:%s  (控制器=%s)" %
        (cfg["host"], cfg["listen"],
         "online" if bridge.controller_online else "offline"))
    log("接口: GET /api/arm/state  POST /api/arm/{arm,disarm,estop,jog,move,"
        "trajectory,rotate,grip,home,read,cmd,rescan}")
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        bridge._stop.set()
        with bridge.lock:
            bridge._close_locked()
        httpd.shutdown()
        log("已退出")


if __name__ == "__main__":
    main()
