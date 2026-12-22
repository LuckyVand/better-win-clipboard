"""Clipboard History: Win+V-style floating panel with drag-to-reorder pinned items, search, editing, and configurable retention."""
import base64
import ctypes
import json
import logging
import os
import queue
import sys
import time
import tkinter as tk
import winreg
from tkinter import font as tkfont, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history as hist  # noqa: E402
import win32_clip as wc  # noqa: E402

CONFIG_PATH = os.path.join(hist.DATA_DIR, 'config.json')
ASSET_ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'icon.ico')
ICON_PATH = ASSET_ICON_PATH if os.path.exists(ASSET_ICON_PATH) else os.path.join(hist.DATA_DIR, 'icon.ico')
# WINDOW_POS empty = open near mouse cursor; set ('x,y') after dragging the window.
DEFAULT_CONFIG = {
    'RETENTION_DAYS': 30,
    'HOTKEY': 'win+v',
    'MAX_ITEM_MB': 64,
    'START_WITH_WINDOWS': 1,
    'WINDOW_SIZE': '',
    'WINDOW_POS': '',
}
EDGE_CURSORS = {
    'n': 'sb_v_double_arrow', 's': 'sb_v_double_arrow',
    'e': 'sb_h_double_arrow', 'w': 'sb_h_double_arrow',
    'nw': 'size_nw_se', 'se': 'size_nw_se',
    'ne': 'size_ne_sw', 'sw': 'size_ne_sw',
}
RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'ClipboardHistory'
PAGE_SIZE = 60

GLYPHS = {
    'pin': '\ue718', 'pinned': '\ue840', 'delete': '\ue74d',
    'settings': '\ue713', 'close': '\ue711', 'search': '\ue721', 'edit': '\ue70f',
}
EDITABLE_TYPES = {'TEXT', 'TABLE'}
THEMES = {
    'light': dict(bg='#F3F3F3', card='#FFFFFF', hover='#EEF4FB', border='#E3E3E3', text='#1B1B1B',
                  sub='#6E6E6E', accent='#005FB8'),
    'dark': dict(bg='#202020', card='#2B2B2B', hover='#33404D', border='#3A3A3A', text='#F3F3F3',
                 sub='#A6A6A6', accent='#60CDFF'),
}
TYPE_LABELS = {'TEXT': 'Text', 'TABLE': 'Table', 'IMAGE': 'Image', 'FILE': 'Files'}


def load_config():
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            return {**DEFAULT_CONFIG, **json.load(f)}
    except (OSError, ValueError):
        return dict(DEFAULT_CONFIG)


def save_config(cfg):
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def set_autostart(enable):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enable:
            pythonw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{pythonw}" "{os.path.abspath(__file__)}"')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def windows_theme():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
            return 'light' if winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] else 'dark'
    except OSError:
        return 'light'


def rounded_rect(canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2,
           x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


class App:
    def __init__(self):
        self.cfg = load_config()
        self.conn = hist.connect()
        self.queue = queue.Queue()
        wc.create_icon(ICON_PATH)
        self.listener = wc.Listener(self.queue, self.cfg['HOTKEY'], ICON_PATH, self.cfg['MAX_ITEM_MB'] * 2**20)
        self.listener.start()
        self.listener.ready.wait(5)

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = lambda *a: logging.error('Window callback error', exc_info=a)
        self.root.iconbitmap(default=ICON_PATH)
        self.scale = self.root.winfo_fpixels('1i') / 96
        self.theme = THEMES[windows_theme()]
        self.init_fonts()
        self.build_ui()

        self.target_hwnd = None
        self.visible = False
        self.shown_at = 0
        self.menu_open = False
        self.settings_win = None
        self.hwnd = None
        self.cards, self.images = [], []
        self.hover = self.sel = None
        self.press = self.drag = None
        self.loaded, self.has_more, self.bottom_y = 0, False, 0
        self._search_job = self._redraw_job = None
        self.move_state = self.resize_state = None

        self.run_expiry()
        if self.cfg['START_WITH_WINDOWS']:
            set_autostart(True)
        if not self.listener.hotkey_ok:
            self.root.after(500, self.warn_hotkey)
        self.root.after(40, self.poll_events)

    def px(self, n):
        return int(round(n * self.scale))

    def init_fonts(self):
        families = set(tkfont.families())
        icon_font = next((f for f in ('Segoe Fluent Icons', 'Segoe MDL2 Assets') if f in families), 'Segoe UI Symbol')
        self.f_text = tkfont.Font(family='Segoe UI', size=10)
        self.f_meta = tkfont.Font(family='Segoe UI', size=8)
        self.f_title = tkfont.Font(family='Segoe UI Semibold', size=11)
        self.f_section = tkfont.Font(family='Segoe UI Semibold', size=9)
        self.f_icon = tkfont.Font(family=icon_font, size=10)
        self.avg_char = max(1, self.f_text.measure('abcdefghij') / 10)

    # ---------- window layout ----------
    def build_ui(self):
        t, r = self.theme, self.root
        self.list_width = self.window_size()[0] - self.px(24)
        r.overrideredirect(True)
        r.attributes('-topmost', True)
        r.configure(bg=t['bg'], highlightthickness=1, highlightbackground=t['border'])
        r.bind('<Motion>', self.update_edge_cursor)
        r.bind('<ButtonPress-1>', self.resize_start)
        r.bind('<B1-Motion>', self.resize_drag)
        r.bind('<ButtonRelease-1>', self.resize_end)

        header = tk.Frame(r, bg=t['bg'])
        header.pack(fill='x', padx=self.px(12), pady=(self.px(10), self.px(8)))
        title = tk.Label(header, text='Clipboard History', font=self.f_title, bg=t['bg'], fg=t['text'])
        title.pack(side='left')
        for widget in (header, title):
            widget.bind('<ButtonPress-1>', self.move_start)
            widget.bind('<B1-Motion>', self.move_drag)
            widget.bind('<ButtonRelease-1>', self.move_end)
        for glyph, action in (('close', self.hide), ('settings', self.open_settings)):
            btn = tk.Label(header, text=GLYPHS[glyph], font=self.f_icon, bg=t['bg'], fg=t['sub'], cursor='hand2',
                           padx=self.px(6), pady=self.px(2))
            btn.pack(side='right')
            btn.bind('<Button-1>', lambda e, a=action: a())
            btn.bind('<Enter>', lambda e, b=btn: b.configure(fg=t['accent']))
            btn.bind('<Leave>', lambda e, b=btn: b.configure(fg=t['sub']))

        search_box = tk.Frame(r, bg=t['card'], highlightthickness=1, highlightbackground=t['border'],
                              highlightcolor=t['accent'])
        search_box.pack(fill='x', padx=self.px(12), pady=(0, self.px(8)))
        tk.Label(search_box, text=GLYPHS['search'], font=self.f_icon, bg=t['card'], fg=t['sub']).pack(
            side='left', padx=(self.px(8), 0))
        self.search_var = tk.StringVar()
        self.entry = tk.Entry(search_box, textvariable=self.search_var, relief='flat', bd=0, bg=t['card'], fg=t['text'],
                              insertbackground=t['text'], font=self.f_text)
        self.entry.pack(side='left', fill='x', expand=True, padx=self.px(6), pady=self.px(6))
        self.placeholder = tk.Label(search_box, text='Search', font=self.f_text, bg=t['card'], fg=t['sub'])
        self.placeholder.place(in_=self.entry, x=0, rely=0.5, anchor='w')
        self.placeholder.bind('<Button-1>', lambda e: self.entry.focus_set())
        self.search_var.trace_add('write', lambda *_: self.schedule_search())

        tabs_bar = tk.Frame(r, bg=t['bg'])
        tabs_bar.pack(fill='x', padx=self.px(12), pady=(0, self.px(8)))
        self.tab_labels = {}
        for tab in ('recent', 'pinned'):
            tab_frame = tk.Frame(tabs_bar, bg=t['bg'], cursor='hand2')
            tab_frame.pack(side='left', padx=(0, self.px(16)))
            label = tk.Label(tab_frame, font=self.f_section, bg=t['bg'], cursor='hand2')
            label.pack()
            underline = tk.Frame(tab_frame, height=self.px(3), bg=t['bg'])
            underline.pack(fill='x', pady=(self.px(2), 0))
            for widget in (tab_frame, label):
                widget.bind('<Button-1>', lambda e, tb=tab: self.switch_tab(tb))
            self.tab_labels[tab] = (label, underline)
        self.tab = 'recent'

        self.canvas = tk.Canvas(r, bg=t['bg'], highlightthickness=0, bd=0, width=self.list_width,
                                yscrollincrement=self.px(24))
        self.canvas.pack(fill='both', expand=True, padx=self.px(12), pady=(0, self.px(10)))
        c = self.canvas
        c.bind('<Configure>', self.on_list_resize)
        c.bind('<Motion>', self.on_mouse_move)
        c.bind('<Leave>', lambda e: self.paint(hover=None))
        c.bind('<ButtonPress-1>', self.on_press)
        c.bind('<B1-Motion>', self.on_drag)
        c.bind('<ButtonRelease-1>', self.on_release)
        c.bind('<Button-3>', self.on_context_menu)
        r.bind('<MouseWheel>', self.on_scroll)
        r.bind('<Escape>', lambda e: self.hide())
        r.bind('<Down>', lambda e: self.move_sel(1))
        r.bind('<Up>', lambda e: self.move_sel(-1))
        r.bind('<Next>', lambda e: self.move_sel(5))
        r.bind('<Prior>', lambda e: self.move_sel(-5))
        r.bind('<Return>', lambda e: self.paste_sel(False))
        r.bind('<Shift-Return>', lambda e: (self.paste_sel(True), 'break')[1])
        r.bind('<Control-p>', lambda e: self.toggle_pin_sel())
        r.bind('<Control-e>', lambda e: self.cards and self.sel is not None and self.cards[self.sel]['editable']
               and self.edit_item(self.cards[self.sel]['id']))
        r.bind('<Delete>', self.delete_sel)
        r.bind('<Tab>', lambda e: (self.switch_tab('pinned' if self.tab == 'recent' else 'recent'), 'break')[1])

    # ---------- move & resize ----------
    def window_size(self):
        try:
            w, h = map(int, self.cfg['WINDOW_SIZE'].split('x'))
            return w, h
        except ValueError:
            return self.px(400), self.px(580)

    def edge_side(self, e):
        if e.widget is not self.root:
            return ''
        margin, w, h = self.px(8), self.root.winfo_width(), self.root.winfo_height()
        return (('n' if e.y < margin else 's' if e.y > h - margin else '') +
                ('w' if e.x < margin else 'e' if e.x > w - margin else ''))

    def update_edge_cursor(self, e):
        if not self.resize_state:
            self.root.configure(cursor=EDGE_CURSORS.get(self.edge_side(e), ''))

    def resize_start(self, e):
        side = self.edge_side(e)
        if side:
            x, y, w, h = self.geometry()
            self.resize_state = (side, e.x_root, e.y_root, x, y, w, h)

    def resize_drag(self, e):
        if not self.resize_state:
            return
        side, x0, y0, x, y, w, h = self.resize_state
        dx, dy = e.x_root - x0, e.y_root - y0
        new_w, new_h = w, h
        if 'e' in side:
            new_w = max(self.px(300), w + dx)
        if 'w' in side:
            new_w = max(self.px(300), w - dx)
            x += w - new_w
        if 's' in side:
            new_h = max(self.px(260), h + dy)
        if 'n' in side:
            new_h = max(self.px(260), h - dy)
            y += h - new_h
        self.root.geometry(f'{new_w}x{new_h}+{x}+{y}')

    def resize_end(self, e):
        if self.resize_state:
            self.resize_drag(e)
            self.resize_state = None
            self.root.configure(cursor='')
            self.save_geometry(save_pos=bool(self.cfg['WINDOW_POS']))

    def move_start(self, e):
        self.move_state = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def move_drag(self, e):
        if self.move_state:
            self.root.geometry(f'+{e.x_root - self.move_state[0]}+{e.y_root - self.move_state[1]}')

    def move_end(self, e):
        if self.move_state:
            self.move_drag(e)
            self.move_state = None
            self.save_geometry(save_pos=True)

    def geometry(self):
        size, x, y = self.root.geometry().split('+', 2)
        w, h = size.split('x')
        return int(x), int(y), int(w), int(h)

    def save_geometry(self, save_pos):
        x, y, w, h = self.geometry()
        self.cfg['WINDOW_SIZE'] = f'{w}x{h}'
        if save_pos:
            self.cfg['WINDOW_POS'] = f'{x},{y}'
        save_config(self.cfg)

    def on_list_resize(self, e):
        if e.width != self.list_width:
            self.list_width = e.width
            if self._redraw_job:
                self.root.after_cancel(self._redraw_job)
            self._redraw_job = self.root.after(60, lambda: self.render(keep_scroll=True))

    def switch_tab(self, tab):
        self.tab = tab
        self.sel = 0
        self.render()

    def paint_tabs(self):
        _, pinned_count, _ = hist.stats(self.conn)
        names = {'recent': 'Recent', 'pinned': f'Pinned ({pinned_count})'}
        for tab, (label, underline) in self.tab_labels.items():
            active = tab == self.tab and not self.search_var.get().strip()
            label.configure(text=names[tab], fg=self.theme['text'] if active else self.theme['sub'])
            underline.configure(bg=self.theme['accent'] if active else self.theme['bg'])

    # ---------- list rendering ----------
    def render(self, keep_scroll=False):
        c = self.canvas
        top = c.yview()[0] if keep_scroll else 0
        limit = max(PAGE_SIZE, self.loaded) if keep_scroll else PAGE_SIZE
        c.delete('all')
        self.cards, self.images = [], []
        self.hover = None
        query = self.search_var.get().strip()
        pinned, recent, self.has_more = hist.list_items(self.conn, query, limit)
        if not query:
            if self.tab == 'pinned':
                recent, self.has_more = [], False
            else:
                pinned = []
        self.loaded = len(recent)
        y = 0
        if pinned:
            y = self.draw_section('Pinned' if query else 'Drag an item to reorder', y)
            for clip in pinned:
                y = self.draw_card(clip, y)
        if recent:
            if query:
                y = self.draw_section('Recent', y)
            for clip in recent:
                y = self.draw_card(clip, y)
        if not self.cards:
            empty = ('No results' if query else 'Nothing copied yet' if self.tab == 'recent' else
                     'No pinned items.\nClick the pin icon on an item to pin it.')
            c.create_text(self.list_width / 2, self.px(60), text=empty, font=self.f_text, fill=self.theme['sub'],
                          justify='center')
        self.paint_tabs()
        self.bottom_y = y
        c.configure(scrollregion=(0, 0, self.list_width, max(y, 1)))
        if self.sel is not None:
            self.sel = min(self.sel, len(self.cards) - 1) if self.cards else None
        self.paint()
        c.yview_moveto(top)

    def load_more(self):
        if not self.has_more:
            return
        _, recent, self.has_more = hist.list_items(self.conn, self.search_var.get().strip(), PAGE_SIZE, self.loaded)
        self.loaded += len(recent)
        y = self.bottom_y
        for clip in recent:
            y = self.draw_card(clip, y)
        self.bottom_y = y
        self.canvas.configure(scrollregion=(0, 0, self.list_width, y))
        self.paint()

    def draw_section(self, title, y):
        self.canvas.create_text(self.px(2), y + self.px(4), anchor='nw', text=title, font=self.f_section,
                                fill=self.theme['sub'])
        return y + self.f_section.metrics('linespace') + self.px(10)

    def format_meta(self, clip_type, text, lines, used):
        parts = [TYPE_LABELS[clip_type]]
        if clip_type == 'TABLE':
            cols = (text or '').split('\n', 1)[0].count('\t') + 1
            parts.append(f'{lines} row{"s" * (lines > 1)} × {cols} col{"s" * (cols > 1)}')
        elif clip_type == 'TEXT' and lines > 3:
            parts.append(f'{lines} lines')
        elif clip_type == 'FILE':
            parts[0] = f'{lines} file{"s" * (lines > 1)}'
        parts.append(hist.format_when(used))
        return '  ·  '.join(parts)

    def truncate(self, line, width):
        line = line[:400]
        if self.f_text.measure(line) <= width:
            return line
        line = line[:int(width / self.avg_char) + 5]
        while line and self.f_text.measure(line + '…') > width:
            line = line[:-max(1, len(line) // 15)]
        return line + '…'

    def preview(self, clip_type, text, width):
        text = (text or '').replace('\r\n', '\n').replace('\r', '\n')
        if clip_type == 'FILE':
            lines = [os.path.basename(p.rstrip('\\')) or p for p in text.split('\n')]
        else:
            lines = text.strip('\n').split('\n')
        sep = '   │   ' if clip_type == 'TABLE' else '    '
        return '\n'.join(self.truncate(line.replace('\t', sep).rstrip(), width) for line in lines[:3]) or ' '

    def draw_card(self, clip, y):
        clip_id, clip_type, text, thumb, pinned, used, lines = clip
        c, t, px = self.canvas, self.theme, self.px
        tag, x2, pad = f'c{clip_id}', self.list_width - 1, px(12)
        c.create_text(pad, y + px(10), anchor='nw', text=self.format_meta(clip_type, text, lines or 1, used),
                      font=self.f_meta, fill=t['sub'], tags=(tag,))
        cy = y + px(10) + self.f_meta.metrics('linespace') + px(4)
        content_h = 0
        if clip_type == 'IMAGE' and thumb:
            img = tk.PhotoImage(data=base64.b64encode(thumb))
            self.images.append(img)
            c.create_image(pad, cy, anchor='nw', image=img, tags=(tag,))
            content_h = img.height()
        if not content_h:
            item = c.create_text(pad, cy, anchor='nw', font=self.f_text, fill=t['text'], tags=(tag,),
                                 text=self.preview(clip_type, text, x2 - 2 * pad) if text else '(image without preview)')
            bbox = c.bbox(item)
            content_h = bbox[3] - bbox[1]
        y2 = cy + content_h + px(12)
        bg_item = rounded_rect(c, 0, y, x2, y2, px(10), fill=t['card'], outline=t['border'], tags=(tag, 'bg'))
        c.tag_lower(bg_item)
        c.create_text(x2 - px(34), y + px(8), anchor='ne', text=GLYPHS['pinned' if pinned else 'pin'],
                      font=self.f_icon, fill=t['accent'] if pinned else t['sub'], tags=(tag,))
        c.create_text(x2 - px(10), y + px(8), anchor='ne', text=GLYPHS['delete'], font=self.f_icon,
                      fill=t['sub'], tags=(tag,))
        if clip_type in EDITABLE_TYPES:
            c.create_text(x2 - px(58), y + px(8), anchor='ne', text=GLYPHS['edit'], font=self.f_icon,
                          fill=t['sub'], tags=(tag,))
        self.cards.append({'id': clip_id, 'y1': y, 'y2': y2, 'pinned': pinned, 'tag': tag, 'bg': bg_item,
                           'editable': clip_type in EDITABLE_TYPES})
        return y2 + px(8)

    def paint(self, hover=...):
        if hover is not ...:
            self.hover = hover
        for i, cd in enumerate(self.cards):
            self.canvas.itemconfigure(cd['bg'], fill=self.theme['hover'] if i == self.hover else self.theme['card'],
                                      outline=self.theme['accent'] if i == self.sel else self.theme['border'],
                                      width=2 if i == self.sel else 1)

    # ---------- mouse ----------
    def card_at(self, y):
        for i, cd in enumerate(self.cards):
            if cd['y1'] <= y <= cd['y2']:
                return i
        return None

    def hit_zone(self, cd, x, y):
        if y - cd['y1'] > self.px(34):
            return 'body'
        right = self.list_width - 1
        if x >= right - self.px(30):
            return 'delete'
        if x >= right - self.px(56):
            return 'pin'
        if x >= right - self.px(80) and cd['editable']:
            return 'edit'
        return 'body'

    def on_mouse_move(self, e):
        if self.drag:
            return
        i = self.card_at(self.canvas.canvasy(e.y))
        if i != self.hover:
            self.paint(hover=i)

    def on_press(self, e):
        y = self.canvas.canvasy(e.y)
        i = self.card_at(y)
        self.press = (i, e.x, y) if i is not None else None

    def on_drag(self, e):
        if not self.press:
            return
        c = self.canvas
        i, _, y0 = self.press
        cd = self.cards[i]
        y = c.canvasy(e.y)
        if not self.drag:
            if not cd['pinned'] or self.search_var.get() or abs(y - y0) < self.px(6):
                return
            self.drag = {'i': i, 'last': y0, 'pos': None}
            c.tag_raise(cd['tag'])
            c.configure(cursor='fleur')
        if e.y < self.px(24):
            c.yview_scroll(-1, 'units')
        elif e.y > c.winfo_height() - self.px(24):
            c.yview_scroll(1, 'units')
        y = c.canvasy(e.y)
        c.move(cd['tag'], 0, y - self.drag['last'])
        self.drag['last'] = y
        others = [k for k, cc in enumerate(self.cards) if cc['pinned'] and k != i]
        pos = next((n for n, k in enumerate(others) if y < (self.cards[k]['y1'] + self.cards[k]['y2']) / 2),
                   len(others))
        self.drag['pos'] = pos
        if pos < len(others):
            line_y = self.cards[others[pos]]['y1'] - self.px(4)
        else:
            line_y = (self.cards[others[-1]]['y2'] if others else cd['y2']) + self.px(4)
        c.delete('drop_indicator')
        c.create_line(self.px(6), line_y, self.list_width - self.px(6), line_y, fill=self.theme['accent'],
                      width=self.px(3), capstyle='round', tags='drop_indicator')

    def on_release(self, e):
        if self.drag:
            i, pos = self.drag['i'], self.drag['pos']
            self.drag = self.press = None
            self.canvas.configure(cursor='')
            ids = [cd['id'] for k, cd in enumerate(self.cards) if cd['pinned'] and k != i]
            if pos is not None:
                ids.insert(pos, self.cards[i]['id'])
                hist.reorder(self.conn, ids)
            self.render(keep_scroll=True)
            return
        if not self.press:
            return
        i, x0, y0 = self.press
        self.press = None
        if self.card_at(self.canvas.canvasy(e.y)) != i:
            return
        cd = self.cards[i]
        zone = self.hit_zone(cd, x0, y0)
        if zone == 'pin':
            hist.set_pinned(self.conn, cd['id'], not cd['pinned'])
            self.render(keep_scroll=True)
        elif zone == 'delete':
            hist.delete(self.conn, cd['id'])
            self.render(keep_scroll=True)
        elif zone == 'edit':
            self.edit_item(cd['id'])
        else:
            self.paste(cd['id'], False)

    def on_context_menu(self, e):
        i = self.card_at(self.canvas.canvasy(e.y))
        if i is None:
            return
        cd = self.cards[i]
        self.sel = i
        self.paint()
        t = self.theme
        menu = tk.Menu(self.root, tearoff=0, bg=t['card'], fg=t['text'], activebackground=t['hover'],
                       activeforeground=t['text'], font=self.f_text, bd=0)
        menu.add_command(label='Paste', command=lambda: self.paste(cd['id'], False))
        menu.add_command(label='Paste plain text only', command=lambda: self.paste(cd['id'], True))
        menu.add_separator()
        if cd['editable']:
            menu.add_command(label='Edit text', command=lambda: self.edit_item(cd['id']))
        menu.add_command(label='Unpin' if cd['pinned'] else 'Pin',
                         command=lambda: (hist.set_pinned(self.conn, cd['id'], not cd['pinned']), self.render(True)))
        menu.add_command(label='Delete', command=lambda: (hist.delete(self.conn, cd['id']), self.render(True)))
        self.menu_open = True
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()
            self.root.after(300, self._close_menu)

    def _close_menu(self):
        self.menu_open = False
        self.shown_at = time.time()
        if self.visible and self.hwnd:
            wc.SetForegroundWindow(self.hwnd)
            self.entry.focus_force()

    def on_scroll(self, e):
        self.canvas.yview_scroll(int(-e.delta / 120 * 3), 'units')
        if self.has_more and self.canvas.yview()[1] > 0.9:
            self.load_more()

    # ---------- keyboard ----------
    def move_sel(self, step):
        if not self.cards:
            return
        self.sel = 0 if self.sel is None else max(0, min(len(self.cards) - 1, self.sel + step))
        if self.sel >= len(self.cards) - 3 and self.has_more:
            self.load_more()
        self.paint()
        cd, c = self.cards[self.sel], self.canvas
        top, view_h = c.canvasy(0), c.winfo_height()
        if cd['y1'] < top:
            c.yview_moveto(max(0, cd['y1'] - self.px(30)) / self.bottom_y)
        elif cd['y2'] > top + view_h:
            c.yview_moveto((cd['y2'] - view_h + self.px(8)) / self.bottom_y)

    def paste_sel(self, plain_only):
        if self.cards:
            self.paste(self.cards[self.sel or 0]['id'], plain_only)

    def toggle_pin_sel(self):
        if self.cards and self.sel is not None:
            cd = self.cards[self.sel]
            hist.set_pinned(self.conn, cd['id'], not cd['pinned'])
            self.render(keep_scroll=True)

    def delete_sel(self, e):
        if self.search_var.get() or not self.cards or self.sel is None:
            return
        hist.delete(self.conn, self.cards[self.sel]['id'])
        self.render(keep_scroll=True)

    def schedule_search(self):
        if self.search_var.get():
            self.placeholder.place_forget()
        else:
            self.placeholder.place(in_=self.entry, x=0, rely=0.5, anchor='w')
        if self._search_job:
            self.root.after_cancel(self._search_job)
        self._search_job = self.root.after(150, self._run_search)

    def _run_search(self):
        self._search_job = None
        self.sel = 0
        self.render()

    # ---------- show, hide, paste ----------
    def show(self, target_hwnd, reset=True, focus_id=None):
        self.target_hwnd = target_hwnd if target_hwnd and target_hwnd != self.hwnd else None
        if reset:
            self.search_var.set('')
            self.tab = 'recent'
            self.sel = 0
            w, h = self.window_size()
            if self.cfg['WINDOW_POS']:
                x, y = map(int, self.cfg['WINDOW_POS'].split(','))
                _, _, left, top, right, bottom = wc.work_area(x, y)
            else:
                x, y, left, top, right, bottom = wc.work_area()
                x, y = x - w // 2, y + 16
            w, h = min(w, right - left), min(h, bottom - top)
            x = max(left, min(x, right - w))
            y = max(top, min(y, bottom - h))
            self.root.geometry(f'{w}x{h}+{x}+{y}')
        self.root.deiconify()
        self.root.lift()
        self.root.update_idletasks()
        self.render(keep_scroll=not reset)
        if focus_id is not None:
            self.sel = next((i for i, cd in enumerate(self.cards) if cd['id'] == focus_id), self.sel)
            self.move_sel(0)
        if not self.hwnd:
            self.hwnd = wc.root_window(int(self.root.wm_frame(), 16))
            wc.rounded_corners(self.hwnd)
        wc.SetForegroundWindow(self.hwnd)
        self.entry.focus_force()
        self.visible = True
        self.shown_at = time.time()

    def hide(self):
        if self.visible:
            self.visible = False
            self.root.withdraw()

    def paste(self, clip_id, plain_only):
        formats = hist.get_formats(self.conn, clip_id)
        if plain_only:
            formats = [f for f in formats if f[0] == 'CF_UNICODETEXT'] or formats
        if not self.listener.write(formats):
            messagebox.showwarning('Clipboard History', 'Another application is holding the clipboard. Please try again.')
            return
        hist.touch(self.conn, clip_id)
        target = self.target_hwnd
        self.hide()
        if target and wc.IsWindow(target):
            wc.SetForegroundWindow(target)
            self.root.after(60, wc.send_ctrl_v)

    # ---------- events from listener thread ----------
    def poll_events(self):
        try:
            while True:
                event, payload = self.queue.get_nowait()
                if event == 'copy':
                    self.record_copy(payload)
                elif event == 'hotkey':
                    self.hide() if self.visible else self.show(payload)
                elif event == 'open':
                    self.show(None)
                elif event == 'settings':
                    self.open_settings()
                elif event == 'exit':
                    self.exit_app()
                    return
        except queue.Empty:
            pass
        if (self.visible and not self.menu_open and time.time() - self.shown_at > 0.4
                and wc.root_window(wc.GetForegroundWindow()) != self.hwnd):
            self.hide()
        self.root.after(40, self.poll_events)

    def record_copy(self, formats):
        clip_type, text = hist.classify(formats)
        if not clip_type:
            return
        thumb = hist.make_thumbnail(dict(formats).get('CF_DIB')) if clip_type == 'IMAGE' else None
        hist.save(self.conn, formats, clip_type, text, thumb)
        if self.visible:
            self.render(keep_scroll=True)

    def run_expiry(self):
        hist.expire(self.conn, self.cfg['RETENTION_DAYS'])
        self.root.after(3600 * 1000, self.run_expiry)

    def warn_hotkey(self):
        messagebox.showwarning(
            'Clipboard History',
            f'Could not register hotkey "{self.cfg["HOTKEY"]}": another application is already using it.\n\n'
            'Close the conflicting app and open Settings from the tray icon to retry, or choose a different hotkey.'
        )

    def exit_app(self):
        self.listener.stop()
        self.root.destroy()

    # ---------- editor ----------
    def edit_item(self, clip_id):
        self.hide()
        text = hist.text_from_formats(hist.get_formats(self.conn, clip_id))
        win = tk.Toplevel(self.root)
        win.title('Edit text · Clipboard History')
        win.attributes('-topmost', True)
        body = ttk.Frame(win, padding=self.px(12))
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='Saving converts this item to plain text (bold, colors, and spreadsheet formulas are removed).',
                  foreground='#6E6E6E').pack(anchor='w', pady=(0, self.px(6)))
        frame = ttk.Frame(body)
        frame.pack(fill='both', expand=True)
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side='right', fill='y')
        editor = tk.Text(frame, wrap='none', undo=True, font=('Consolas', 10), width=80, height=18,
                         yscrollcommand=scroll.set, relief='solid', bd=1, padx=self.px(6), pady=self.px(6))
        editor.pack(side='left', fill='both', expand=True)
        scroll.configure(command=editor.yview)
        editor.insert('1.0', text.replace('\r\n', '\n'))
        editor.edit_reset()

        def close(e=None):
            win.destroy()
            self.show(self.target_hwnd, reset=False, focus_id=clip_id)
            return 'break'

        def save(e=None):
            updated = editor.get('1.0', 'end-1c').replace('\n', '\r\n')
            if not updated.strip():
                messagebox.showerror('Edit text', 'Text cannot be empty.', parent=win)
                return 'break'
            if updated != text:
                hist.edit(self.conn, clip_id, updated)
            return close()

        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=(self.px(10), 0))
        ttk.Label(buttons, text='Ctrl+S to save  ·  Esc to cancel', foreground='#6E6E6E').pack(side='left')
        ttk.Button(buttons, text='Cancel', command=close).pack(side='right')
        ttk.Button(buttons, text='Save', command=save).pack(side='right', padx=(0, self.px(6)))
        win.bind('<Control-s>', save)
        win.bind('<Escape>', close)
        win.protocol('WM_DELETE_WINDOW', close)
        win.update_idletasks()
        x, y, *_ = wc.work_area()
        win.geometry(f'+{max(0, x - win.winfo_width() // 2)}+{max(0, y - win.winfo_height() // 2)}')
        win.focus_force()
        editor.focus_set()

    # ---------- settings ----------
    def open_settings(self):
        self.hide()
        if self.settings_win and self.settings_win.winfo_exists():
            self.settings_win.deiconify()
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        win = self.settings_win = tk.Toplevel(self.root)
        win.title('Settings · Clipboard History')
        win.resizable(False, False)
        win.attributes('-topmost', True)
        body = ttk.Frame(win, padding=self.px(16))
        body.pack(fill='both', expand=True)
        days = tk.IntVar(value=self.cfg['RETENTION_DAYS'])
        hotkey = tk.StringVar(value=self.cfg['HOTKEY'])
        max_mb = tk.IntVar(value=self.cfg['MAX_ITEM_MB'])
        autostart = tk.BooleanVar(value=bool(self.cfg['START_WITH_WINDOWS']))
        rows = [
            ('Keep unpinned items for (days)', ttk.Spinbox(body, from_=1, to=3650, textvariable=days, width=8)),
            ('Open hotkey', ttk.Entry(body, textvariable=hotkey, width=16)),
            ('Max item size (MB)', ttk.Spinbox(body, from_=1, to=1024, textvariable=max_mb, width=8)),
        ]
        for idx, (label, field) in enumerate(rows):
            ttk.Label(body, text=label).grid(row=idx, column=0, sticky='w', pady=self.px(4), padx=(0, self.px(12)))
            field.grid(row=idx, column=1, sticky='w')
        ttk.Label(body, text='Examples: win+v, ctrl+shift+v, ctrl+alt+space, ctrl+f12',
                  foreground='#6E6E6E').grid(row=3, column=0, columnspan=2, sticky='w')
        checks = ttk.Frame(body)
        checks.grid(row=4, column=0, columnspan=2, sticky='w', pady=(self.px(10), 0))
        ttk.Checkbutton(checks, text='Start with Windows', variable=autostart).pack(anchor='w')
        fixed_pos = tk.BooleanVar(value=bool(self.cfg['WINDOW_POS']))
        ttk.Checkbutton(checks, text='Remember window position (unchecked: open near cursor)',
                        variable=fixed_pos, state='normal' if self.cfg['WINDOW_POS'] else 'disabled'
                        ).pack(anchor='w', pady=(self.px(4), 0))
        total, pinned_count, mb = hist.stats(self.conn)
        ttk.Label(body, text=f'{total:,} items stored, {pinned_count:,} pinned · {mb:,.1f} MB on disk',
                  foreground='#6E6E6E').grid(row=5, column=0, columnspan=2, sticky='w', pady=(self.px(10), 0))
        if not self.listener.hotkey_ok:
            ttk.Label(body, text='Current hotkey is unavailable: another application is using it.',
                      foreground='#C42B1C').grid(row=6, column=0, columnspan=2, sticky='w', pady=(self.px(6), 0))

        def clear():
            if messagebox.askyesno('Clear history', 'Delete all UNPINNED items? Pinned items will be kept.',
                                   parent=win):
                count = hist.clear_unpinned(self.conn)
                messagebox.showinfo('Clear history', f'{count} items deleted.', parent=win)

        def save():
            try:
                updated = {
                    **self.cfg,
                    'RETENTION_DAYS': int(days.get()),
                    'HOTKEY': hotkey.get().strip().lower(),
                    'MAX_ITEM_MB': int(max_mb.get()),
                    'START_WITH_WINDOWS': int(autostart.get()),
                }
                if not fixed_pos.get():
                    updated['WINDOW_POS'] = ''
                wc.parse_hotkey(updated['HOTKEY'])
                if updated['RETENTION_DAYS'] < 1 or updated['MAX_ITEM_MB'] < 1:
                    raise ValueError('Days and max item size must be at least 1.')
            except (ValueError, tk.TclError) as err:
                messagebox.showerror('Settings', str(err) or 'Invalid value.', parent=win)
                return
            self.cfg = updated
            save_config(updated)
            self.listener.limit = updated['MAX_ITEM_MB'] * 2**20
            set_autostart(updated['START_WITH_WINDOWS'])
            removed = hist.expire(self.conn, updated['RETENTION_DAYS'])
            if not self.listener.set_hotkey(updated['HOTKEY']):
                messagebox.showwarning(
                    'Settings',
                    f'Saved, but hotkey "{updated["HOTKEY"]}" is already in use by another application.',
                    parent=win
                )
                return
            if removed:
                messagebox.showinfo('Settings', f'{removed} expired items removed.', parent=win)
            win.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=7, column=0, columnspan=2, sticky='ew', pady=(self.px(14), 0))
        ttk.Button(buttons, text='Clear unpinned history', command=clear).pack(side='left')
        ttk.Button(buttons, text='Cancel', command=win.destroy).pack(side='right')
        ttk.Button(buttons, text='Save', command=save).pack(side='right', padx=(0, self.px(6)))
        win.bind('<Escape>', lambda e: win.destroy())
        win.update_idletasks()
        x, y, *_ = wc.work_area()
        win.geometry(f'+{max(0, x - win.winfo_width() // 2)}+{max(0, y - win.winfo_height() // 2)}')
        win.focus_force()


def main():
    os.makedirs(hist.DATA_DIR, exist_ok=True)
    logging.basicConfig(filename=os.path.join(hist.DATA_DIR, 'errors.log'), level=logging.WARNING,
                        format='%(asctime)s %(levelname)s %(message)s')
    sys.excepthook = lambda *a: logging.error('Unhandled error', exc_info=a)
    _mutex = wc.CreateMutexW(None, False, 'Local\\ClipboardHistoryApp')
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        other = wc.FindWindowW(wc.WINDOW_CLASS, None)
        if other:
            wc.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY: let existing instance take focus
            wc.PostMessageW(other, wc.WM_OPEN, 0, 0)
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except OSError:
        pass
    App().root.mainloop()


if __name__ == '__main__':
    main()
