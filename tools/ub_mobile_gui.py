"""Mobile chart source tab for the existing Tkinter application."""

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

import ub_mobile as mobile
import ub_preview as preview


class MobilePage:
    def __init__(self, parent, root, runner, colors, cache, status, open_downloads):
        self.root, self.runner, self.colors = root, runner, colors
        self.cache, self.status, self.open_downloads = cache, status, open_downloads
        self.entries = []
        self.visible = []
        self.request = 0

        page = ttk.Frame(parent, padding=14)
        page.pack(fill='both', expand=True)
        source_bar = ttk.Frame(page)
        source_bar.pack(fill='x', pady=(0, 8))
        ttk.Label(source_bar, text='谱面来源').pack(side='left', padx=(0, 8))
        self.source = tk.StringVar()
        source = ttk.Entry(source_bar, textvariable=self.source)
        source.pack(side='left', fill='x', expand=True)
        source.bind('<Return>', lambda _: self.load())
        ttk.Button(source_bar, text='选文件', command=self._choose_file).pack(side='left', padx=(8, 4))
        ttk.Button(source_bar, text='选目录', command=self._choose_folder).pack(side='left', padx=4)
        ttk.Button(source_bar, text='加载', style='Accent.TButton', command=self.load).pack(side='left', padx=(4, 0))
        ttk.Label(page, text='已解码 .eve / .txt、本地目录，或可直接下载的 HTTPS 谱面和目录 JSON',
                  style='Dim.TLabel').pack(anchor='w', pady=(0, 14))

        commands = ttk.Frame(page)
        commands.pack(fill='x', pady=(0, 8))
        ttk.Label(commands, text='筛选').pack(side='left', padx=(0, 8))
        self.query = tk.StringVar()
        self.query.trace_add('write', lambda *_: self._render())
        ttk.Entry(commands, textvariable=self.query, width=26).pack(side='left')
        ttk.Button(commands, text='Lab. 官方搜索', command=lambda: self._official('')).pack(side='right')
        ttk.Button(commands, text='打开分享页', command=lambda: self._official(self.lab.get())).pack(side='right', padx=4)
        self.lab = tk.StringVar()
        ttk.Entry(commands, textvariable=self.lab, width=15).pack(side='right')
        ttk.Label(commands, text='谱面 ID / 分享链接').pack(side='right', padx=(8, 6))

        body = ttk.Frame(page)
        body.pack(fill='both', expand=True)
        columns = ('title', 'artist', 'author', 'difficulty', 'lab_id')
        self.table = ttk.Treeview(body, columns=columns, show='headings', selectmode='browse')
        for key, label, width in zip(columns, ('曲名', '艺人', '作者', '难度', 'Lab. ID'), (290, 160, 145, 90, 100)):
            self.table.heading(key, text=label, anchor='w')
            self.table.column(key, width=width, stretch=key in ('title', 'artist'))
        scroll = ttk.Scrollbar(body, orient='vertical', command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.table.bind('<Double-1>', lambda _: self._preview())
        self.table.bind('<<TreeviewSelect>>', self._sync)

        footer = ttk.Frame(page)
        footer.pack(fill='x', pady=(10, 0))
        self.count = ttk.Label(footer, text='请选择来源', style='Dim.TLabel')
        self.count.pack(side='left')
        self.preview = ttk.Button(footer, text='预览谱面', command=self._preview, state='disabled')
        self.preview.pack(side='right')
        self.save = ttk.Button(footer, text='加入已下载', style='Accent.TButton', command=self._save, state='disabled')
        self.save.pack(side='right', padx=8)
        self.attach = ttk.Button(footer, text='配音频并加入', command=self._add_audio, state='disabled')
        self.attach.pack(side='right')

    def _choose_file(self):
        path = filedialog.askopenfilename(parent=self.root, title='选择已解码的移动端谱面或目录 JSON',
                                         filetypes=[('移动端谱面与目录', '*.eve *.txt *.json')])
        if path:
            self.source.set(path)
            self.load()

    def _choose_folder(self):
        path = filedialog.askdirectory(parent=self.root, title='选择移动端谱面目录')
        if path:
            self.source.set(path)
            self.load()

    def _official(self, value):
        try:
            webbrowser.open(mobile.lab_page(value))
        except ValueError as exc:
            self._error(exc)

    def load(self):
        source = self.source.get()
        self.request += 1
        key = self.request
        self.status('正在加载移动端谱库…')

        def done(entries):
            if key == self.request:
                self.entries = entries
                self._render()
                self.status('已加载 %d 份移动端谱面' % len(entries))

        self.runner.run(lambda: mobile.catalog(source), done,
                        lambda exc: self._error(exc) if key == self.request else None)

    def _render(self):
        text = self.query.get().strip().casefold()
        self.visible = [e for e in self.entries if not text or text in ' '.join(
            (e.title, e.artist, e.author, e.difficulty, e.lab_id)).casefold()]
        self.table.delete(*self.table.get_children())
        for i, e in enumerate(self.visible):
            self.table.insert('', 'end', iid=str(i), values=(e.title, e.artist, e.author, e.difficulty, e.lab_id))
        self.count.configure(text='%d / %d 份谱面' % (len(self.visible), len(self.entries)))
        self._sync()

    def _selected(self):
        rows = self.table.selection()
        return self.visible[int(rows[0])] if rows else None

    def _sync(self, _=None):
        entry = self._selected()
        for button in (self.preview, self.save, self.attach):
            button.configure(state='normal' if entry else 'disabled')
        if entry and entry.lab_id:
            self.lab.set(entry.lab_id)

    def _preview(self):
        entry = self._selected()
        if entry is None:
            return
        self.status('正在读取移动端谱面…')

        def work():
            events, _ = mobile.fetch_chart(entry)
            return preview.from_eve(events, entry.difficulty), mobile.local_audio(entry)

        def done(result):
            timeline, song = result
            self.status('已打开谱面预览')
            preview.Player(self.root, entry.title, [timeline], self.colors, song)

        self.runner.run(work, done, self._error)

    def _add_audio(self):
        path = filedialog.askopenfilename(parent=self.root, title='为谱面选择本地音源',
                                         filetypes=[('音频', '*.wav *.mp3 *.ogg *.flac *.m4a *.aac *.opus')])
        if path:
            self._save(path)

    def _save(self, audio=''):
        entry = self._selected()
        if entry is None:
            return
        self.status('正在加入已下载…')

        def done(_):
            self.status('已加入已下载 · ' + entry.title)
            self.open_downloads()

        self.runner.run(lambda: mobile.save_download(entry, self.cache(), audio), done, self._error)

    def _error(self, exc):
        self.status('移动端谱面处理失败')
        messagebox.showerror('移动端谱库', str(exc), parent=self.root)
