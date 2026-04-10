#!/usr/bin/env python3
"""
SensePong klient
"""
import socket, threading, sys, time, os, curses

try:
    from sense_hat import SenseHat
    sense = SenseHat()
    HAT_MODE = 'real'
except Exception:
    try:
        from sense_emu import SenseHat
        sense = SenseHat()
        HAT_MODE = 'emu'
    except Exception:
        sense = None
        HAT_MODE = 'none'

from shared import *

# ── Stan ─────────────────────────────────────────────────────────────────────

my_pid   = None
panel_x  = None
panel_y  = None
running  = True

last_matrix = None
last_W      = 16
last_H      = 8
last_lives  = {}
last_panels = {}
last_state  = 'waiting'
status_line = ''   # komunikat do wyświetlenia zamiast planszy

state_lock  = threading.Lock()

# hat_locked_until: timestamp do kiedy hat_set_panel jest zablokowany
hat_locked_until = 0.0
hat_lock = threading.Lock()

# ── Sieć ─────────────────────────────────────────────────────────────────────

def send_move(sock, direction):
    try:
        send_msg(sock, {'type': 'move', 'dir': direction})
    except Exception:
        pass

# ── HAT ──────────────────────────────────────────────────────────────────────

def _hat_lock(seconds):
    global hat_locked_until
    with hat_lock:
        hat_locked_until = time.time() + seconds

def _hat_is_locked():
    with hat_lock:
        return time.time() < hat_locked_until

def hat_set_panel(matrix, px, py):
    """Wyświetl fragment planszy — ignoruje wywołanie gdy HAT jest zajęty komunikatem."""
    if sense is None or not matrix or _hat_is_locked():
        return
    pixels = []
    for row in range(PANEL):
        for col in range(PANEL):
            try:
                pixels.append(tuple(matrix[py + row][px + col]))
            except IndexError:
                pixels.append((0, 0, 0))
    sense.set_pixels(pixels)

def hat_show_text(text, fg=(255, 255, 255), bg=(0, 0, 0), lock_secs=None):
    """Przewiń tekst na HAT. lock_secs blokuje hat_set_panel na czas przewijania."""
    if sense is None:
        return
    # Szacowany czas przewijania: ~0.07s na znak + margines
    estimated = len(text) * 0.07 + 1.0
    _hat_lock(lock_secs if lock_secs is not None else estimated)
    def _run():
        sense.show_message(text, scroll_speed=0.07, text_colour=fg, back_colour=bg)
        _hat_lock(0)   # zwolnij blokadę po zakończeniu
    threading.Thread(target=_run, daemon=True).start()

def hat_show_digit(n, color=(255, 255, 0), lock_secs=0.9):
    """Wyświetl cyfrę odliczania i zablokuj HAT na lock_secs."""
    if sense is None:
        return
    _hat_lock(lock_secs)
    sense.show_letter(str(n), text_colour=color)

def hat_flash(color, times=3):
    if sense is None:
        return
    total = times * 0.3 + 0.1
    _hat_lock(total)
    def _run():
        for _ in range(times):
            sense.clear(*color)
            time.sleep(0.15)
            sense.clear()
            time.sleep(0.15)
        _hat_lock(0)
    threading.Thread(target=_run, daemon=True).start()

# ── curses UI ─────────────────────────────────────────────────────────────────

_CELL = {
    tuple(C_BG):           (' ', 0),
    tuple(C_BALL):         ('O', 1),
    tuple(C_AD):           ('$', 2),
    tuple(LIFE_COLORS[3]): ('|', 3),
    tuple(LIFE_COLORS[2]): ('|', 4),
    tuple(LIFE_COLORS[1]): ('|', 5),
    tuple(LIFE_COLORS[0]): ('X', 6),
}

def init_colors():
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_WHITE,   -1)   # piłka
    curses.init_pair(2, curses.COLOR_YELLOW,  -1)   # reklama
    curses.init_pair(3, curses.COLOR_GREEN,   -1)   # 3 życia
    curses.init_pair(4, curses.COLOR_YELLOW,  -1)   # 2 życia
    curses.init_pair(5, curses.COLOR_RED,     -1)   # 1 życie
    curses.init_pair(6, curses.COLOR_BLACK,   -1)   # martwy (niewidoczny)
    curses.init_pair(7, curses.COLOR_CYAN,    -1)   # ramka

def draw_ui(stdscr):
    with state_lock:
        matrix  = last_matrix
        W       = last_W
        H       = last_H
        lives   = last_lives
        panels  = last_panels
        state   = last_state
        status  = status_line
        pid     = my_pid
        px, py  = panel_x, panel_y

    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()
    row = 0

    # ── nagłówek ──
    title = f" SensePong  {W}x{H}  [{state.upper()}] "
    stdscr.addstr(row, 0, title[:max_x], curses.A_BOLD)
    row += 1

    # ── gracze ──
    for pid_s, info in panels.items():
        lv     = int(lives.get(pid_s, 0))
        side   = 'L' if info['panel_x'] == 0 else 'R'
        row_n  = (H - info['panel_y']) // PANEL - 1
        hearts = 'v' * lv + '.' * (LIVES - lv)
        me     = ' <<' if pid_s == str(pid) else ''
        line   = f" P{pid_s}[{side}r{row_n}] [{hearts}]{me}"
        if row < max_y:
            stdscr.addstr(row, 0, line[:max_x])
        row += 1

    # ── status / plansza ──
    if status:
        if row < max_y:
            stdscr.addstr(row, 0, status[:max_x], curses.A_BOLD | curses.color_pair(2))
        row += 1
    elif matrix:
        # ramka góra
        border_top = '+-' + '--' * W + '-+'
        if row < max_y:
            try:
                stdscr.addstr(row, 0, border_top[:max_x], curses.color_pair(7))
            except curses.error:
                pass
        row += 1

        for ri, row_data in enumerate(matrix):
            if row >= max_y:
                break
            x = 0
            try:
                stdscr.addch(row, x, '|', curses.color_pair(7))
            except curses.error:
                pass
            x = 1
            stdscr.addch(row, x, ' ')
            x = 2
            for cell in row_data:
                ch, pair = _CELL.get(tuple(cell), ('?', 0))
                if x + 2 >= max_x:
                    break
                try:
                    attr = curses.color_pair(pair) | (curses.A_BOLD if pair in (1, 3, 4, 5) else 0)
                    stdscr.addstr(row, x, ch + ' ', attr)
                except curses.error:
                    pass
                x += 2
            try:
                stdscr.addch(row, x, '|', curses.color_pair(7))
            except curses.error:
                pass
            row += 1

            # separator między panelami
            if ri % PANEL == PANEL - 1 and ri < H - 1:
                sep = '+~' + '~~' * W + '~+'
                if row < max_y:
                    try:
                        stdscr.addstr(row, 0, sep[:max_x], curses.color_pair(7))
                    except curses.error:
                        pass
                row += 1

        border_bot = '+-' + '--' * W + '-+'
        if row < max_y:
            try:
                stdscr.addstr(row, 0, border_bot[:max_x], curses.color_pair(7))
            except curses.error:
                pass
        row += 1

    hint = " [strzalki] ruch  [q] wyjscie"
    if row < max_y:
        stdscr.addstr(row, 0, hint[:max_x], curses.A_DIM)

    stdscr.refresh()

# ── Wiadomości ────────────────────────────────────────────────────────────────

def handle_message(msg, sock):
    global my_pid, panel_x, panel_y, running
    global last_matrix, last_W, last_H, last_lives, last_panels, last_state, status_line

    mtype = msg.get('type')

    if mtype == 'welcome':
        with state_lock:
            my_pid = msg['pid']

    elif mtype == 'state':
        matrix = msg['matrix']
        W      = msg['W']
        H      = msg['H']
        lives  = msg['lives']
        panels = msg.get('panels', {})
        state  = msg.get('state', 'playing')
        with state_lock:
            last_matrix, last_W, last_H = matrix, W, H
            last_lives, last_panels, last_state = lives, panels, state
            pid_s = str(my_pid)
            if pid_s in panels:
                panel_x = panels[pid_s]['panel_x']
                panel_y = panels[pid_s]['panel_y']
        if panel_x is not None:
            hat_set_panel(matrix, panel_x, panel_y)

    elif mtype == 'countdown':
        n = msg.get('n', 0)
        with state_lock:
            status_line = f'  Start za {n}...'
        hat_show_digit(n, color=(255, 200, 0))

    elif mtype == 'game_start':
        with state_lock:
            status_line = ''
        hat_show_text('GO!', fg=(0, 0, 0), bg=(0, 200, 0))

    elif mtype == 'game_over':
        winner = msg.get('winner')
        with state_lock:
            pid = my_pid
            if winner == pid:
                status_line = '  *** WYGRALES! *** Nowa gra za chwile...'
            else:
                w_str = f'P{winner}' if winner is not None else '??'
                status_line = f'  *** Wygrywa {w_str} *** Nowa gra za chwile...'
        if winner == pid:
            hat_flash((0, 255, 0))
            hat_show_text('WIN!', fg=(0, 0, 0), bg=(0, 200, 0))
        else:
            hat_flash((200, 0, 0))
            hat_show_text(f'{w_str} WIN', fg=(255, 255, 255), bg=(150, 0, 0))

    elif mtype == 'waiting':
        with state_lock:
            status_line = '  Czekam na graczy...'

    elif mtype == 'player_joined':
        total = msg.get('total', 0)
        with state_lock:
            status_line = f'  Dołączył gracz ({total} w grze)...'

    elif mtype == 'ad':
        pass   # widoczne przez piłkę '$' w matrycy

    elif mtype == 'error':
        print(f"[!] {msg.get('msg')}")
        running = False

def recv_loop(sock):
    global running
    while running:
        try:
            msg = recv_msg(sock)
            if msg is None:
                running = False
                break
            handle_message(msg, sock)
        except Exception as e:
            running = False
            break

# ── Główna pętla curses ───────────────────────────────────────────────────────

def curses_main(stdscr, sock):
    global running
    curses.curs_set(0)
    stdscr.nodelay(True)
    stdscr.timeout(50)
    init_colors()

    threading.Thread(target=recv_loop, args=(sock,), daemon=True).start()

    while running:
        key = stdscr.getch()
        if key == curses.KEY_UP:
            send_move(sock, -1)
        elif key == curses.KEY_DOWN:
            send_move(sock, 1)
        elif key in (ord('q'), ord('Q'), 3):   # 3 = Ctrl+C
            running = False
            break
        draw_ui(stdscr)

def main():
    host = sys.argv[1] if len(sys.argv) > 1 else '127.0.0.1'
    print(f"Łączę z {host}:{PORT}...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.connect((host, PORT))
    print("Połączono!")
    if HAT_MODE == 'real':
        print("[HAT] Prawdziwy Sense HAT")
    elif HAT_MODE == 'emu':
        print("[EMU] Emulator Sense HAT")

    try:
        curses.wrapper(curses_main, sock)
    finally:
        sock.close()

if __name__ == '__main__':
    main()
