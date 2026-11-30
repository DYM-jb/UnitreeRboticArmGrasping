# -*- coding: utf-8 -*-
"""机械臂网页控制台 —— 跑在【机械臂的树莓派】上，电脑/手机浏览器直接访问。

零 Web 框架依赖：只用 Python 标准库 http.server + pyserial。
树莓派上只要：python3 + pip3 install pyserial

    python3 arm_server.py                       # 自动扫串口
    python3 arm_server.py --port /dev/ttyUSB0 --baud 1000000
    python3 arm_server.py --host 0.0.0.0 --listen 8081

浏览器打开 http://<树莓派IP>:8081/

安全设计：
  1. 默认「卸力」，必须显式点「上扭矩」关节才会动，防止误触发弹出伤人。
  2. 上扭矩时先把目标位置写成当前位置（不会猛地弹向零位）。
  3. 后台每 250ms 读一次全部舵机，温度 >=70°C 或状态字节报过载 -> 自动卸力。
  4. 每个关节有软限位（默认 500~3600，按实测标定改 arm_config.json）。
  5. 夹爪闭合按负载阈值停，不硬顶堵转。
  6. 红色急停 / 页面失焦不会自动上扭矩；关闭页面不自动继续动作。
"""
import argparse
import json
import os
import sys
import threading
import time
import http.server
import socketserver

from arm_bus import (
    StsBus, scan_bus, list_serial_ports,
    REG_TORQUE_ENABLE, POS_MIN, POS_MAX, DEG_PER_STEP,
)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

CFG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "arm_config.json")

DEFAULT_CFG = {
    "_说明": "IDs/限位必须按 arm_probe.py 的实测结果改，默认值只是占位，不要大力动",
    "baud": 1000000,
    "ids": [1, 2, 3, 4, 5, 6],
    "joints": [
        {"id": 1, "name": "底座旋转", "min": 500, "max": 3600, "home": 2048},
        {"id": 2, "name": "大臂抬升", "min": 500, "max": 3600, "home": 2048},
        {"id": 3, "name": "小臂弯折", "min": 500, "max": 3600, "home": 2048},
        {"id": 4, "name": "腕部俯仰", "min": 500, "max": 3600, "home": 2048},
        {"id": 5, "name": "腕部旋转", "min": 500, "max": 3600, "home": 2048},
        {"id": 6, "name": "夹爪", "min": 1200, "max": 2800, "home": 2500},
    ],
    "gripper": {"id": 6, "open": 2500, "close": 1700, "load_limit": 350},
    "temp_limit": 70,
    "load_alarm": 850,
}


def load_cfg():
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print("[warn] 配置读取失败，用默认值:", e, flush=True)
    else:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CFG, f, ensure_ascii=False, indent=2)
        print("[*] 已生成 %s，请按体检结果修改限位/ID" % CFG_PATH, flush=True)
    return dict(DEFAULT_CFG)


CFG = load_cfg()
bus = None
lock = threading.Lock()

state = {
    "connected": False,
    "port": None,
    "baud": None,
    "torque_on": False,
    "servos": {},
    "alarm": None,
    "last_scan": None,
    "bus_stats": {},
}


def joint_by_id(sid):
    for j in CFG["joints"]:
        if j["id"] == sid:
            return j
    return None


def clamp_target(sid, pos):
    j = joint_by_id(sid)
    if j:
        pos = max(j["min"], min(j["max"], int(pos)))
    return max(POS_MIN, min(POS_MAX, int(pos)))


def set_torque_all(on):
    """上扭矩时先写目标=当前位置，避免弹向零位。"""
    global state
    with lock:
        if bus is None:
            return False, "总线未连接"
        ids = CFG["ids"]
        if on:
            items = []
            for sid in ids:
                st = bus.read_status(sid)
                if st:
                    items.append((sid, bytes([st["pos"] & 0xFF,
                                             (st["pos"] >> 8) & 0xFF,
                                             0, 0, 0, 0])))
            if items:
                bus.sync_write(0x2A, 6, items)
                time.sleep(0.03)
        for sid in ids:
            bus.write(sid, REG_TORQUE_ENABLE, b"\x01" if on else b"\x00")
        state["torque_on"] = on
        return True, ("已上扭矩" if on else "已卸力（关节可手动掰动）")


def estop():
    with lock:
        if bus is None:
            return
        for sid in CFG["ids"]:
            try:
                bus.write(sid, REG_TORQUE_ENABLE, b"\x00")
            except Exception:
                pass
    state["torque_on"] = False
    state["alarm"] = "急停已触发，全部关节卸力"


def poll_loop():
    """定时读全部舵机状态 + 安全监控。"""
    next_t = time.time()
    while True:
        with lock:
            b = bus
        if b is not None:
            snap = {}
            for sid in CFG["ids"]:
                st = b.read_status(sid)
                if st is None:
                    snap[sid] = {"ok": False}
                    continue
                st["ok"] = True
                st["status_byte"] = b.read_status_byte(sid)
                st["errors"] = StsBus.decode_status_byte(st["status_byte"])
                st["torque"] = None
                tq = b.read(sid, REG_TORQUE_ENABLE, 1)
                if tq:
                    st["torque"] = tq[0] & 0x01
                snap[sid] = st

            alarm = None
            with lock:
                state["servos"] = snap
                state["bus_stats"] = dict(b.stats)
            for sid, st in snap.items():
                if not st.get("ok"):
                    continue
                if st["temp"] >= CFG["temp_limit"]:
                    alarm = "ID %d 温度 %d°C 超限，已自动卸力" % (sid, st["temp"])
                    break
                if st["status_byte"] and (st["status_byte"] & 0x20):
                    alarm = "ID %d 报过载，已自动卸力" % sid
                    break
                if abs(st["load"]) > CFG["load_alarm"]:
                    alarm = "ID %d 负载 %.0f%% 过高" % (sid, st["load_pct"])
            if alarm:
                estop()
                state["alarm"] = alarm
            elif alarm is None:
                state["alarm"] = None
        next_t += 0.25
        time.sleep(max(0, next_t - time.time()))


# ---------------------------------------------------------------- HTTP
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype, code=200):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8", code)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index"):
            return self._send(HTML, "text/html; charset=utf-8")
        if self.path == "/api/state":
            with lock:
                payload = {
                    "connected": state["connected"],
                    "port": state["port"],
                    "baud": state["baud"],
                    "torque_on": state["torque_on"],
                    "servos": state["servos"],
                    "alarm": state["alarm"],
                    "bus_stats": state["bus_stats"],
                    "cfg": {k: v for k, v in CFG.items()
                            if k in ("ids", "joints", "temp_limit", "load_alarm")},
                }
            return self._json(payload)
        if self.path == "/api/ports":
            return self._json({"ports": list_serial_ports(),
                               "last_scan": state["last_scan"]})
        self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            data = {}
        cmd = data.get("cmd")

        if cmd == "enable":
            ok, msg = set_torque_all(True)
            return self._json({"ok": ok, "msg": msg})
        if cmd == "disable":
            ok, msg = set_torque_all(False)
            return self._json({"ok": ok, "msg": msg})
        if cmd == "estop":
            estop()
            return self._json({"ok": True, "msg": "已急停"})
        if cmd == "rescan":
            ok, msg = do_connect()
            return self._json({"ok": ok, "msg": msg})

        if not state["connected"]:
            return self._json({"ok": False, "msg": "总线未连接"}, 200)
        if not state["torque_on"]:
            return self._json({"ok": False, "msg": "当前是卸力状态，请先点上扭矩"}, 200)

        if cmd == "joint":
            sid = int(data.get("id"))
            pos = clamp_target(sid, data.get("pos", 2048))
            with lock:
                ok = bus.move(sid, pos, time_ms=int(data.get("ms", 0)),
                              speed=int(data.get("speed", 0)), wait=False)
            return self._json({"ok": ok, "pos": pos})

        if cmd == "sync":
            targets = {int(k): clamp_target(int(k), v)
                       for k, v in (data.get("targets") or {}).items()}
            with lock:
                ok = bus.sync_move(targets, time_ms=int(data.get("ms", 0)),
                                   speed=int(data.get("speed", 0)))
            return self._json({"ok": ok, "targets": targets})

        if cmd == "home":
            targets = {j["id"]: clamp_target(j["id"], j["home"])
                       for j in CFG["joints"]}
            with lock:
                ok = bus.sync_move(targets, time_ms=1500)
            return self._json({"ok": ok, "msg": "回中位中", "targets": targets})

        if cmd == "grip":
            g = CFG["gripper"]
            sid = g["id"]
            target = g["close"] if data.get("action") == "close" else g["open"]
            with lock:
                bus.move(sid, clamp_target(sid, target), speed=0, time_ms=0, wait=False)
                # 闭合时按负载阈值停，避免硬顶堵转
                if data.get("action") == "close":
                    deadline = time.time() + 2.0
                    while time.time() < deadline:
                        time.sleep(0.05)
                        st = bus.read_status(sid)
                        if st and abs(st["load"]) >= g["load_limit"]:
                            now = bus.read_status(sid)
                            if now:
                                bus.move(sid, max(POS_MIN, now["pos"] - 20),
                                         time_ms=0, wait=False)
                            break
            return self._json({"ok": True, "action": data.get("action"),
                               "target": target})
        return self._json({"ok": False, "msg": "未知指令"}, 400)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def do_connect():
    global bus
    ports = list_serial_ports()
    candidates = ([CFG.get("port")] if CFG.get("port")
                  else [p["device"] for p in ports])
    bauds = [CFG["baud"]] + [b for b in (1000000, 500000, 250000, 115200)
                             if b != CFG["baud"]]
    for port in candidates:
        if not port:
            continue
        baud, b, found = scan_bus(port, baudrates=bauds, id_max=20,
                                  log=lambda m: print("  " + m, flush=True))
        if b is not None and found:
            with lock:
                bus = b
                state["connected"] = True
                state["port"] = port
                state["baud"] = baud
            msg = "已连接 %s @ %d，ID %s" % (port, baud, found)
            print("[ok] " + msg, flush=True)
            return True, msg
    with lock:
        state["connected"] = False
    return False, "没扫到舵机，检查供电/接线/波特率"


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>机械臂控制台</title>
<style>
:root{--bg:#f6f8fb;--card:#fff;--line:#e4e9f2;--txt:#1b2431;--muted:#66748a;
--accent:#1d4ed8;--ok:#15803d;--warn:#b45309;--bad:#be123c}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
.page{max-width:1000px;margin:0 auto;padding:24px 18px 60px}
header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:18px}
h1{font-size:19px;margin:0;font-weight:650}
.badge{display:inline-flex;align-items:center;gap:6px;background:#fff;border:1px solid var(--line);border-radius:999px;padding:5px 11px;font-size:12px}
.dot{width:8px;height:8px;border-radius:50%;background:#94a3b8}
.dot.on{background:var(--ok)}.dot.off{background:var(--bad)}
.tag{color:var(--muted);font-size:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:13px;padding:16px 18px;margin:14px 0}
.bar{display:flex;gap:9px;flex-wrap:wrap;align-items:center}
button{font:inherit;font-size:13px;border:1px solid var(--line);background:#fff;color:var(--txt);border-radius:9px;padding:9px 14px;cursor:pointer}
button:hover{border-color:var(--accent)}
button.pri{background:var(--accent);color:#fff;border-color:var(--accent)}
button.danger{background:var(--bad);color:#fff;border-color:var(--bad);font-weight:650}
button.on{background:var(--ok);color:#fff;border-color:var(--ok)}
.alarm{background:#fff1f3;border:1px solid #fda4af;color:#9f1239;border-radius:9px;padding:10px 13px;margin-top:12px;font-size:13px;display:none}
.warnbar{background:#fffbeb;border:1px solid #fde68a;color:#92400e;border-radius:9px;padding:10px 13px;margin-bottom:14px;font-size:12.5px}
table{width:100%;border-collapse:collapse;margin-top:6px;font-size:13px}
th{text-align:left;color:var(--muted);font-size:11.5px;font-weight:600;padding:6px 8px;border-bottom:1px solid var(--line)}
td{padding:9px 8px;border-bottom:1px solid #eef2f8;vertical-align:middle}
td.n{font-family:ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums;white-space:nowrap}
input[type=range]{width:100%;accent-color:var(--accent)}
.loadbar{height:5px;background:#eef2f8;border-radius:3px;overflow:hidden;margin-top:3px}
.loadbar i{display:block;height:100%;background:var(--accent);width:0}
.hot{color:var(--bad);font-weight:650}
</style>
</head>
<body>
<div class="page">
<header>
  <h1>ST3215 机械臂控制台</h1>
  <span class="badge"><i class="dot" id="dot"></i><span id="conn">连接中…</span></span>
  <span class="tag" id="port"></span>
  <span class="tag" id="stat" style="margin-left:auto"></span>
</header>

<div class="warnbar">
  默认<b>卸力</b>，关节不会动。确认机械臂周围无人无障碍后，再点「上扭矩」。
  上扭矩时会先把目标位置写成当前位置，不会猛地弹臂。温度 ≥70°C 或报过载会自动卸力。
</div>

<div class="card">
  <div class="bar">
    <button id="btnTorque" class="pri">上扭矩</button>
    <button id="btnHome">回中位</button>
    <button id="btnOpen">夹爪张开</button>
    <button id="btnClose">夹爪闭合</button>
    <button id="btnRescan">重扫总线</button>
    <button id="btnEstop" class="danger" style="margin-left:auto">■ 急停</button>
  </div>
  <div class="alarm" id="alarm"></div>
  <div class="tag" id="msg" style="margin-top:10px"></div>
</div>

<div class="card">
  <table>
    <thead><tr>
      <th style="width:110px">关节</th><th style="width:90px">当前角度</th>
      <th>目标位置（拖动下发）</th><th style="width:100px">负载</th>
      <th style="width:70px">电压</th><th style="width:70px">温度</th>
      <th style="width:80px">状态</th>
    </tr></thead>
    <tbody id="rows"></tbody>
  </table>
</div>

<div class="tag">
  提示：先用 <b>arm_probe.py</b> 体检并按实测改 <b>arm_config.json</b> 里的 ID 与限位；
  默认值是占位，未标定前不要大幅拖动。
</div>
</div>

<script>
var cfg=null, lastRows={};
function post(cmd, extra){
  return fetch('/',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(Object.assign({cmd:cmd},extra||{}))})
    .then(function(r){return r.json()});
}
function toast(m){document.getElementById('msg').textContent=m||'';}
function btn(id,fn){document.getElementById(id).addEventListener('click',function(){
  fn().then(function(r){toast(r.msg||r.ok?'指令已下发':'指令失败');}).catch(function(){toast('请求失败');});
});}
btn('btnTorque',function(){
  var on=document.getElementById('btnTorque').dataset.on==='1';
  return post(on?'disable':'enable');
});
btn('btnHome',function(){return post('home');});
btn('btnOpen',function(){return post('grip',{action:'open'});});
btn('btnClose',function(){return post('grip',{action:'close'});});
btn('btnRescan',function(){return post('rescan');});
document.getElementById('btnEstop').addEventListener('click',function(){
  post('estop').then(function(r){toast(r.msg);refresh();});
});

function refresh(){
  fetch('/api/state').then(function(r){return r.json()}).then(function(s){
    var dot=document.getElementById('dot');
    dot.className='dot '+(s.connected?'on':'off');
    document.getElementById('conn').textContent=s.connected?'已连接':'未连接';
    document.getElementById('port').textContent=(s.port||'')+' @ '+(s.baud||'--');
    var tq=document.getElementById('btnTorque');
    tq.dataset.on=s.torque_on?'1':'0';
    tq.textContent=s.torque_on?'卸力（当前已上扭矩）':'上扭矩';
    tq.className=s.torque_on?'on':'pri';
    var al=document.getElementById('alarm');
    if(s.alarm){al.style.display='block';al.textContent='⚠ '+s.alarm;}else{al.style.display='none';}
    document.getElementById('stat').textContent=
      '收发 '+((s.bus_stats||{}).rx||0)+' 包 · 超时 '+((s.bus_stats||{}).timeout||0);

    cfg=s.cfg;
    var tb=document.getElementById('rows');
    if(!cfg) return;
    var html='';
    cfg.joints.forEach(function(j){
      var st=(s.servos||{})[String(j.id)]||(s.servos||{})[j.id]||{};
      var ok=st.ok;
      var deg=ok?st.deg.toFixed(1):'--';
      var lp=ok?Math.min(100,Math.abs(st.load_pct)):0;
      var v=ok?st.voltage.toFixed(1):'--';
      var t=ok?st.temp:'--';
      var status=ok?((st.status_byte?'异常':'正常')):'读不到';
      var cur=ok?st.pos:j.home;
      lastRows[j.id]=cur;
      html+='<tr><td><b>'+j.name+'</b><br><span class="tag">ID '+j.id+' · '+j.min+'~'+j.max+'</span></td>'
        +'<td class="n">'+deg+'°</td>'
        +'<td><input type="range" min="'+j.min+'" max="'+j.max+'" value="'+cur+'" '
        +'data-id="'+j.id+'" oninput="onSlide(this)"><div class="tag">目标 <span id="t'+j.id+'">'+cur+'</span></div></td>'
        +'<td class="n">'+(ok?st.load_pct.toFixed(0)+'%':'--')
        +'<div class="loadbar"><i style="width:'+lp+'%"></i></div></td>'
        +'<td class="n">'+v+' V</td>'
        +'<td class="n '+(ok&&t>=60?'hot':'')+'">'+t+'°C</td>'
        +'<td class="'+(ok&&st.status_byte?'hot':'')+'">'+status+'</td></tr>';
    });
    tb.innerHTML=html;
  }).catch(function(){});
  setTimeout(refresh,500);
}
var slideTimer={};
function onSlide(el){
  var id=parseInt(el.dataset.id);
  document.getElementById('t'+id).textContent=el.value;
  clearTimeout(slideTimer[id]);
  slideTimer[id]=setTimeout(function(){post('joint',{id:id,pos:parseInt(el.value)});},120);
}
refresh();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description="机械臂网页控制台")
    ap.add_argument("--port", help="串口，如 /dev/ttyUSB0 / COM3")
    ap.add_argument("--baud", type=int, help="波特率，默认 1000000")
    ap.add_argument("--host", default="0.0.0.0", help="监听地址")
    ap.add_argument("--listen", type=int, default=8081, help="端口")
    args = ap.parse_args()
    if args.port:
        CFG["port"] = args.port
    if args.baud:
        CFG["baud"] = args.baud

    print("[*] 扫描总线 ...", flush=True)
    ok, msg = do_connect()
    if not ok:
        print("[!] " + msg + "（页面仍会启动，可点「重扫总线」）", flush=True)

    threading.Thread(target=poll_loop, daemon=True).start()
    url = "http://<树莓派IP>:%d/" % args.listen
    print("[*] 控制台已启动，浏览器打开 %s" % url, flush=True)
    srv = Server((args.host, args.listen), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        estop()
        if bus:
            bus.close()
        print("[*] 已卸力并断开", flush=True)


if __name__ == "__main__":
    main()
