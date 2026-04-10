import json

PORT = 5555
PANEL = 8          # rozmiar jednego Sense HAT
MAX_PLAYERS = 8
COLS = 2           # zawsze 2 kolumny
LIVES = 3
PADDLE_LEN = 3
BALL_SPEED  = 10.0       # piksele na sekundę
AD_INTERVAL = (30, 90)  # sekundy między reklamami

# Kolory RGB
C_BG     = (0,   0,   0)
C_BALL   = (255, 255, 255)
C_WALL   = (40,  40,  40)
C_AD     = (255, 204, 0)

LIFE_COLORS = {
    3: (0,   255, 0),
    2: (255, 165, 0),
    1: (255, 0,   0),
    0: (60,  60,  60),   # martwy
}

def send_msg(sock, obj):
    data = json.dumps(obj).encode()
    length = len(data).to_bytes(4, 'big')
    sock.sendall(length + data)

def recv_msg(sock):
    raw = _recv_exactly(sock, 4)
    if not raw:
        return None
    length = int.from_bytes(raw, 'big')
    data = _recv_exactly(sock, length)
    if not data:
        return None
    return json.loads(data.decode())

def _recv_exactly(sock, n):
    buf = b''
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf
