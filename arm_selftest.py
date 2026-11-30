# -*- coding: utf-8 -*-
"""离线自测：不需要舵机、不需要串口，验证协议实现是否正确。

用一个假串口模拟 ST3215 的应答，检查：
  1. 校验和算法
  2. PING / READ / WRITE / SYNC_WRITE 的帧字节
  3. read_status 的 8 字节解析（位置/速度/负载/电压/温度）
  4. 角度 <-> 步数换算
  5. enable(safe) 的写入顺序（必须先写目标位置，再上扭矩）
  6. 校验和错误的帧会被丢弃而不是误用

跑法：python3 arm_selftest.py
"""
import sys

import arm_bus
from arm_bus import StsBus, checksum, deg_to_pos, pos_to_deg


class FakeSerial:
    """模拟一条总线上只有一台 ID=1 的舵机。"""

    def __init__(self, **kw):
        self.written = []
        self.rx = bytearray()
        self.pos = 2048
        self.temp = 32
        self.volt = 121          # 12.1 V
        self.bad_cs = False

    # pyserial 接口
    def reset_input_buffer(self):
        pass

    def flush(self):
        pass

    def close(self):
        pass

    def write(self, frame):
        frame = bytes(frame)
        self.written.append(frame)
        self._respond(frame)
        return len(frame)

    def read(self, n=1):
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    # 假舵机逻辑
    def _push(self, sid, err, data):
        body = bytes([sid, len(data) + 2, err]) + bytes(data)
        cs = checksum(body)
        if self.bad_cs:
            cs = (cs + 1) & 0xFF
        self.rx += b"\xff\xff" + body + bytes([cs])

    def _respond(self, f):
        if len(f) < 6 or f[0] != 0xFF or f[1] != 0xFF:
            return
        sid, ln, instr = f[2], f[3], f[4]
        params = f[5:5 + ln - 2]
        if sid == 0xFE:          # 广播写不回包
            return
        if instr == 0x01:        # PING
            self._push(sid, 0, b"")
        elif instr == 0x02:      # READ
            addr, n = params[0], params[1]
            if addr == 0x38 and n >= 8:
                data = bytes([self.pos & 0xFF, (self.pos >> 8) & 0xFF,
                              0, 0, 0, 0, self.volt, self.temp])
            elif addr == 0x28:
                data = b"\x00"
            elif addr == 0x42:
                data = b"\x00"
            else:
                data = bytes(n)
            self._push(sid, 0, data[:n])
        elif instr == 0x03:      # WRITE
            self._push(sid, 0, b"")


results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print("  %s %s%s" % ("[PASS]" if cond else "[FAIL]", name,
                        ("  " + detail) if detail else ""))


def main():
    # 把 pyserial 换成假串口（任何参数都返回 FakeSerial）
    arm_bus.serial.Serial = lambda *a, **kw: FakeSerial(**kw)

    print("=" * 62)
    print("ST3215 协议离线自测（无需硬件）")
    print("=" * 62)

    print("\n[1] 校验和")
    check("PING 帧校验和 = 0xFB", checksum(bytes([0x01, 0x02, 0x01])) == 0xFB,
          "实际 0x%02X" % checksum(bytes([0x01, 0x02, 0x01])))

    print("\n[2] 帧字节")
    bus = StsBus("FAKE", baudrate=1000000, timeout=0.05)
    fs = bus.ser
    bus.ping(1)
    check("PING 帧 = FF FF 01 02 01 FB",
          fs.written[0] == bytes.fromhex("FF FF 01 02 01 FB"),
          fs.written[0].hex(" ").upper())

    fs.written.clear()
    bus.read(1, 0x38, 8)
    check("READ 0x38×8 帧 = FF FF 01 04 02 38 08 B8",
          fs.written[0] == bytes.fromhex("FF FF 01 04 02 38 08 B8"),
          fs.written[0].hex(" ").upper())

    print("\n[3] 状态解析")
    st = bus.read_status(1)
    check("读到状态", st is not None, str(st))
    if st:
        check("位置 = 2048", st["pos"] == 2048, str(st["pos"]))
        check("角度 = 180.0°", abs(st["deg"] - 180.0) < 0.01, str(st["deg"]))
        check("电压 = 12.1V", abs(st["voltage"] - 12.1) < 0.01, str(st["voltage"]))
        check("温度 = 32°C", st["temp"] == 32, str(st["temp"]))
        check("负载 = 0%", abs(st["load_pct"]) < 0.01, str(st["load_pct"]))

    print("\n[4] 角度换算")
    check("deg_to_pos(180) = 2048", deg_to_pos(180) == 2048, str(deg_to_pos(180)))
    check("pos_to_deg(2048) ≈ 180.0", abs(pos_to_deg(2048) - 180.0) < 0.01,
          "%.2f" % pos_to_deg(2048))
    check("deg_to_pos(90) ≈ 1024", abs(deg_to_pos(90) - 1024) <= 1,
          str(deg_to_pos(90)))

    print("\n[5] 目标位置写入（little-endian）")
    fs.written.clear()
    bus.move(1, 2048, time_ms=0, wait=False)
    frame = fs.written[0]
    # params = addr(1) + 6 字节 = 7，LEN = 7+2 = 9
    check("WRITE 0x2A 帧 = FF FF 01 09 03 2A 00 08 00 00 00 00 C0",
          frame == bytes.fromhex("FF FF 01 09 03 2A 00 08 00 00 00 00 C0"),
          frame.hex(" ").upper())

    print("\n[6] 上扭矩顺序（关键安全项）")
    fs.written.clear()
    bus.enable(1, safe=True)
    kinds = []
    for f in fs.written:
        instr, addr = f[4], (f[5] if len(f) > 5 else None)
        kinds.append((instr, addr))
    check("先读位置再写目标再上扭矩",
          kinds[0][0] == 0x02 and kinds[1][0] == 0x03 and kinds[1][1] == 0x2A
          and kinds[-1][0] == 0x03 and kinds[-1][1] == 0x28,
          " -> ".join("instr%d/addr%s" % (i, ("0x%02X" % a) if a else "-")
                      for i, a in kinds))

    print("\n[7] 同步写（多关节同时动）")
    fs.written.clear()
    bus.sync_move({1: 2048, 2: 1000}, time_ms=500)
    f = fs.written[0]
    # FF FF FE LEN 83 ADDR 06 [01 00 08 F4 01 00 00] [02 E8 03 F4 01 00 00] CHK
    check("广播 ID = 0xFE", f[2] == 0xFE, "0x%02X" % f[2])
    check("指令 = 0x83", f[4] == 0x83)
    check("起始地址 = 0x2A", f[5] == 0x2A)
    check("数据长度 = 6", f[6] == 6)
    check("LEN = (6+1)*2+4 = 18", f[3] == 18, str(f[3]))
    check("帧长与 LEN 一致", len(f) == f[3] + 4, "%d vs %d" % (len(f), f[3] + 4))
    check("包含 ID1 目标 2048", b"\x01\x00\x08" in f)
    check("包含 ID2 目标 1000", b"\x02\xe8\x03" in f)

    print("\n[8] 坏校验和必须被丢弃")
    bus2 = StsBus("FAKE", baudrate=1000000, timeout=0.03)
    bus2.ser.bad_cs = True
    check("坏帧返回 None", bus2.ping(1) is False, "stats=%s" % bus2.stats)
    check("坏帧计入 bad_cs", bus2.stats["bad_cs"] > 0, str(bus2.stats["bad_cs"]))

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print("\n" + "=" * 62)
    print("汇总: %d/%d 通过" % (passed, total))
    print("=" * 62)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
