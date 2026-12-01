"""Timed 4×4 chart preview, with optional local audio on Windows."""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from time import monotonic
import tkinter as tk
from tkinter import filedialog, ttk

import ub_chart as charts
import ub_mobile as mobile


@dataclass(frozen=True)
class Note:
    start: float
    panel: int
    end: float
    tail: int


@dataclass(frozen=True)
class Timeline:
    difficulty: str
    notes: tuple
    duration: float


def from_eve(events, difficulty):
    notes = tuple(Note(start / 300, panel, end / 300, tail)
                  for start, panel, end, tail in (mobile.eve_note(t, cmd, v)
                      for t, cmd, v in events if cmd in (charts.CMD_PLAY, charts.CMD_LONG)))
    end = max((t / 300 for t, cmd, _ in events if cmd == charts.CMD_END), default=0)
    return Timeline(difficulty, notes, max([1, end] + [n.end + .35 for n in notes]))


def from_malody(chart):
    timing = charts.TimeMap(chart.bpm_at_beat, Fraction(-chart.bgm_offset_ms, 1000), chart.bgm_beat)
    notes = []
    for n in chart.notes:
        start = float(timing.seconds_at(n.time))
        end = float(timing.seconds_at(n.end_time)) if n.is_long else start
        tail = n.end_index if n.end_index is not None else n.index
        notes.append(Note(start, n.index, max(start, end), tail))
    notes.sort(key=lambda n: n.start)
    return Timeline(chart.version or '谱面', tuple(notes), max([1] + [n.end + .35 for n in notes]))


def load_file(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == '.ifs':
        versions = {'bsc': 'BASIC', 'adv': 'ADVANCED', 'ext': 'EXTREME'}
        files = charts.MiscIfs(path=str(path)).chart_members()
        result = [from_eve(mobile.eve_events(m.data), versions.get(Path(m.name).stem, m.name))
                  for m in files]
    elif suffix in ('.eve', '.txt'):
        entry = mobile.Entry(str(path), path.stem)
        result = [from_eve(mobile.fetch_chart(entry)[0], 'EVE')]
    else:
        result = [from_malody(c) for c in charts.parse_malody(str(path))]
    if not result:
        raise ValueError('文件中没有可预览的谱面。')
    return result


class _Audio:
    def __init__(self):
        self.alias = 'ub_preview_' + str(id(self))
        self._mci = None

    def _send(self, command):
        if self._mci is not None:
            return self._mci(command, None, 0, None)
        return 1

    def open(self, path):
        self.close()
        import ctypes
        self._mci = ctypes.windll.winmm.mciSendStringW
        self._mci.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        if (self._send('open "%s" alias %s' % (path, self.alias)) or
                self._send('set %s time format milliseconds' % self.alias)):
            self.close()
            raise ValueError('音频无法打开。请选择本地 WAV 或 MP3 文件。')

    def play(self, seconds):
        self._send('play %s from %d' % (self.alias, max(0, int(seconds * 1000))))

    def stop(self):
        self._send('stop ' + self.alias)

    def close(self):
        self._send('close ' + self.alias)
        self._mci = None


class Player:
    LEAD = .65

    def __init__(self, root, title, timelines, colors, audio_path=None):
        self.window = tk.Toplevel(root)
        self.window.title('谱面预览 · ' + title)
        self.window.geometry('578x650')
        self.window.minsize(430, 500)
        self.window.transient(root)
        self.c = colors
        self.timelines = timelines
        self.timeline = timelines[0]
        self.audio = _Audio()
        self.position = 0.
        self.started = None
        self.rate = 1.
        self._timer = None
        self._seeking = False

        page = ttk.Frame(self.window, padding=16)
        page.pack(fill='both', expand=True)
        head = ttk.Frame(page)
        head.pack(fill='x', pady=(0, 12))
        ttk.Label(head, text=title, style='Head.TLabel').pack(side='left')
        difficulty = ttk.Combobox(head, state='readonly', width=14,
                                   values=[t.difficulty for t in timelines])
        difficulty.current(0)
        difficulty.pack(side='right')
        difficulty.bind('<<ComboboxSelected>>', lambda _: self._change_chart(difficulty.current()))
        self.canvas = tk.Canvas(page, bg=colors['bg'], highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda _: self._draw())
        self.density = tk.Canvas(page, height=26, bg=colors['bg2'], highlightthickness=0)
        self.density.pack(fill='x', pady=(10, 0))
        self.density.bind('<Configure>', lambda _: self._draw_density())
        self.density.bind('<Button-1>', self._density_seek)
        self.slider = ttk.Scale(page, from_=0, to=self.timeline.duration, command=self._seek)
        self.slider.pack(fill='x', pady=(1, 6))

        actions = ttk.Frame(page)
        actions.pack(fill='x')
        self.play = ttk.Button(actions, text='播放', style='Accent.TButton', command=self._toggle)
        self.play.pack(side='left')
        ttk.Button(actions, text='回到开头', command=lambda: self._jump(0.)).pack(side='left', padx=6)
        speed = ttk.Combobox(actions, width=5, state='readonly', values=('0.5×', '0.75×', '1×', '1.25×', '1.5×', '2×'))
        speed.current(2)
        speed.pack(side='left')
        speed.bind('<<ComboboxSelected>>', lambda _: self._change_speed(float(speed.get()[:-1])))
        self.counter = ttk.Label(actions)
        self.counter.pack(side='right')
        sound = ttk.Frame(page)
        sound.pack(fill='x', pady=(10, 0))
        ttk.Button(sound, text='选择音频', command=self._select_audio).pack(side='left')
        self.audio_state = ttk.Label(sound, text='静音预览', style='Dim.TLabel')
        self.audio_state.pack(side='left', padx=8)
        if audio_path and Path(audio_path).suffix.lower() in ('.wav', '.mp3'):
            self._open_audio(audio_path)
        self.window.bind('<space>', self._keyboard_play)
        self.window.bind('<Left>', lambda _: self._jump(self.position - 5))
        self.window.bind('<Right>', lambda _: self._jump(self.position + 5))
        self.window.protocol('WM_DELETE_WINDOW', self._close)
        self.window.bind('<Destroy>', self._destroyed, add=True)
        self._draw()

    def _keyboard_play(self, event):
        if isinstance(event.widget, (ttk.Button, ttk.Combobox)):
            return
        self._toggle()
        return 'break'

    def _change_chart(self, index):
        self._pause()
        self.timeline = self.timelines[index]
        self.slider.configure(to=self.timeline.duration)
        self._jump(0.)

    def _change_speed(self, rate):
        playing = self.started is not None
        self._pause()
        self.rate = rate
        if playing:
            self._toggle()

    def _select_audio(self):
        path = filedialog.askopenfilename(parent=self.window, title='选择预览音频',
                                         filetypes=[('WAV / MP3', '*.wav *.mp3')])
        if path:
            self._open_audio(path)

    def _open_audio(self, path):
        self._pause()
        try:
            self.audio.open(path)
            self.audio_state.configure(text=Path(path).name + ' · 1× 可听')
        except (AttributeError, OSError, ValueError) as exc:
            self.audio_state.configure(text=str(exc))

    def _jump(self, value):
        self.position = min(self.timeline.duration, max(0., value))
        self._seeking = True
        self.slider.set(self.position)
        self._seeking = False
        if self.started is not None:
            self._start_clock()
        self._draw()

    def _seek(self, value):
        if not self._seeking:
            self.position = float(value)
            if self.started is not None:
                self._start_clock()
            self._draw()

    def _density_seek(self, event):
        self._jump(self.timeline.duration * event.x / max(1, self.density.winfo_width()))

    def _start_clock(self):
        self.started = monotonic() - self.position / self.rate
        if self.rate == 1.:
            self.audio.stop()
            self.audio.play(self.position)

    def _toggle(self):
        if self.started is not None:
            self._pause()
            return
        if self.position >= self.timeline.duration:
            self._jump(0.)
        self._start_clock()
        self.play.configure(text='暂停')
        self._update()

    def _pause(self):
        self.started = None
        self.audio.stop()
        if self._timer is not None:
            self.window.after_cancel(self._timer)
            self._timer = None
        self.play.configure(text='播放')

    def _update(self):
        self._timer = None
        self.position = min(self.timeline.duration, (monotonic() - self.started) * self.rate)
        self._seeking = True
        self.slider.set(self.position)
        self._seeking = False
        self._draw()
        if self.position < self.timeline.duration:
            self._timer = self.window.after(24, self._update)
        else:
            self._pause()

    def _draw_density(self):
        c = self.density
        c.delete('all')
        width, height = c.winfo_width(), c.winfo_height()
        bins = [0] * 60
        for note in self.timeline.notes:
            i = max(0, min(len(bins) - 1, int(note.start / self.timeline.duration * len(bins))))
            bins[i] += 1
        top = max(1, max(bins))
        for i, n in enumerate(bins):
            x = i * width / len(bins)
            c.create_rectangle(x, height - n * height / top, x + width / len(bins) - 1,
                               height, fill=self.c['accent'], width=0)
        pos = width * self.position / self.timeline.duration
        c.create_line(pos, 0, pos, height, fill=self.c['fg'], width=2)

    def _draw(self):
        c = self.canvas
        c.delete('all')
        width, height = c.winfo_width(), c.winfo_height()
        size = max(4, min(width, height) - 12)
        unit = size / 4
        left, top = (width - size) / 2, (height - size) / 2

        def center(panel):
            return left + (panel % 4 + .5) * unit, top + (panel // 4 + .5) * unit

        for panel in range(16):
            x, y = center(panel)
            r = unit / 2 - 4
            c.create_rectangle(x - r, y - r, x + r, y + r, fill=self.c['bg2'],
                               outline=self.c['border'])
            c.create_text(x, y, text=str(panel + 1), fill=self.c['fg_dim'])
        for note in self.timeline.notes:
            if note.start > self.position + self.LEAD:
                break
            if note.end < self.position - .075:
                continue
            x, y = center(note.panel)
            passed = self.position >= note.start
            fill = self.c['accent2'] if passed else self.c['accent']
            if note.end > note.start:
                tx, ty = center(note.tail)
                if note.tail != note.panel:
                    c.create_line(tx, ty, x, y, arrow='last', fill=fill, width=5)
            ratio = 1 - max(0., note.start - self.position) / self.LEAD
            r = unit * (.18 + .23 * ratio)
            c.create_oval(x - r, y - r, x + r, y + r, outline=fill, width=3,
                          fill=fill if passed else '')
        self._draw_density()
        self.counter.configure(text='%d 键 · %.1f / %.1f 秒' % (
            len(self.timeline.notes), self.position, self.timeline.duration))

    def _close(self):
        self._pause()
        self.window.destroy()

    def _destroyed(self, event):
        if event.widget is self.window:
            if self._timer is not None:
                self.window.after_cancel(self._timer)
                self._timer = None
            self.audio.close()
