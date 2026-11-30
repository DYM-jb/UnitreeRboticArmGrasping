#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读设备发现：并发扫网段存活 + 端口，识别树莓派 / 机械臂控制端。

不发任何硬件指令，只做 TCP connect 和 ICMP，纯网络探测。
"""
import concurrent.futures as cf
import ipaddress
import platform
import socket
import subprocess
import sys
import time

PORTS = [22, 80, 443, 5000, 8080, 8081, 8888, 9000]
RPI_OUI = {
    "B827EB", "DCA632", "E45F01", "D83ADD", "2CCF67",
    "28CDC1", "88A29E", "E45F0132",
}
TIMEOUT = 0.35


def ping(ip: str) -> bool:
    """用系统 ping 判存活（Windows/Linux 通用）。"""
    if platform.system().lower().startswith("win"):
        cmd = ["ping", "-n", "1", "-w", "400", ip]
    else:
        cmd = ["ping", "-c", "1", "-W", "1", ip]
    try:
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=3)
        return r.returncode == 0
    except Exception:
        return False


def tcp_open(ip: str, port: int) -> bool:
    s = socket.socket()
    s.settimeout(TIMEOUT)
    try:
        return s.connect_ex((ip, port)) == 0
    finally:
        s.close()


def grab_banner(ip: str, port: int, wait=1.2) -> str:
    """拿 SSH / HTTP 指纹，判断是什么设备。"""
    try:
        s = socket.socket()
        s.settimeout(wait)
        s.connect((ip, port))
        if port == 22:
            data = s.recv(256).decode("utf-8", "replace").strip()
            s.close()
            return data
        req = (f"GET / HTTP/1.0\r\nHost: {ip}\r\n"
               "User-Agent: probe\r\n\r\n").encode()
        s.sendall(req)
        data = b""
        while len(data) < 4096:
            chunk = s.recv(2048)
            if not chunk:
                break
            data += chunk
        s.close()
        text = data.decode("utf-8", "replace")
        first = text.split("\r\n")[0] if text else ""
        # 尝试从 header 里找 Server / Title
        server = ""
        title = ""
        for line in text.split("\r\n"):
            low = line.lower()
            if low.startswith("server:"):
                server = line.strip()
            if "<title>" in low:
                i = low.find("<title>")
                j = low.find("</title>", i)
                if j > i:
                    title = line[i + 7:j].strip()
        parts = [p for p in (first, server, title) if p]
        return " | ".join(parts)[:160]
    except Exception as e:
        return f"(不可读: {type(e).__name__})"


def main():
    nets = sys.argv[1:] or ["192.168.20.0/24"]
    targets = []
    for n in nets:
        try:
            net = ipaddress.ip_network(n, strict=False)
        except ValueError:
            print(f"跳过非法网段: {n}")
            continue
        targets += [str(h) for h in net.hosts()]

    print(f"扫描 {len(targets)} 个地址（只读探测）...")
    t0 = time.time()

    alive = []
    with cf.ThreadPoolExecutor(max_workers=128) as ex:
        futs = {ex.submit(ping, ip): ip for ip in targets}
        for f in cf.as_completed(futs):
            ip = futs[f]
            try:
                if f.result():
                    alive.append(ip)
            except Exception:
                pass
    alive.sort(key=lambda x: tuple(int(p) for p in x.split(".")))
    print(f"\n=== 存活主机 {len(alive)} 台（{time.time()-t0:.1f}s）===")
    for ip in alive:
        print(f"  {ip}")

    if not alive:
        print("(无 ICMP 应答，可能全部禁 ping)")
        return

    print("\n=== 端口探测 ===")
    hits = []
    tasks = []
    with cf.ThreadPoolExecutor(max_workers=128) as ex:
        for ip in alive:
            for p in PORTS:
                tasks.append((ip, p, ex.submit(tcp_open, ip, p)))
        for ip, p, f in tasks:
            try:
                if f.result():
                    hits.append((ip, p))
            except Exception:
                pass

    if not hits:
        print("(存活主机上未发现关注端口开放)")
        return

    hits.sort(key=lambda x: (tuple(int(q) for q in x[0].split(".")), x[1]))
    for ip, p in hits:
        print(f"  {ip}:{p}  开放")

    print("\n=== 指纹识别 ===")
    interesting = [h for h in hits if h[1] in (22, 80, 8081, 5000, 8080)]
    for ip, p in interesting:
        b = grab_banner(ip, p)
        tag = ""
        low = b.lower()
        if "ssh" in low and ("raspbian" in low or "debian" in low):
            tag = "  <-- 很可能是树莓派(SSH)"
        elif p == 8081:
            tag = "  <-- 机械臂控制台端口"
        print(f"  {ip}:{p}  {b}{tag}")


if __name__ == "__main__":
    main()
