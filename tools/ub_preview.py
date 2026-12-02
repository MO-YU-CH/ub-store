"""Timed 4×4 chart preview with bundled audio and local game Markers."""

from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
from math import hypot
from pathlib import Path
from struct import error as StructError
import tempfile
from time import monotonic
import tkinter as tk
from tkinter import filedialog, ttk

import ub_audio as audio_tools
import ub_chart as charts
import ub_game_music as game_music
import ub_markers as markers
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
    return Timeline(difficulty, notes, max([1, end] + [n.end + markers.PERFECT_SECONDS for n in notes]))


def from_malody(chart):
    timing = charts.TimeMap(chart.bpm_at_beat, Fraction(-chart.bgm_offset_ms, 1000), chart.bgm_beat)
    notes = []
    for n in chart.notes:
        start = float(timing.seconds_at(n.time))
        end = float(timing.seconds_at(n.end_time)) if n.is_long else start
        tail = n.end_index if n.end_index is not None else n.index
        notes.append(Note(start, n.index, max(start, end), tail))
    notes.sort(key=lambda n: n.start)
    return Timeline(chart.version or '谱面', tuple(notes),
                    max([1] + [n.end + markers.PERFECT_SECONDS for n in notes]))


def load_file(path):
    timelines, _, _ = _read_file(path)
    return timelines


def _read_file(path):
    path = Path(path)
    suffix = path.suffix.lower()
    bundle = None
    malody = ()
    if suffix == '.ifs':
        versions = {'bsc': 'BASIC', 'adv': 'ADVANCED', 'ext': 'EXTREME'}
        bundle = charts.MiscIfs(path=str(path))
        result = [from_eve(mobile.eve_events(m.data), versions.get(Path(m.name).stem, m.name))
                  for m in bundle.chart_members()]
    elif suffix in ('.eve', '.txt'):
        entry = mobile.Entry(str(path), path.stem)
        result = [from_eve(mobile.fetch_chart(entry)[0], 'EVE')]
    else:
        malody = charts.parse_malody(str(path))
        result = [from_malody(c) for c in malody]
    if not result:
        raise ValueError('文件中没有可预览的谱面。')
    return result, malody, bundle


def _main_sound(bundle):
    candidates = [(m, audio_tools.parse_bmp(m.data)) for m in bundle.audio_members()]
    candidates = [(m, h) for m, h in candidates if h and h['num_samples'] > 0 and h['pad_tail'] >= 0]
    if candidates:
        sound, _ = max(candidates, key=lambda item: item[1]['num_samples'] / item[1]['sample_rate'])
        return sound.name, sound.data
    return None


@dataclass
class Playback:
    timelines: list
    sounds: list
    storage: object

    def close(self):
        self.storage.cleanup()


def _prepare(timelines, sources, workdir, missing_audio='没有随谱音频'):
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.TemporaryDirectory(prefix='audio-', dir=str(workdir))
    sounds = []
    decoded = {}
    try:
        for i, candidate in enumerate(sources):
            if not candidate:
                sounds.append((None, missing_audio))
                continue
            label, data = candidate
            name = Path(label).name
            key = sha256(data).digest()
            if key not in decoded:
                try:
                    bmp = audio_tools.parse_bmp(data)
                    channels, rate = audio_tools.DEFAULT_CHANNELS, audio_tools.DEFAULT_RATE
                    if bmp:
                        channels, rate = bmp['channels'], bmp['sample_rate']
                        pcm = audio_tools.decode_oki4s(bmp['adpcm'], channels, bmp['num_samples'])
                    else:
                        pcm = audio_tools.decode_to_pcm(data, rate, channels)
                    path = Path(scratch.name) / ('%d.wav' % i)
                    audio_tools.write_wav(str(path), pcm, rate, channels)
                    decoded[key] = path, audio_tools.pcm_frames(pcm, channels) / rate
                except (OSError, ValueError, RuntimeError):
                    decoded[key] = None, 0
            path, duration = decoded[key]
            sounds.append((path, name if path else '音频解码失败 · ' + name))
            if duration > timelines[i].duration:
                timelines[i] = replace(timelines[i], duration=duration)
    except Exception:
        scratch.cleanup()
        raise
    return Playback(timelines, sounds, scratch)


def prepare_file(path, workdir, audio=None):
    timelines, malody, bundle = _read_file(path)
    external = Path(audio) if audio else None
    if bundle is not None:
        sources = [_main_sound(bundle)] * len(timelines)
    elif malody:
        # 下载目录的音频提示也可能是压缩包里的成员名，交给现有谱包解析器读取。
        sources = [audio_tools.load_chart_audio(str(path), title=c.title, hint=c.audio_hint)
                   for c in malody]
        if external and external.is_file() and not any(sources):
            sources = [(str(external), external.read_bytes())] * len(timelines)
    else:
        source = mobile.Entry(str(path), Path(path).stem)
        song = external if external and external.is_file() else mobile.local_audio(source)
        sources = [(str(song), song.read_bytes()) if song else None]
    return _prepare(timelines, sources, workdir)


def prepare_mobile(entry, workdir, game=None):
    events, _ = mobile.fetch_chart(entry)
    try:
        song = mobile.read_audio(entry)
    except (OSError, ValueError):
        # An unavailable companion file must not prevent a chart-only preview.
        song = None
    missing_audio = '没有随谱音频'
    if not song and entry.lab_id and game:
        missing_audio = '游戏目录中未匹配到可播放的音源'
        for path in game_music.audio_packages(game, entry.title):
            try:
                game_sound = _main_sound(charts.MiscIfs(path=str(path)))
            except (OSError, ValueError, StructError):
                continue
            if game_sound:
                song = ('游戏音源 · ' + path.name, game_sound[1])
                break
    return _prepare([from_eve(events, entry.difficulty or 'EVE')], [song], workdir, missing_audio)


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

    def __init__(self, root, title, playback, colors, game=None, runner=None):
        self.window = tk.Toplevel(root)
        self.window.title('谱面预览 · ' + title)
        self.window.geometry('578x650')
        self.window.minsize(430, 500)
        self.window.transient(root)
        self.c = colors
        self.playback = playback
        self.timelines = playback.timelines
        self.timeline = self.timelines[0]
        self.chart_index = 0
        self.runner = runner
        self.marker_options = markers.discover(game)
        self.marker_frames = None
        self.marker_photos = None
        self.marker_size = 0
        self.marker_request = 0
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
                                   values=[t.difficulty for t in self.timelines])
        difficulty.current(0)
        difficulty.pack(side='right')
        difficulty.bind('<<ComboboxSelected>>', lambda _: self._change_chart(difficulty.current()))
        marker_bar = ttk.Frame(page)
        marker_bar.pack(fill='x', pady=(0, 8))
        ttk.Label(marker_bar, text='Marker').pack(side='left')
        marker = ttk.Combobox(marker_bar, state='readonly', width=26,
                              values=['默认圆形'] + [m.label for m in self.marker_options])
        marker.current(1 if self.marker_options else 0)
        marker.pack(side='left', padx=8)
        marker.bind('<<ComboboxSelected>>', lambda _: self._change_marker(marker.current(), marker))
        self.marker_status = ttk.Label(marker_bar, style='Dim.TLabel')
        self.marker_status.pack(side='right')
        if not self.marker_options:
            self.marker_status.configure(text='可在【高级】菜单指定游戏目录')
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
        ttk.Button(sound, text='更换音频…', command=self._select_audio).pack(side='left')
        self.audio_state = ttk.Label(sound, text='静音预览', style='Dim.TLabel')
        self.audio_state.pack(side='left', padx=8)
        self._load_audio()
        self.window.bind('<space>', self._keyboard_play)
        self.window.bind('<Left>', lambda _: self._jump(self.position - 5))
        self.window.bind('<Right>', lambda _: self._jump(self.position + 5))
        self.window.protocol('WM_DELETE_WINDOW', self._close)
        self.window.bind('<Destroy>', self._destroyed, add=True)
        self._draw()
        if self.marker_options:
            self._change_marker(marker.current(), marker)

    def _keyboard_play(self, event):
        if isinstance(event.widget, (ttk.Button, ttk.Combobox)):
            return
        self._toggle()
        return 'break'

    def _change_chart(self, index):
        self._pause()
        self.chart_index = index
        self.timeline = self.timelines[index]
        self.slider.configure(to=self.timeline.duration)
        self._load_audio()
        self._jump(0.)

    def _change_marker(self, index, control):
        self.marker_request += 1
        request = self.marker_request

        def done(frames):
            if request == self.marker_request and self.window.winfo_exists():
                self.marker_frames = frames
                self.marker_photos = None
                self.marker_status.configure(text='')
                self._draw()

        def fail(_):
            if request == self.marker_request and self.window.winfo_exists():
                control.current(0)
                done(None)
                self.marker_status.configure(text='无法读取游戏 Marker')

        if index == 0:
            done(None)
        elif self.runner:
            self.marker_status.configure(text='正在读取…')
            self.runner.run(lambda: markers.frames(self.marker_options[index - 1]), done, fail)
        else:
            try:
                done(markers.frames(self.marker_options[index - 1]))
            except (OSError, ValueError):
                fail(None)

    def _load_audio(self):
        path, name = self.playback.sounds[self.chart_index]
        self.audio.close()
        if path:
            self._open_audio(path, name)
        else:
            self.audio_state.configure(text=name + ' · 静音预览')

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

    def _open_audio(self, path, name=None):
        self._pause()
        try:
            self.audio.open(path)
            self.audio_state.configure(text=(name or Path(path).name) + ' · 1× 可听')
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
            interval = 16 if self.marker_photos else 24
            self._timer = self.window.after(interval, self._update)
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

    def _draw_hold(self, x, y, tx, ty, unit, color):
        distance = hypot(x - tx, y - ty)
        dx, dy = (x - tx) / distance, (y - ty) / distance
        tip_x, tip_y = tx + dx * unit * .20, ty + dy * unit * .20
        base_x, base_y = tx - dx * unit * .13, ty - dy * unit * .13
        half_width = unit * .15
        self.canvas.create_line(tip_x, tip_y, x, y, fill=color, width=max(2, unit * .055))
        self.canvas.create_polygon(tip_x, tip_y,
                                   base_x - dy * half_width, base_y + dx * half_width,
                                   base_x + dy * half_width, base_y - dx * half_width,
                                   fill=color, outline=self.c['bg'], width=2)

    def _draw(self):
        c = self.canvas
        c.delete('all')
        width, height = c.winfo_width(), c.winfo_height()
        size = max(4, min(width, height) - 12)
        unit = size / 4
        left, top = (width - size) / 2, (height - size) / 2
        marker_size = max(1, int(unit) - 8)
        if self.marker_frames and (marker_size != self.marker_size or not self.marker_photos):
            from PIL import ImageTk

            def photos(frames):
                return tuple(ImageTk.PhotoImage(frame.resize((marker_size, marker_size)), master=c)
                             for frame in frames)

            self.marker_photos = markers.Animation(photos(self.marker_frames.approach),
                                                  photos(self.marker_frames.perfect))
            self.marker_size = marker_size
        animation = self.marker_photos
        approach_time = markers.APPROACH_SECONDS if animation else self.LEAD
        hit_duration = markers.PERFECT_SECONDS if animation else 0.

        def center(panel):
            return left + (panel % 4 + .5) * unit, top + (panel // 4 + .5) * unit

        for panel in range(16):
            x, y = center(panel)
            r = unit / 2 - 4
            c.create_rectangle(x - r, y - r, x + r, y + r, fill=self.c['bg2'],
                               outline=self.c['border'])
            c.create_text(x, y, text=str(panel + 1), fill=self.c['fg_dim'])

        approaching = {}
        holding = set()
        hits = {}
        for note in self.timeline.notes:
            if note.start > self.position + self.LEAD:
                break
            if self.position >= note.end + hit_duration:
                continue
            elapsed = self.position - note.start
            remaining = note.end - self.position
            approach_start = note.start - approach_time
            if approach_start <= self.position < note.start:
                approaching.setdefault(note.panel, self.position - approach_start)
            if elapsed >= 0 and remaining > 0:
                holding.add(note.panel)
            hit_time = note.start if remaining > 0 else note.end
            if hit_time <= self.position < hit_time + hit_duration:
                hit_age = self.position - hit_time
                hits[note.panel] = min(hit_age, hits.get(note.panel, hit_age))
            if note.end > note.start and remaining > 0 and note.tail != note.panel:
                x, y = center(note.panel)
                tx, ty = center(note.tail)
                fill = self.c['accent2'] if elapsed >= 0 else self.c['accent']
                self._draw_hold(x, y, tx, ty, unit, fill)

        for panel in holding - approaching.keys() - hits.keys():
            x, y = center(panel)
            r = unit * .40
            c.create_rectangle(x - r, y - r, x + r, y + r, outline=self.c['accent2'], width=2)
        for panel, elapsed in approaching.items():
            x, y = center(panel)
            if animation:
                frame = int(elapsed / markers.FRAME_SECONDS)
                c.create_image(x, y, image=animation.approach[frame])
            else:
                r = unit * (.18 + .23 * elapsed / approach_time)
                c.create_oval(x - r, y - r, x + r, y + r, outline=self.c['accent'], width=3)
        for panel, age in hits.items():
            x, y = center(panel)
            frame = min(markers.FRAME_COUNT - 1, int(age / markers.FRAME_SECONDS))
            c.create_image(x, y, image=animation.perfect[frame])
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
            self.playback.close()
