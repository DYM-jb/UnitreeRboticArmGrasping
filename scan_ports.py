import socket, concurrent.futures
HOST = "192.168.123.161"
PORTS = [22,80,443,554,1883,3000,4000,5000,554,8000,8001,8080,8081,8082,8443,8554,9000,9990,9991,9992,9999,11311]
def chk(p):
    s = socket.socket(); s.settimeout(0.7)
    try:
        s.connect((HOST,p)); return p, True
    except Exception: return p, False
    finally: s.close()
with concurrent.futures.ThreadPoolExecutor(max_workers=len(PORTS)) as ex:
    for p, ok in sorted(ex.map(chk, PORTS)):
        print(f"{p:>6} {'OPEN' if ok else 'closed'}")
