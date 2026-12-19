"""
Автокликер для игры (v2)

Цикл работы:
  1. Ждёт, пока пройдёт «Утомление» (красная полоса / текст «Утомлены X секунд»)
  2. Считает белые квадратики и кликает столько раз
  3. Когда появляется мини-игра «Истощение», следит за кругом и зоной:
     круг правее нужного места зоны -> удерживает кнопку, иначе -> отпускает
  4. Когда мини-игра исчезла -> снова пункт 1. Так до конца заданного времени.

Установка:  pip install mss pynput numpy scipy
Запуск:     python auto_clicker.py   (на Windows лучше от имени администратора)
Горячие клавиши (работают, даже когда окно игры активно): F6 - старт, F7 - стоп
(действуют на ту вкладку, которая сейчас открыта: «Молоток» или «КАЧАЛКА»)

Вкладка КАЧАЛКА: следит за полосой с зонами и нажимает кнопку, когда указатель
проходит центр оранжевой зоны (если оранжевой нет - зелёной). Во время отдыха
(полосы нет) просто ждёт.
"""
import json
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import mss
import numpy as np
from pynput import keyboard
from scipy import ndimage

try:  # корректные координаты при масштабировании экрана в Windows
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

IS_WIN = sys.platform.startswith("win")
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_clicker_settings.json")

BUTTONS = {"Пробел": "space", "Левая кнопка мыши": "left", "Правая кнопка мыши": "right"}

DEFAULTS = {
    "auto_count": True, "manual_count": "12", "fallback": True,
    "click_btn": "Левая кнопка мыши", "click_delay": "0.05",
    "hold_btn": "Пробел", "threshold": "0.6", "invert": False,
    "wait_game": "2", "hold_time": "3",
    "start_delay": "3", "infinite": False, "hours": "24", "minutes": "0",
    "g_action": "Левая кнопка мыши", "g_lat": "60", "g_tol": "3", "g_cool": "600",
    "g_green": True, "g_start_delay": "2",
}

GYM_BUTTONS = {"Левая кнопка мыши": "left", "Пробел": "space", "E": "e", "F": "f", "R": "r", "Q": "q"}
SCAN = {"space": 0x39, "e": 0x12, "f": 0x21, "r": 0x13, "q": 0x10}  # сканкоды клавиш


# ======================= ввод (SendInput со сканкодами) =======================
if IS_WIN:
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    def _send(inp):
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _key(scan, up):
        i = INPUT(type=1)
        i.u.ki = KEYBDINPUT(0, scan, 0x0008 | (0x0002 if up else 0), 0, 0)  # SCANCODE | KEYUP
        _send(i)

    def _mouse(flag):
        i = INPUT(type=0)
        i.u.mi = MOUSEINPUT(0, 0, 0, flag, 0, 0)
        _send(i)


class Inputs:
    def __init__(self):
        self.pressed = set()
        if not IS_WIN:
            from pynput.keyboard import Controller as KC
            from pynput.mouse import Controller as MC
            self.kb, self.ms = KC(), MC()

    def _set(self, what, is_down):
        (self.pressed.add if is_down else self.pressed.discard)(what)
        if IS_WIN:
            if what in SCAN:
                _key(SCAN[what], not is_down)
            elif what == "left":
                _mouse(0x0002 if is_down else 0x0004)
            else:
                _mouse(0x0008 if is_down else 0x0010)
        else:
            from pynput.keyboard import Key
            from pynput.mouse import Button
            if what in SCAN:
                k = Key.space if what == "space" else what
                (self.kb.press if is_down else self.kb.release)(k)
            else:
                b = Button.left if what == "left" else Button.right
                (self.ms.press if is_down else self.ms.release)(b)

    def down(self, what):
        self._set(what, True)

    def up(self, what):
        self._set(what, False)

    def click(self, what):
        self.down(what)
        time.sleep(0.02)
        self.up(what)

    def release_all(self):
        for w in list(self.pressed):
            self.up(w)


# ======================= экран и распознавание =======================
_tls = threading.local()


def grab(region):
    sct = getattr(_tls, "sct", None)
    if sct is None:
        sct = _tls.sct = mss.mss()
    x, y, w, h = region
    shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
    return np.asarray(shot)[:, :, 2::-1].astype(np.int16)  # BGRA -> RGB


def count_squares(img):
    """Белые (кремовые) закрашенные квадратики."""
    mask = (img.min(axis=2) > 200) & ((img.max(axis=2) - img.min(axis=2)) < 45)
    labels, _ = ndimage.label(mask)
    n = 0
    for i, sl in enumerate(ndimage.find_objects(labels), start=1):
        h = sl[0].stop - sl[0].start
        w = sl[1].stop - sl[1].start
        if h < 8 or w < 8 or not 0.7 <= w / h <= 1.4:
            continue
        if (labels[sl] == i).sum() / (w * h) > 0.75:
            n += 1
    return n


def find_circle_x(img):
    """X-центр светлого круга (маркера) или None."""
    # круг = кремовое кольцо + золотистая середина, примерно круглой формы
    cream = (img[:, :, 0] > 200) & (img[:, :, 1] > 185) & (img[:, :, 2] > 140)
    labels, _ = ndimage.label(cream)
    for i, sl in enumerate(ndimage.find_objects(labels), start=1):
        h = sl[0].stop - sl[0].start
        w = sl[1].stop - sl[1].start
        if not (20 <= w <= 100 and 20 <= h <= 100 and 0.8 <= w / h <= 1.25):
            continue
        sub = img[sl]
        gold = ((sub[:, :, 0] > 170) & (sub[:, :, 1] > 110) & (sub[:, :, 1] < 200)
                & (sub[:, :, 2] < 120) & (sub[:, :, 0] - sub[:, :, 2] > 80)).sum()
        if gold < 25:
            continue
        ring = labels[sl] == i
        if ring.sum() / (w * h) > 0.9:  # сплошное пятно, а не кольцо
            continue
        return float(np.nonzero(ring)[1].mean() + sl[1].start)
    return None


def find_zone(img):
    """Левая и правая граница коричневой зоны (x) или None."""
    r, g, b = img[:, :, 0], img[:, :, 1], img[:, :, 2]
    # тёплый коричнево-золотистый оттенок (R заметно больше B), не слишком яркий
    mask = (r - b >= 15) & (r >= 55) & (r <= 200) & (r >= g - 5)
    cols = list(mask.mean(axis=0) > 0.15) + [False]
    best, start = (0, -1, 0), None
    for x, c in enumerate(cols):
        if c and start is None:
            start = x
        elif not c and start is not None:
            if x - start > best[2]:
                best = (start, x - 1, x - start)
            start = None
    if best[2] < 10:
        return None
    return best[0], best[1]


def red_pixels(img):
    """Сколько красных точек (полоса / текст «Утомлены»)."""
    r, g, b = img[:, :, 0], img[:, :, 1], img[:, :, 2]
    return int(((r >= 90) & (g < r * 0.5) & (b < r * 0.5)).sum())


def is_fatigued(img):
    return red_pixels(img) >= 30


def gym_masks(img):
    """img: RGB int16. Маски оранжевой, зелёной зоны и белого указателя."""
    r, g, b = img[:, :, 0], img[:, :, 1], img[:, :, 2]
    orange = (r > 190) & (g > 120) & (g < 185) & (b < 95) & (r - g > 35)
    green = (g > 110) & (r < 90) & (b < 115) & (g - r > 50)
    white = (r > 235) & (g > 235) & (b > 235)
    return orange, green, white


def gym_zone(mask, min_frac=0.5):
    cols = np.where(mask.sum(axis=0) >= mask.shape[0] * min_frac)[0]
    if cols.size < 3:
        return None
    return int(cols.min()), int(cols.max())


def gym_pointer(white, min_frac=0.6):
    cols = np.where(white.sum(axis=0) >= white.shape[0] * min_frac)[0]
    return float(cols.mean()) if cols.size else None


def fmt(sec):
    sec = max(0, int(sec))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


# ======================= интерфейс =======================
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("mog ascension by exsa")
        self.resizable(False, False)
        self.attributes("-topmost", True)

        self.regions = {"squares": None, "game": None, "fatigue": None, "gym": None}
        self.region_vars = {k: tk.StringVar(value="не выбрана") for k in self.regions}
        self.v = {}
        for k, d in DEFAULTS.items():
            self.v[k] = tk.BooleanVar(value=d) if isinstance(d, bool) else tk.StringVar(value=str(d))

        self.stop_ev = threading.Event()
        self.worker = None
        self._cmd = None
        self._status = "Готово. F6 - старт, F7 - стоп"
        self.status = tk.StringVar(value=self._status)
        self.result = tk.StringVar(value="")
        self.t0 = time.time()
        self.t_end = None
        self.cycles = 0

        self.gym_stop_ev = threading.Event()
        self.gym_worker = None
        self._gstatus = "Готово. Выберите полосу и нажмите F6"
        self.gym_status = tk.StringVar(value=self._gstatus)
        self.gym_result = tk.StringVar(value="")
        self.gym_hits = 0

        self.build_ui()
        self.load()

        self.listener = keyboard.Listener(on_press=self.on_hotkey)
        self.listener.daemon = True
        self.listener.start()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.poll()

    def build_ui(self):
        pad = {"padx": 6, "pady": 3}
        st = ttk.Style(self)
        try:
            st.theme_use("clam")  # в этой теме вкладки можно красить
        except tk.TclError:
            pass
        st.configure("TNotebook", background="#1e1e1e", borderwidth=0, tabmargins=(4, 6, 4, 0))
        st.configure("TNotebook.Tab", font=("Segoe UI", 12, "bold"), padding=(18, 8),
                     background="#3a3a3a", foreground="#bbbbbb", borderwidth=1)
        st.map("TNotebook.Tab",
               background=[("selected", "#f5a623"), ("active", "#5a5a5a")],
               foreground=[("selected", "#000000"), ("active", "#ffffff")],
               expand=[("selected", (0, 2, 0, 0))])
        self.nb = ttk.Notebook(self)
        self.nb.grid()
        f = ttk.Frame(self.nb, padding=6)
        self.nb.add(f, text="  МОЛОТОК  ")
        gtab = ttk.Frame(self.nb, padding=6)
        self.nb.add(gtab, text="  КАЧАЛКА  ")
        self.build_gym_ui(gtab)

        # области
        box = ttk.LabelFrame(f, text="Области экрана (обведите мышью)")
        box.grid(row=0, column=0, sticky="ew", **pad)
        titles = [("squares", "1. Ряд белых квадратиков"),
                  ("game", "2. Мини-игра «Истощение» (полоса с кругом)"),
                  ("fatigue", "3. Утомление (красная полоса и текст)")]
        for i, (key, title) in enumerate(titles):
            ttk.Button(box, text=title, command=lambda k=key: self.select_region(k)).grid(row=i, column=0, sticky="ew", **pad)
            ttk.Label(box, textvariable=self.region_vars[key], width=24).grid(row=i, column=1, sticky="w", **pad)
            ttk.Button(box, text="✕", width=3, command=lambda k=key: self.set_region(k, None)).grid(row=i, column=2, **pad)
        tb = ttk.Frame(box)
        tb.grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Button(tb, text="Проверить распознавание", command=self.test).grid(row=0, column=0, **pad)
        ttk.Button(tb, text="Сохранить снимки областей", command=self.save_shots).grid(row=0, column=1, **pad)
        ttk.Label(box, textvariable=self.result, foreground="#0a5").grid(row=4, column=0, columnspan=3, sticky="w", **pad)

        # клики
        b2 = ttk.LabelFrame(f, text="Клики")
        b2.grid(row=1, column=0, sticky="ew", **pad)
        ttk.Checkbutton(b2, text="Считать квадратики автоматически", variable=self.v["auto_count"]).grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        self.row(b2, 1, "Или число кликов вручную:", ttk.Entry(b2, textvariable=self.v["manual_count"], width=8))
        self.row(b2, 2, "Кнопка клика:", ttk.Combobox(b2, textvariable=self.v["click_btn"], width=20, state="readonly", values=list(BUTTONS)))
        self.row(b2, 3, "Пауза между кликами, сек:", ttk.Entry(b2, textvariable=self.v["click_delay"], width=8))
        ttk.Checkbutton(b2, text="Если квадратиков не найдено - кликать число из поля выше",
                        variable=self.v["fallback"]).grid(row=4, column=0, columnspan=2, sticky="w", **pad)

        # удержание
        b3 = ttk.LabelFrame(f, text="Удержание (мини-игра «Истощение»)")
        b3.grid(row=2, column=0, sticky="ew", **pad)
        self.row(b3, 0, "Что удерживать:", ttk.Combobox(b3, textvariable=self.v["hold_btn"], width=20, state="readonly", values=list(BUTTONS)))
        self.row(b3, 1, "Держать, если круг правее X зоны (0-1):", ttk.Entry(b3, textvariable=self.v["threshold"], width=8))
        ttk.Checkbutton(b3, text="Инвертировать логику (держать, когда круг левее)", variable=self.v["invert"]).grid(row=2, column=0, columnspan=2, sticky="w", **pad)
        self.row(b3, 3, "Ждать появления мини-игры, сек:", ttk.Entry(b3, textvariable=self.v["wait_game"], width=8))
        self.row(b3, 4, "Если область 2 не выбрана, держать, сек:", ttk.Entry(b3, textvariable=self.v["hold_time"], width=8))

        # время
        b4 = ttk.LabelFrame(f, text="Общее время работы")
        b4.grid(row=3, column=0, sticky="ew", **pad)
        ttk.Checkbutton(b4, text="Бесконечно (до нажатия F7)", variable=self.v["infinite"]).grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        self.row(b4, 1, "Часов:", ttk.Entry(b4, textvariable=self.v["hours"], width=8))
        self.row(b4, 2, "Минут:", ttk.Entry(b4, textvariable=self.v["minutes"], width=8))
        self.row(b4, 3, "Задержка перед стартом, сек:", ttk.Entry(b4, textvariable=self.v["start_delay"], width=8))

        btns = ttk.Frame(f)
        btns.grid(row=4, column=0, **pad)
        ttk.Button(btns, text="Старт (F6)", command=self.start).grid(row=0, column=0, padx=6)
        ttk.Button(btns, text="Стоп (F7)", command=self.stop).grid(row=0, column=1, padx=6)
        ttk.Button(btns, text="Тест клика (3 сек)", command=self.test_input).grid(row=0, column=2, padx=6)
        ttk.Label(f, textvariable=self.status, foreground="#555", justify="left").grid(row=5, column=0, sticky="w", **pad)

    @staticmethod
    def row(parent, r, text, widget):
        ttk.Label(parent, text=text).grid(row=r, column=0, sticky="w", padx=6, pady=3)
        widget.grid(row=r, column=1, sticky="w", padx=6, pady=3)

    # ---------- области ----------
    def set_region(self, key, r):
        self.regions[key] = r
        self.region_vars[key].set("не выбрана" if not r else f"x={r[0]} y={r[1]} {r[2]}x{r[3]}")

    def select_region(self, key):
        self.withdraw()
        self.after(250, lambda: self._overlay(key))

    def _overlay(self, key):
        ov = tk.Toplevel(self)
        ov.attributes("-fullscreen", True)
        ov.attributes("-alpha", 0.30)
        ov.attributes("-topmost", True)
        ov.configure(bg="black", cursor="crosshair")
        cv = tk.Canvas(ov, bg="black", highlightthickness=0)
        cv.pack(fill="both", expand=True)
        st = {}

        def down(e):
            st["x"], st["y"] = e.x_root, e.y_root
            st["id"] = cv.create_rectangle(e.x, e.y, e.x, e.y, outline="red", width=2)

        def move(e):
            if "id" in st:
                cv.coords(st["id"], st["x"] - ov.winfo_rootx(), st["y"] - ov.winfo_rooty(), e.x, e.y)

        def up(e):
            if "id" not in st:
                return
            x, y = min(st["x"], e.x_root), min(st["y"], e.y_root)
            w, h = abs(e.x_root - st["x"]), abs(e.y_root - st["y"])
            ov.destroy()
            self.deiconify()
            if w > 5 and h > 5:
                self.set_region(key, (x, y, w, h))

        def cancel(_e=None):
            ov.destroy()
            self.deiconify()

        cv.bind("<ButtonPress-1>", down)
        cv.bind("<B1-Motion>", move)
        cv.bind("<ButtonRelease-1>", up)
        ov.bind("<Escape>", cancel)
        ov.focus_force()

    def test(self):
        lines = []
        try:
            if self.regions["squares"]:
                lines.append(f"Квадратиков: {count_squares(grab(self.regions['squares']))}")
            if self.regions["game"]:
                img = grab(self.regions["game"])
                cx, z = find_circle_x(img), find_zone(img)
                if cx is None:
                    lines.append("Мини-игра: круг не найден")
                elif z is None:
                    lines.append(f"Мини-игра: круг x={cx:.0f}, зона не найдена")
                else:
                    lines.append(f"Мини-игра: круг x={cx:.0f}, зона {z[0]}-{z[1]}, "
                                 f"положение круга {(cx - z[0]) / max(1, z[1] - z[0]):.2f}")
            if self.regions["fatigue"]:
                red = red_pixels(grab(self.regions["fatigue"]))
                lines.append(f"Утомление: {'ДА' if red >= 30 else 'нет'} (красных точек: {red})")
        except Exception as e:
            lines.append(f"Ошибка: {e}")
        self.result.set("\n".join(lines) or "Выберите хотя бы одну область")

    def save_shots(self):
        """Сохраняет снимки областей рядом со скриптом, чтобы видеть, что видит программа."""
        import mss.tools
        done = []
        try:
            for k, r in self.regions.items():
                if r:
                    img = np.ascontiguousarray(grab(r).astype(np.uint8))
                    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"debug_{k}.png")
                    mss.tools.to_png(img.tobytes(), (img.shape[1], img.shape[0]), output=path)
                    done.append(os.path.basename(path))
        except Exception as e:
            self.result.set(f"Ошибка: {e}")
            return
        self.result.set("Сохранено: " + ", ".join(done) if done else "Сначала выберите области")

    def test_input(self):
        """Через 3 сек: 3 клика и удержание 2 сек - проверить, доходит ли ввод до игры."""
        cfg = self.read_cfg()
        if not cfg:
            return

        def job():
            io = Inputs()
            try:
                for s in range(3, 0, -1):
                    self._status = f"Тест через {s}... кликните в игру и наведите мышь на цель"
                    time.sleep(1)
                for i in range(3):
                    io.click(cfg["click_btn"])
                    self._status = f"Тест: клик {i + 1}/3"
                    time.sleep(0.4)
                self._status = "Тест: удерживаю 2 сек"
                io.down(cfg["hold_btn"])
                time.sleep(2)
                io.up(cfg["hold_btn"])
                self._status = "Тест завершён"
            finally:
                io.release_all()

        threading.Thread(target=job, daemon=True).start()

    # ---------- настройки ----------
    def save(self):
        try:
            data = {"vars": {k: x.get() for k, x in self.v.items()}, "regions": self.regions}
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def load(self):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return
        for k, val in data.get("vars", {}).items():
            if k in self.v:
                self.v[k].set(val)
        for k, r in data.get("regions", {}).items():
            if k in self.regions and r:
                self.set_region(k, tuple(r))

    def read_cfg(self):
        v = {k: x.get() for k, x in self.v.items()}
        num = lambda s: float(str(s).replace(",", "."))
        try:
            return dict(
                auto_count=v["auto_count"], fallback=v["fallback"], manual=int(num(v["manual_count"])),
                click_btn=BUTTONS[v["click_btn"]], click_delay=num(v["click_delay"]),
                hold_btn=BUTTONS[v["hold_btn"]], threshold=num(v["threshold"]), invert=v["invert"],
                wait_game=num(v["wait_game"]), hold_time=num(v["hold_time"]),
                start_delay=int(num(v["start_delay"])), infinite=v["infinite"],
                total_sec=num(v["hours"]) * 3600 + num(v["minutes"]) * 60,
                regions=dict(self.regions))
        except (ValueError, KeyError):
            messagebox.showerror("Ошибка", "Проверьте, что все числа введены правильно.")
            return None

    # ---------- управление ----------
    def poll(self):
        cmd, self._cmd = self._cmd, None
        if cmd == "start":
            self.gym_start() if self.nb.index(self.nb.select()) == 1 else self.start()
        elif cmd == "stop":
            self.stop()
            self.gym_stop()
        self.status.set(self._status)
        self.gym_status.set(self._gstatus)
        self.after(80, self.poll)

    def on_hotkey(self, key):
        if key == keyboard.Key.f6:
            self._cmd = "start"
        elif key == keyboard.Key.f7:
            self._cmd = "stop"

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        cfg = self.read_cfg()
        if not cfg:
            return
        self.save()
        self.stop_ev.clear()
        self.worker = threading.Thread(target=self.run, args=(cfg,), daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_ev.set()

    def on_close(self):
        self.stop()
        self.gym_stop()
        self.save()
        self.destroy()

    # ---------- КАЧАЛКА ----------
    def build_gym_ui(self, g):
        pad = {"padx": 6, "pady": 3}
        box = ttk.LabelFrame(g, text="Область экрана")
        box.grid(row=0, column=0, sticky="ew", **pad)
        ttk.Button(box, text="Выбрать полосу с зонами (без квадратиков сверху)",
                   command=lambda: self.select_region("gym")).grid(row=0, column=0, sticky="ew", **pad)
        ttk.Label(box, textvariable=self.region_vars["gym"], width=24).grid(row=0, column=1, sticky="w", **pad)
        ttk.Button(box, text="✕", width=3, command=lambda: self.set_region("gym", None)).grid(row=0, column=2, **pad)
        ttk.Button(box, text="Проверить распознавание", command=self.gym_test).grid(row=1, column=0, sticky="w", **pad)
        ttk.Label(box, textvariable=self.gym_result, foreground="#0a5").grid(row=2, column=0, columnspan=3, sticky="w", **pad)

        b = ttk.LabelFrame(g, text="Настройки")
        b.grid(row=1, column=0, sticky="ew", **pad)
        self.row(b, 0, "Кнопка удара:", ttk.Combobox(b, textvariable=self.v["g_action"], width=20,
                                                     state="readonly", values=list(GYM_BUTTONS)))
        self.row(b, 1, "Упреждение (задержка), мс:", ttk.Entry(b, textvariable=self.v["g_lat"], width=8))
        self.row(b, 2, "Допуск, px:", ttk.Entry(b, textvariable=self.v["g_tol"], width=8))
        self.row(b, 3, "Пауза после удара, мс:", ttk.Entry(b, textvariable=self.v["g_cool"], width=8))
        self.row(b, 4, "Задержка перед стартом, сек:", ttk.Entry(b, textvariable=self.v["g_start_delay"], width=8))
        ttk.Checkbutton(b, text="Если оранжевой зоны нет - целиться в зелёную",
                        variable=self.v["g_green"]).grid(row=5, column=0, columnspan=2, sticky="w", **pad)

        btns = ttk.Frame(g)
        btns.grid(row=2, column=0, **pad)
        ttk.Button(btns, text="Старт (F6)", command=self.gym_start).grid(row=0, column=0, padx=6)
        ttk.Button(btns, text="Стоп (F7)", command=self.gym_stop).grid(row=0, column=1, padx=6)
        ttk.Label(g, textvariable=self.gym_status, foreground="#555", justify="left").grid(row=3, column=0, sticky="w", **pad)
        ttk.Label(g, text="F6/F7 работают для открытой вкладки. Если бьёт поздно - увеличьте упреждение,\n"
                          "если рано - уменьшите.", foreground="#888").grid(row=4, column=0, sticky="w", **pad)

    def gym_test(self):
        reg = self.regions["gym"]
        if not reg:
            self.gym_result.set("Сначала выберите полосу")
            return
        try:
            o, g_, w = gym_masks(grab(reg))
            zo, zg, px = gym_zone(o), gym_zone(g_), gym_pointer(w)
            self.gym_result.set(
                f"Оранжевая: {'x=%d-%d' % zo if zo else 'не найдена'}\n"
                f"Зелёная: {'x=%d-%d' % zg if zg else 'не найдена'}\n"
                f"Указатель: {'x=%.0f' % px if px is not None else 'не найден'}")
        except Exception as e:
            self.gym_result.set(f"Ошибка: {e}")

    def gym_read_cfg(self):
        try:
            num = lambda s: float(str(s).replace(",", "."))
            return dict(action=GYM_BUTTONS[self.v["g_action"].get()], lat=num(self.v["g_lat"].get()) / 1000.0,
                        tol=num(self.v["g_tol"].get()), cool=num(self.v["g_cool"].get()) / 1000.0,
                        start_delay=int(num(self.v["g_start_delay"].get())), green=self.v["g_green"].get(),
                        region=self.regions["gym"])
        except (ValueError, KeyError):
            messagebox.showerror("Ошибка", "Проверьте, что все числа введены правильно.")
            return None

    def gym_start(self):
        if self.gym_worker and self.gym_worker.is_alive():
            return
        if self.worker and self.worker.is_alive():
            self._gstatus = "Сначала остановите вкладку «Молоток» (F7)"
            return
        cfg = self.gym_read_cfg()
        if not cfg:
            return
        if not cfg["region"]:
            self._gstatus = "Сначала выберите область полосы!"
            return
        self.save()
        self.gym_stop_ev.clear()
        self.gym_hits = 0
        self.gym_worker = threading.Thread(target=self.gym_run, args=(cfg,), daemon=True)
        self.gym_worker.start()

    def gym_stop(self):
        self.gym_stop_ev.set()

    def gym_run(self, cfg):
        io = Inputs()
        reg = cfg["region"]
        hist = []
        prev_pred = None
        locked_until = 0.0
        try:
            for s in range(cfg["start_delay"], 0, -1):
                if self.gym_stop_ev.is_set():
                    return
                self._gstatus = f"Старт через {s}... Кликните в окно игры"
                time.sleep(1)
            while not self.gym_stop_ev.is_set():
                o, g_, w = gym_masks(grab(reg))
                zone, kind = gym_zone(o), "оранж."
                if zone is None and cfg["green"]:
                    zone, kind = gym_zone(g_), "зелёная"
                now = time.time()
                if zone is None:
                    hist.clear()
                    prev_pred = None
                    self._gstatus = f"Жду полосу (отдых)... ударов: {self.gym_hits}"
                    time.sleep(0.02)
                    continue
                target = (zone[0] + zone[1]) / 2.0
                px = gym_pointer(w)
                if px is None:
                    time.sleep(0.003)
                    continue
                hist.append((now, px))
                hist = hist[-5:]
                if len(hist) >= 2 and now >= locked_until:
                    (t0, x0), (t1, x1) = hist[0], hist[-1]
                    if t1 > t0:
                        v = (x1 - x0) / (t1 - t0)
                        pred = px + v * cfg["lat"]
                        crossed = prev_pred is not None and (prev_pred - target) * (pred - target) <= 0
                        near = abs(pred - target) <= cfg["tol"]
                        moving_to = (target - px) * v > 0 or near
                        if (crossed or near) and moving_to and abs(v) > 20:
                            io.click(cfg["action"])
                            locked_until = time.time() + cfg["cool"]
                            self.gym_hits += 1
                            hist.clear()
                            prev_pred = None
                            continue
                        prev_pred = pred
                self._gstatus = (f"Работаю ({kind}) цель x={target:.0f} указатель x={px:.0f}\n"
                                 f"Ударов: {self.gym_hits}")
                time.sleep(0.001)
            self._gstatus = f"Остановлено. Ударов: {self.gym_hits}"
        except Exception as e:
            self._gstatus = f"Ошибка: {e}"
        finally:
            io.release_all()

    # ---------- рабочий поток ----------
    def say(self, msg):
        s = f"{msg}\nПрошло {fmt(time.time() - self.t0)}"
        if self.t_end:
            s += f", осталось {fmt(self.t_end - time.time())}"
        self._status = s + f" · циклов: {self.cycles}"

    def run(self, cfg):
        io = Inputs()
        reg = cfg["regions"]
        try:
            for s in range(cfg["start_delay"], 0, -1):
                if self.stop_ev.is_set():
                    return
                self._status = f"Старт через {s}... Кликните в окно игры и наведите мышь на цель"
                time.sleep(1)
            self.t0 = time.time()
            self.t_end = None if cfg["infinite"] else self.t0 + cfg["total_sec"]
            self.cycles = 0

            while not self.stop_ev.is_set():
                if self.t_end and time.time() >= self.t_end:
                    self._status = f"Время вышло. Циклов: {self.cycles}"
                    return
                # 1. утомление
                if reg["fatigue"]:
                    red = red_pixels(grab(reg["fatigue"]))
                    if red >= 30:
                        self.say(f"Утомление (красных точек: {red}), жду...")
                        time.sleep(0.1)
                        continue
                # 2. мини-игра уже идёт
                if reg["game"] and find_circle_x(grab(reg["game"])) is not None:
                    self.minigame(io, cfg)
                    self.cycles += 1
                    continue
                # 3. клики
                if cfg["auto_count"] and reg["squares"]:
                    n = count_squares(grab(reg["squares"]))
                    if n <= 0 and cfg["fallback"]:
                        n = cfg["manual"]
                else:
                    n = cfg["manual"]
                if n <= 0:
                    self.say("Квадратиков нет, жду...")
                    time.sleep(0.15)
                    continue
                for i in range(n):
                    if self.stop_ev.is_set():
                        return
                    if reg["game"] and find_circle_x(grab(reg["game"])) is not None:
                        break
                    io.click(cfg["click_btn"])
                    self.say(f"Клик {i + 1}/{n}")
                    time.sleep(cfg["click_delay"])
                # 4. удержание
                if reg["game"]:
                    until = time.time() + cfg["wait_game"]
                    while time.time() < until and not self.stop_ev.is_set():
                        if find_circle_x(grab(reg["game"])) is not None:
                            self.minigame(io, cfg)
                            break
                        time.sleep(0.03)
                else:
                    self.say(f"Удерживаю {cfg['hold_time']} сек")
                    io.down(cfg["hold_btn"])
                    end = time.time() + cfg["hold_time"]
                    while time.time() < end and not self.stop_ev.is_set():
                        time.sleep(0.02)
                    io.up(cfg["hold_btn"])
                self.cycles += 1
            self._status = "Остановлено"
        except Exception as e:
            self._status = f"Ошибка: {e}"
        finally:
            io.release_all()

    def minigame(self, io, cfg):
        reg = cfg["regions"]["game"]
        btn = cfg["hold_btn"]
        held, lost, t_start = False, 0, time.time()
        last_zone = t_start
        try:
            while not self.stop_ev.is_set() and time.time() - t_start < 90:
                img = grab(reg)
                cx = find_circle_x(img)
                if cx is None:
                    lost += 1
                    if lost > 20:  # круга нет ~0.5 сек -> мини-игра закончилась
                        break
                    time.sleep(0.015)
                    continue
                lost = 0
                zone = find_zone(img)
                if zone is None and time.time() - last_zone > 3:
                    break  # зона не видна 3 сек - выходим, чтобы не зависнуть
                if zone is not None:
                    last_zone = time.time()
                    l, r = zone
                    ratio = (cx - l) / max(1, r - l)
                    want = ratio > cfg["threshold"]
                    if cfg["invert"]:
                        want = not want
                    if want and not held:
                        io.down(btn)
                        held = True
                    elif not want and held:
                        io.up(btn)
                        held = False
                    self.say(f"Истощение: круг {ratio:.2f} -> {'ДЕРЖУ' if held else 'отпущено'}")
                time.sleep(0.01)
        finally:
            if held:
                io.up(btn)


if __name__ == "__main__":
    App().mainloop()
