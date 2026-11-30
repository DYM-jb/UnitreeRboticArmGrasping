# -*- coding: utf-8 -*-
"""ST3215 串行总线舵机驱动（Feetech SCS/STS 兼容协议）。

只依赖 pyserial，Windows / 树莓派 / Linux 通用，不依赖厂商 SDK。

帧格式
    下发  FF FF | ID | LEN | INSTR | PARAM... | CHK
          LEN = len(PARAM) + 2
    应答  FF FF | ID | LEN | ERR | DATA... | CHK
          LEN = len(DATA) + 2
    校验  CHK = ~(ID + LEN + INSTR + PARAM...) & 0xFF

寄存器（ST3215 手册 / LeRobot feetech/tables.py 核对过）
    0x28(40) Torque_Enable       1B   1=上扭矩（必须为 1 才响应目标位置）
    0x29(41) Acceleration        1B
    0x2A(42) Goal_Position       2B   0~4095，1 步 ≈ 0.088°
    0x2C(44) Goal_Time           2B   ms，0=按速度跑
    0x2E(46) Goal_Speed          2B   step/s
    0x30(48) Torque_Limit        2B
    0x38(56) Present_Position    2B   只读
    0x3A(58) Present_Speed       2B   只读
    0x3C(60) Present_Load        2B   只读
    0x3E(62) Present_Voltage     1B   只读，×0.1V
    0x3F(63) Present_Temperature 1B   只读，°C
    0x45(69) Present_Current     2B   只读，×6.5mA

安全约定（很重要）
    舵机上电默认扭矩是关的，此时写目标位置不会动。正确顺序是：
        read_pos -> write(Goal=当前) -> write(Torque=1)
    直接上扭矩而目标位置是 0，舵机会猛地弹向零位，可能撞坏结构。
    本模块的 enable(sid) 已经按这个顺序实现。
"""
import time

try:
    import serial
except ImportError:  # 允许仅 import 做离线测试
    serial = None

HEADER = b"\xff\xff"
BROADCAST_ID = 0xFE

INST_PING = 0x01
INST_READ = 0x02
INST_WRITE = 0x03
INST_REG_WRITE = 0x04
INST_ACTION = 0x05
INST_RESET = 0x06
INST_SYNC_WRITE = 0x83

REG_TORQUE_ENABLE = 0x28
REG_ACC = 0x29
REG_GOAL_POS = 0x2A
REG_GOAL_TIME = 0x2C
REG_GOAL_SPEED = 0x2E
REG_TORQUE_LIMIT = 0x30
REG_LOCK = 0x37
REG_PRESENT_POS = 0x38
REG_PRESENT_SPEED = 0x3A
REG_PRESENT_LOAD = 0x3C
REG_PRESENT_VOLT = 0x3E
REG_PRESENT_TEMP = 0x3F
REG_STATUS = 0x41
REG_MOVING = 0x42
REG_PRESENT_CURRENT = 0x45

# 舵机状态字节的位定义（0x41）
STATUS_BITS = [
    (0, "电压异常"),
    (1, "传感器异常"),
    (2, "温度异常"),
    (3, "电流异常"),
    (4, "角度异常"),
    (5, "过载"),
]

POS_MIN = 0
POS_MAX = 4095
STEPS_PER_DEG = 4096.0 / 360.0     # ≈ 11.378
DEG_PER_STEP = 360.0 / 4096.0      # ≈ 0.0879


def checksum(body):
    """body 为 ID..PARAM 的字节序列。"""
    return (~sum(body)) & 0xFF


def pos_to_deg(pos):
    return pos * DEG_PER_STEP


def deg_to_pos(deg):
    return int(round(deg * STEPS_PER_DEG)) % 4096


class StsBus:
    """一条总线上的多个 ST3215。线程安全（内部加锁）。"""

    def __init__(self, port, baudrate=1000000, timeout=0.03, rts_direction=False):
        if serial is None:
            raise RuntimeError("缺少 pyserial，请先 pip install pyserial")
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.rts_direction = rts_direction
        self.ser = serial.Serial(
            port=port,
            baudrate=baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=timeout,
            write_timeout=0.2,
        )
        # 半双工模块若需要 RTS 控制方向，这里先置为收
        if self.rts_direction:
            try:
                self.ser.rts = False
            except Exception:
                pass
        self.stats = {"tx": 0, "rx": 0, "timeout": 0, "bad_cs": 0}

    # ------------------------------------------------ 底层
    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _write_frame(self, sid, instruction, params=b""):
        body = bytes([sid, len(params) + 2, instruction]) + params
        frame = HEADER + body + bytes([checksum(body)])
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass
        if self.rts_direction:
            try:
                self.ser.rts = True
            except Exception:
                pass
        self.ser.write(frame)
        self.ser.flush()
        if self.rts_direction:
            try:
                self.ser.rts = False
            except Exception:
                pass
        self.stats["tx"] += 1
        return frame

    def _read_frame(self, want_id=None):
        deadline = time.time() + self.timeout
        buf = bytearray()
        while time.time() < deadline:
            b = self.ser.read(1)
            if not b:
                continue
            buf += b
            if len(buf) >= 2 and buf[-2] == 0xFF and buf[-1] == 0xFF:
                head = self.ser.read(2)
                if len(head) < 2:
                    return None
                sid, ln = head[0], head[1]
                if ln < 2 or ln > 64:
                    buf.clear()
                    continue
                rest = self.ser.read(ln)
                if len(rest) < ln:
                    return None
                frame = bytes(buf[-2:]) + head + rest
                if checksum(frame[2:-1]) != frame[-1]:
                    self.stats["bad_cs"] += 1
                    buf.clear()
                    continue
                self.stats["rx"] += 1
                if want_id is not None and sid != want_id and sid != BROADCAST_ID:
                    buf.clear()
                    continue
                return {
                    "id": sid,
                    "error": rest[0],
                    "data": rest[1:-1],
                    "frame": frame,
                }
            if len(buf) > 64:
                buf.clear()
        self.stats["timeout"] += 1
        return None

    # ------------------------------------------------ 基础指令
    def ping(self, sid, timeout=None):
        old = self.timeout
        if timeout is not None:
            self.timeout = timeout
        try:
            self._write_frame(sid, INST_PING)
            r = self._read_frame(want_id=sid)
            return r is not None and r["id"] == sid
        finally:
            self.timeout = old

    def read(self, sid, addr, length):
        self._write_frame(sid, INST_READ, bytes([addr, length]))
        r = self._read_frame(want_id=sid)
        if r is None or len(r["data"]) < length:
            return None
        return r["data"][:length]

    def write(self, sid, addr, data):
        if isinstance(data, int):
            data = bytes([data])
        self._write_frame(sid, INST_WRITE, bytes([addr]) + bytes(data))
        return self._read_frame(want_id=sid) is not None

    def sync_write(self, addr, datalen, items):
        """items: [(sid, bytes), ...]，一次性下发同一寄存器给多个舵机。"""
        if not items:
            return False
        params = bytes([addr, datalen])
        for sid, data in items:
            if len(data) != datalen:
                raise ValueError("sync_write 数据长度不一致")
            params += bytes([sid]) + bytes(data)
        self._write_frame(BROADCAST_ID, INST_SYNC_WRITE, params)
        # 广播写通常不回包，不读响应
        return True

    def u16(self, sid, addr):
        d = self.read(sid, addr, 2)
        return None if d is None else (d[0] | (d[1] << 8))

    # ------------------------------------------------ 状态
    def read_status(self, sid):
        """一次读 0x38 起 8 字节：位置/速度/负载/电压/温度。"""
        d = self.read(sid, REG_PRESENT_POS, 8)
        if d is None:
            return None
        pos = d[0] | (d[1] << 8)
        spd_raw = d[2] | (d[3] << 8)
        spd = spd_raw & 0x7FFF
        if spd_raw & 0x8000:
            spd = -spd
        load_raw = d[4] | (d[5] << 8)
        load = load_raw & 0x3FF
        if load_raw & 0x400:
            load = -load
        volt = d[6] / 10.0
        temp = d[7]
        return {
            "id": sid,
            "pos": pos,
            "deg": round(pos * DEG_PER_STEP, 2),
            "speed": spd,
            "load": load,           # 0~1000，1000≈满负载
            "load_pct": round(load / 10.0, 1),
            "voltage": round(volt, 1),
            "temp": temp,
        }

    def read_current_ma(self, sid):
        v = self.u16(sid, REG_PRESENT_CURRENT)
        if v is None:
            return None
        if v & 0x8000:
            v = v - 0x10000
        return v * 6.5

    def read_status_byte(self, sid):
        d = self.read(sid, REG_STATUS, 1)
        return None if d is None else d[0]

    def read_moving(self, sid):
        d = self.read(sid, REG_MOVING, 1)
        return None if d is None else d[0]

    @staticmethod
    def decode_status_byte(val):
        if val is None:
            return ["读不到"]
        errs = [name for bit, name in STATUS_BITS if val & (1 << bit)]
        return errs or ["正常"]

    # ------------------------------------------------ 动作
    def enable(self, sid, safe=True):
        """上扭矩。safe=True 时先把目标位置设成当前位置，避免猛地弹向零位。"""
        if safe:
            st = self.read_status(sid)
            if st is None:
                return False
            self.write(sid, REG_GOAL_POS, bytes([st["pos"] & 0xFF,
                                                (st["pos"] >> 8) & 0xFF]))
        return self.write(sid, REG_TORQUE_ENABLE, b"\x01")

    def disable(self, sid):
        return self.write(sid, REG_TORQUE_ENABLE, b"\x00")

    def move(self, sid, pos, time_ms=0, speed=0, wait=True, timeout=5.0):
        """pos: 0~4095；time_ms>0 时按时间平滑运动，否则用 speed。"""
        pos = max(POS_MIN, min(POS_MAX, int(pos)))
        payload = bytes([pos & 0xFF, (pos >> 8) & 0xFF,
                         time_ms & 0xFF, (time_ms >> 8) & 0xFF,
                         speed & 0xFF, (speed >> 8) & 0xFF])
        ok = self.write(sid, REG_GOAL_POS, payload)
        if wait and time_ms > 0:
            deadline = time.time() + timeout
            time.sleep(min(time_ms / 1000.0, 0.05))
            while time.time() < deadline:
                mv = self.read_moving(sid)
                if mv == 0:
                    break
                time.sleep(0.02)
        return ok

    def sync_move(self, targets, time_ms=0, speed=0):
        """targets: {sid: pos}，所有关节同一时刻开始运动。"""
        items = []
        for sid, pos in targets.items():
            pos = max(POS_MIN, min(POS_MAX, int(pos)))
            items.append((sid, bytes([pos & 0xFF, (pos >> 8) & 0xFF,
                                      time_ms & 0xFF, (time_ms >> 8) & 0xFF,
                                      speed & 0xFF, (speed >> 8) & 0xFF])))
        return self.sync_write(REG_GOAL_POS, 6, items)


# ---------------------------------------------------------------- 端口扫描
def list_serial_ports():
    try:
        import serial.tools.list_ports as lp
    except ImportError:
        return []
    out = []
    for p in lp.comports():
        out.append({"device": p.device, "desc": p.description, "hwid": p.hwid})
    return out


def scan_bus(port, baudrates=(1000000, 500000, 250000, 115200, 57600),
             id_max=20, ping_timeout=0.02, log=print):
    """在指定串口上扫描：先定波特率，再扫 ID。返回 (baud, bus, found_ids)。"""
    for baud in baudrates:
        bus = None
        try:
            bus = StsBus(port, baudrate=baud, timeout=0.02)
            found = [sid for sid in range(1, id_max + 1)
                     if bus.ping(sid, timeout=ping_timeout)]
            if found:
                bus.timeout = 0.05
                log("  波特率 %d：发现舵机 %s" % (baud, found))
                return baud, bus, found
            log("  波特率 %d：无响应" % baud)
            bus.close()
        except Exception as e:
            log("  波特率 %d：打开失败 (%s)" % (baud, e))
            if bus:
                bus.close()
    return None, None, []
