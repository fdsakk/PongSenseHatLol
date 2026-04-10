#!/usr/bin/env python3
"""
SensePong server
"""
import socket, threading, time, random, math, os, sys
from shared import *

MIN_PLAYERS = 2
RAMP_SECS   = 2.0    # czas przyspieszania po respawnie
RAMP_START  = 0.3    # startowa frakcja prędkości po respawnie (30%)

# ── GameState ─────────────────────────────────────────────────────────────────

class GameState:
    """Enkapsuluje cały stan gry. Jeden lock chroni wszystkie pola."""

    STATES = ('waiting', 'countdown', 'playing', 'game_over')

    def __init__(self):
        self._lock   = threading.Lock()
        self._state  = 'waiting'
        self.winner  = None

        # Gracze: pid -> dict
        self.players  = {}
        self._next_pid = 0

        # Siatka
        self.grid_rows = 0
        self.W = 0
        self.H = 0

        # Piłka
        self.ball = {'x': 0.0, 'y': 0.0, 'dx': 1.0, 'dy': 0.0}
        self._speed_current    = BALL_SPEED
        self._speed_ramp_start = 0.0   # 0 = rampa nieaktywna

        # Reklama
        self.ad_active    = False
        self._last_ad_time = 0.0

    # ── właściwości ──────────────────────────────────────────────────────────

    @property
    def state(self):
        with self._lock:
            return self._state

    def is_state(self, *states):
        with self._lock:
            return self._state in states

    # ── przejścia stanów ─────────────────────────────────────────────────────

    def start_countdown(self):
        with self._lock:
            if self._state not in ('waiting',):
                return False
            self._state = 'countdown'
        threading.Thread(target=self._countdown_sequence, daemon=True).start()
        return True

    def start_playing(self):
        with self._lock:
            self._state = 'playing'

    def trigger_game_over(self, winner_pid):
        with self._lock:
            if self._state == 'game_over':
                return
            self.winner = winner_pid
            self._state = 'game_over'
        threading.Thread(target=self._game_over_sequence, daemon=True).start()

    def reset_to_waiting(self):
        with self._lock:
            for p in self.players.values():
                p['lives']    = LIVES
                p['paddle_y'] = PANEL // 2
            self._init_ball()
            self._state = 'waiting'
            self.winner = None

    def pause(self, reason='waiting'):
        """Przerywa grę gdy za mało graczy."""
        with self._lock:
            if self._state in ('game_over', 'waiting'):
                return
            self._state = 'waiting'

    # ── gracze ───────────────────────────────────────────────────────────────

    def add_player(self, sock, addr):
        with self._lock:
            if len(self.players) >= MAX_PLAYERS:
                return None
            pid = self._next_pid
            self._next_pid += 1
            col, row = self._assign_slot()
            self.players[pid] = {
                'col': col, 'row': row,
                'lives': LIVES,
                'paddle_y': PANEL // 2,
                'sock': sock,
                'addr': str(addr),
            }
            self._recalc_grid()
            if len(self.players) == 1:
                self._init_ball()
        return pid

    def remove_player(self, pid):
        with self._lock:
            if pid not in self.players:
                return
            try:
                self.players[pid]['sock'].close()
            except Exception:
                pass
            del self.players[pid]
            self._recalc_grid()

    def move_paddle(self, pid, direction):
        half = PADDLE_LEN // 2
        with self._lock:
            if pid not in self.players:
                return
            p     = self.players[pid]
            new_y = p['paddle_y'] + direction
            p['paddle_y'] = max(half, min(PANEL - 1 - half, new_y))

    def player_count(self):
        with self._lock:
            return len(self.players)

    def _assign_slot(self):
        occupied = {(p['col'], p['row']) for p in self.players.values()}
        row = 0
        while True:
            for col in range(COLS):
                if (col, row) not in occupied:
                    return col, row
            row += 1

    # ── geometria ─────────────────────────────────────────────────────────────

    def _recalc_grid(self):
        alive_rows = {p['row'] for p in self.players.values() if p['lives'] > 0}
        self.grid_rows = max(1, len(alive_rows))
        self.W = COLS * PANEL
        self.H = self.grid_rows * PANEL

    def panel_origin(self, pid):
        p = self.players[pid]
        return p['col'] * PANEL, self.H - (p['row'] + 1) * PANEL

    def panel_row_of_y(self, y):
        return (self.H - 1 - int(y)) // PANEL

    def find_player_at(self, col, row):
        for pid, p in self.players.items():
            if p['col'] == col and p['row'] == row:
                return pid
        return None

    # ── fizyka ────────────────────────────────────────────────────────────────

    def _normalize(self):
        mag = math.hypot(self.ball['dx'], self.ball['dy'])
        if mag > 0:
            self.ball['dx'] /= mag
            self.ball['dy'] /= mag

    def _init_ball(self):
        self.ball['x'] = self.W / 2.0
        self.ball['y'] = self.H / 2.0
        angle = random.uniform(-math.pi / 5, math.pi / 5)
        sign  = random.choice([-1, 1])
        self.ball['dx'] = sign * math.cos(angle)
        self.ball['dy'] = math.sin(angle)
        self._normalize()
        self._speed_current    = BALL_SPEED
        self._speed_ramp_start = 0.0

    def _respawn(self, pid):
        p = self.players[pid]
        _, py = self.panel_origin(pid)
        mid_y = py + p['paddle_y']
        if p['col'] == 0:
            self.ball['x'], self.ball['dx'] = 2.0, 1.0
        else:
            self.ball['x'], self.ball['dx'] = float(self.W - 3), -1.0
        self.ball['y']  = float(mid_y)
        self.ball['dy'] = random.uniform(-0.5, 0.5)
        self._normalize()
        self._speed_current    = BALL_SPEED * RAMP_START
        self._speed_ramp_start = time.time()

    def _paddle_hit(self, pid, ball_y):
        _, py = self.panel_origin(pid)
        mid   = py + self.players[pid]['paddle_y']
        half  = PADDLE_LEN // 2
        return mid - half <= ball_y <= mid + half

    def _reflect(self, pid, ball_y, dx_sign):
        _, py  = self.panel_origin(pid)
        mid    = py + self.players[pid]['paddle_y']
        offset = (ball_y - mid) / (PADDLE_LEN / 2.0)
        offset = max(-1.0, min(1.0, offset))
        self.ball['dx'] = dx_sign
        self.ball['dy'] = offset * 0.75
        self._normalize()

    def _on_player_hit(self, pid):
        self.players[pid]['lives'] -= 1
        if self.players[pid]['lives'] <= 0:
            alive = [p for p, d in self.players.items() if d['lives'] > 0]
            if len(alive) <= 1:
                winner = alive[0] if alive else None
                return ('game_over', winner)
            self._compact_grid()
            # respawn piłki na środku po zmianie siatki
            self._init_ball()
            return None
        self._respawn(pid)
        return None

    def _compact_grid(self):
        """Usuwa puste rzędy i upewnia się że 2 żywych graczy stoi naprzeciwko siebie."""
        alive_pids = [p for p, d in self.players.items() if d['lives'] > 0]

        # Zbierz zajęte rzędy przez żywych graczy
        occupied_rows = sorted({self.players[p]['row'] for p in alive_pids})

        # Remap: stary rząd -> nowy (kompaktowy)
        row_map = {old: new for new, old in enumerate(occupied_rows)}

        # Wysuń martwych graczy poza siatkę
        for p, d in self.players.items():
            if d['lives'] <= 0:
                d['row'] = -1

        # Przesuń żywych graczy do nowych rzędów
        for p in alive_pids:
            self.players[p]['row'] = row_map[self.players[p]['row']]

        # Jeśli zostało 2 żywych graczy i są w różnych rzędach – posadź ich naprzeciwko (rząd 0)
        if len(alive_pids) == 2:
            p0, p1 = alive_pids
            # upewnij się że są w różnych kolumnach
            if self.players[p0]['col'] == self.players[p1]['col']:
                # wyjątkowy przypadek – przypisz kolumny 0 i 1
                self.players[p0]['col'] = 0
                self.players[p1]['col'] = 1
            self.players[p0]['row'] = 0
            self.players[p1]['row'] = 0

        self._recalc_grid()

    def tick(self, dt):
        """Główny tick fizyki. Wywołuj bez trzymania locka."""
        with self._lock:
            if self._state != 'playing':
                return None

            # Rampa prędkości
            if self._speed_ramp_start > 0:
                elapsed = time.time() - self._speed_ramp_start
                if elapsed >= RAMP_SECS:
                    self._speed_current    = BALL_SPEED
                    self._speed_ramp_start = 0.0
                else:
                    t = elapsed / RAMP_SECS
                    self._speed_current = BALL_SPEED * (RAMP_START + (1.0 - RAMP_START) * t * t)

            step = self._speed_current * dt
            b = self.ball
            b['x'] += b['dx'] * step
            b['y'] += b['dy'] * step
            b['x']  = max(0.0, min(float(self.W - 1), b['x']))
            b['y']  = max(0.0, min(float(self.H - 1), b['y']))

            game_over_trigger = self._check_collisions()

        return game_over_trigger

    def _check_collisions(self):
        """Wywołuj wewnątrz locka. Zwraca ('game_over', winner) lub None."""
        b  = self.ball
        bx, by = b['x'], b['y']

        if b['dx'] < 0 and bx <= 0:
            row = self.panel_row_of_y(by)
            pid = self.find_player_at(0, row)
            if pid is not None and self.players[pid]['lives'] > 0:
                if self._paddle_hit(pid, by):
                    self._reflect(pid, by, +1.0)
                    b['x'] = 1.0
                else:
                    return self._on_player_hit(pid)
            else:
                b['dx'] = abs(b['dx'])
                b['x']  = 1.0

        elif b['dx'] > 0 and bx >= self.W - 1:
            row = self.panel_row_of_y(by)
            pid = self.find_player_at(1, row)
            if pid is not None and self.players[pid]['lives'] > 0:
                if self._paddle_hit(pid, by):
                    self._reflect(pid, by, -1.0)
                    b['x'] = float(self.W - 2)
                else:
                    return self._on_player_hit(pid)
            else:
                b['dx'] = -abs(b['dx'])
                b['x']  = float(self.W - 2)

        if b['y'] <= 0:
            b['y']  = 0.0
            b['dy'] = abs(b['dy'])
        elif b['y'] >= self.H - 1:
            b['y']  = float(self.H - 1)
            b['dy'] = -abs(b['dy'])

        return None

    # ── odliczanie / game over ────────────────────────────────────────────────

    def _countdown_sequence(self):
        for n in (3, 2, 1):
            broadcast({'type': 'countdown', 'n': n})
            print(f"  Start za {n}...")
            time.sleep(1)
        broadcast({'type': 'game_start'})
        print("  >>> GRAJ! <<<")
        time.sleep(1)   # czas na wyświetlenie GO! zanim piłka ruszy
        self.start_playing()

    def _game_over_sequence(self):
        w = self.winner
        broadcast({'type': 'game_over', 'winner': w})
        print(f"\n{'='*30}\n  KONIEC — Wygrywa P{w}\n{'='*30}\n")
        self._run_ad()
        time.sleep(5)
        self.reset_to_waiting()
        if self.player_count() >= MIN_PLAYERS:
            self.start_countdown()

    # ── reklama ───────────────────────────────────────────────────────────────

    def maybe_trigger_ad(self):
        if self.ad_active or not self.is_state('playing'):
            return
        if time.time() - self._last_ad_time > random.randint(*AD_INTERVAL):
            threading.Thread(target=self._run_ad, daemon=True).start()

    def _run_ad(self):
        self.ad_active = True
        text = "  REKLAMA: InPost - Paczkomat czeka na Ciebie!  "
        for i in range(len(text) + self.W):
            if not self.is_state('playing', 'game_over'):
                break
            broadcast({'type': 'ad', 'text': text, 'offset': i})
            time.sleep(0.12)
        self.ad_active      = False
        self._last_ad_time  = time.time()

    # ── snapshot do broadcastu ────────────────────────────────────────────────

    def snapshot(self):
        """Zwraca (matrix, lives, panels, W, H, state) bez trzymania locka długo."""
        with self._lock:
            h, w = self.H, self.W
            if h == 0 or w == 0:
                return None
            m = [[list(C_BG) for _ in range(w)] for _ in range(h)]
            for pid, p in self.players.items():
                color = list(LIFE_COLORS.get(p['lives'], LIFE_COLORS[0]))
                _, py = self.panel_origin(pid)
                half  = PADDLE_LEN // 2
                mid   = py + p['paddle_y']
                x_col = 0 if p['col'] == 0 else w - 1
                for d in range(-half, half + 1):
                    gy = mid + d
                    if py <= gy < py + PANEL and 0 <= gy < h:
                        m[gy][x_col] = color
            bx = int(round(self.ball['x']))
            by = int(round(self.ball['y']))
            if 0 <= bx < w and 0 <= by < h:
                m[by][bx] = list(C_AD if self.ad_active else C_BALL)
            lives  = {str(pid): p['lives'] for pid, p in self.players.items()}
            panels = {str(pid): {'panel_x': p['col'] * PANEL,
                                 'panel_y': h - (p['row'] + 1) * PANEL}
                      for pid, p in self.players.items()}
            return m, lives, panels, w, h, self._state


# Singleton
gs = GameState()

# ── Sieć ─────────────────────────────────────────────────────────────────────

def broadcast(msg):
    with gs._lock:
        targets = [(pid, p['sock']) for pid, p in gs.players.items()]
    dead = []
    for pid, sock in targets:
        try:
            send_msg(sock, msg)
        except Exception:
            dead.append(pid)
    for pid in dead:
        remove_player(pid)

def broadcast_state():
    snap = gs.snapshot()
    if snap is None:
        return None
    matrix, lives, panels, w, h, state = snap
    broadcast({
        'type':   'state',
        'matrix': matrix,
        'lives':  lives,
        'W': w, 'H': h,
        'panels': panels,
        'state':  state,
    })
    return matrix

# ── Terminal ──────────────────────────────────────────────────────────────────

_CELL_SRV = {
    tuple(C_BG):           '..',
    tuple(C_BALL):         'OO',
    tuple(C_AD):           '$$',
    tuple(LIFE_COLORS[3]): '||',
    tuple(LIFE_COLORS[2]): '||',
    tuple(LIFE_COLORS[1]): '||',
    tuple(LIFE_COLORS[0]): 'XX',
}

def render_terminal(matrix):
    if not matrix:
        return
    w = gs.W
    h = gs.H
    os.write(1, b'\033[H')
    out = [f"SensePong | {gs.player_count()} graczy | {w}x{h} | {gs.state.upper():<12}",
           '+-' + '--' * w + '-+']
    for ri, row_data in enumerate(matrix):
        line = '| '
        for cell in row_data:
            line += _CELL_SRV.get(tuple(cell), '??')
        line += ' |'
        out.append(line)
        if ri % PANEL == PANEL - 1 and ri < h - 1:
            out.append('+~' + '~~' * w + '~+')
    out.append('+-' + '--' * w + '-+')
    with gs._lock:
        for pid, p in gs.players.items():
            hearts = 'v' * p['lives'] + '.' * (LIVES - p['lives'])
            side   = 'L' if p['col'] == 0 else 'R'
            out.append(f" P{pid}[{side}r{p['row']}] [{hearts}] {p['addr']}")
    sys.stdout.write('\n'.join(out) + '\n\033[J')
    sys.stdout.flush()

# ── Obsługa graczy ────────────────────────────────────────────────────────────

def add_player(sock, addr):
    pid = gs.add_player(sock, addr)
    if pid is None:
        send_msg(sock, {'type': 'error', 'msg': 'Serwer pełny'})
        sock.close()
        return None
    with gs._lock:
        p = gs.players[pid]
        col, row = p['col'], p['row']
    print(f"[+] P{pid} dołączył col={col} row={row} {addr} ({gs.player_count()} graczy)")
    send_msg(sock, {'type': 'welcome', 'pid': pid, 'col': col, 'row': row})
    broadcast({'type': 'player_joined', 'pid': pid, 'total': gs.player_count()})
    if gs.player_count() >= MIN_PLAYERS and gs.is_state('waiting'):
        gs.start_countdown()
    return pid

def remove_player(pid):
    gs.remove_player(pid)
    print(f"[-] P{pid} rozłączył się ({gs.player_count()} graczy)")
    if gs.player_count() < MIN_PLAYERS and gs.is_state('playing', 'countdown'):
        gs.pause()
        broadcast({'type': 'waiting', 'msg': 'Za mało graczy'})

def handle_client(sock, addr):
    pid = add_player(sock, addr)
    if pid is None:
        return
    try:
        while True:
            msg = recv_msg(sock)
            if msg is None:
                break
            if msg.get('type') == 'move' and gs.is_state('playing'):
                gs.move_paddle(pid, msg.get('dir', 0))
    except Exception as e:
        print(f"[!] Błąd {addr}: {e}")
    finally:
        remove_player(pid)

# ── Pętla główna ──────────────────────────────────────────────────────────────

def game_loop():
    TICK = 0.05
    prev = time.time()
    os.write(1, b'\033[2J')

    while True:
        now = time.time()
        dt  = min(now - prev, 0.1)
        prev = now

        if gs.player_count() > 0:
            result = gs.tick(dt)
            if result is not None:
                _, winner = result
                gs.trigger_game_over(winner)

            if gs.is_state('playing'):
                gs.maybe_trigger_ad()

            matrix = broadcast_state()
            render_terminal(matrix)

        elapsed = time.time() - now
        time.sleep(max(0, TICK - elapsed))

def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(('', PORT))
    srv.listen(MAX_PLAYERS)
    print(f"SensePong nasłuchuje na porcie {PORT}, czeka na {MIN_PLAYERS}+ graczy")
    threading.Thread(target=game_loop, daemon=True).start()
    while True:
        sock, addr = srv.accept()
        threading.Thread(target=handle_client, args=(sock, addr), daemon=True).start()

if __name__ == '__main__':
    main()
