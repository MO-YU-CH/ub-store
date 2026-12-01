"""Mobile chart source tab for the existing Tkinter application."""

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

import ub_mobile as mobile
import ub_preview as preview


class MobilePage:
    def __init__(self, parent, root, runner, colors, cache, status, open_downloads,
                 read_proxy, configure_proxy):
        self.root, self.runner, self.colors = root, runner, colors
        self.cache, self.status, self.open_downloads = cache, status, open_downloads
        self.lab = mobile.LabClient()
        self.read_proxy = read_proxy
        self.entries = []
        self.visible = []
        self.request = 0
        self.official_entries = mobile.bundled_lab_entries()
        self.custom_entries = []
        self.source_label = '内置公开目录'
        self.official_mode = True
        self.activated = False

        page = ttk.Frame(parent, padding=14)
        page.pack(fill='both', expand=True)
        modes = ttk.Frame(page)
        modes.pack(fill='x', pady=(0, 10))
        self.official_pick = ttk.Button(modes, text='官方谱库', command=self._show_official)
        self.official_pick.pack(side='left')
        self.custom_pick = ttk.Button(modes, text='自定义来源', command=self._show_custom)
        self.custom_pick.pack(side='left', padx=6)
        ttk.Button(modes, text='官网完整搜索', command=lambda: self._official('')).pack(side='right')
        ttk.Button(modes, text='代理设置', command=configure_proxy).pack(side='right', padx=6)
        self.refresh = ttk.Button(modes, text='刷新官方榜单', command=self.refresh_official)
        self.refresh.pack(side='right', padx=6)

        self.custom = ttk.Frame(page)
        source_bar = ttk.Frame(self.custom)
        source_bar.pack(fill='x', pady=(0, 8))
        ttk.Label(source_bar, text='谱面来源').pack(side='left', padx=(0, 8))
        self.source = tk.StringVar()
        source = ttk.Entry(source_bar, textvariable=self.source)
        source.pack(side='left', fill='x', expand=True)
        source.bind('<Return>', lambda _: self.load())
        ttk.Button(source_bar, text='选文件', command=self._choose_file).pack(side='left', padx=(8, 4))
        ttk.Button(source_bar, text='选目录', command=self._choose_folder).pack(side='left', padx=4)
        ttk.Button(source_bar, text='加载', style='Accent.TButton', command=self.load).pack(side='left', padx=(4, 0))
        ttk.Label(self.custom, text='已解码 .eve / .txt、本地目录，或可直接下载的 HTTPS 谱面和目录 JSON',
                  style='Dim.TLabel').pack(anchor='w', pady=(0, 14))

        self.commands = ttk.Frame(page)
        self.commands.pack(fill='x', pady=(0, 8))
        ttk.Label(self.commands, text='筛选当前列表').pack(side='left', padx=(0, 8))
        self.query = tk.StringVar()
        self.query.trace_add('write', lambda *_: self._render())
        query = ttk.Entry(self.commands, textvariable=self.query, width=26)
        query.pack(side='left')
        query.bind('<Return>', self._open_query)

        body = ttk.Frame(page)
        body.pack(fill='both', expand=True)
        columns = ('title', 'chart_title', 'artist', 'author', 'difficulty', 'lab_id')
        self.table = ttk.Treeview(body, columns=columns, show='headings', selectmode='browse')
        labels = ('曲名', '谱面名', '艺人', '作者', '难度', 'Lab. ID')
        for key, label, width in zip(columns, labels, (228, 145, 145, 108, 70, 90)):
            self.table.heading(key, text=label, anchor='w')
            self.table.column(key, width=width, stretch=key in ('title', 'artist'))
        scroll = ttk.Scrollbar(body, orient='vertical', command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.table.bind('<Double-1>', lambda _: self._open_selected())
        self.table.bind('<<TreeviewSelect>>', self._sync)

        self.footer = ttk.Frame(page)
        self.footer.pack(fill='x', pady=(10, 0))
        self.count = ttk.Label(self.footer, style='Dim.TLabel')
        self.count.pack(side='left')
        self.details = ttk.Button(self.footer, text='打开官方详情', command=self._open_details, state='disabled')
        self.details.pack(side='right', padx=(8, 0))
        self.file_actions = ttk.Frame(self.footer)
        self.preview = ttk.Button(self.file_actions, text='预览谱面', command=self._preview, state='disabled')
        self.preview.pack(side='right')
        self.save = ttk.Button(self.file_actions, text='加入已下载', style='Accent.TButton', command=self._save, state='disabled')
        self.save.pack(side='right', padx=8)
        self.attach = ttk.Button(self.file_actions, text='配音频并加入', command=self._add_audio, state='disabled')
        self.attach.pack(side='right')
        self._show_official()

    def activate(self):
        if not self.activated:
            self.activated = True
            if self.official_mode:
                self.refresh_official()

    def _show_official(self):
        if not self.official_mode:
            self.request += 1
        self.official_mode = True
        self.custom.pack_forget()
        self.file_actions.pack_forget()
        self.refresh.configure(state='normal')
        self.official_pick.configure(style='Accent.TButton')
        self.custom_pick.configure(style='TButton')
        self.entries = self.official_entries
        self._render()

    def _show_custom(self):
        if self.official_mode:
            self.request += 1
        self.official_mode = False
        self.custom.pack(fill='x', before=self.commands)
        self.file_actions.pack(side='right')
        self.refresh.configure(state='disabled')
        self.official_pick.configure(style='TButton')
        self.custom_pick.configure(style='Accent.TButton')
        self.entries = self.custom_entries
        self._render()

    def refresh_official(self):
        self.request += 1
        key = self.request
        self.refresh.configure(state='disabled')
        self.status('正在读取 Lab. 官方榜单…')
        proxy = self.read_proxy()

        def done(result):
            if key == self.request:
                entries, proxied = result
                self.official_entries = entries
                self.source_label = 'Konami 在线 · ' + ('代理' if proxied else '默认网络')
                self.refresh.configure(state='normal')
                self.entries = entries
                self._render()
                self.status('已连接 Konami，读取 %d 份官方谱面' % len(entries))

        def fail(exc):
            if key == self.request:
                self.refresh.configure(state='normal')
                self.status('%s 当前显示已有目录。' % exc)

        self.runner.run(lambda: self.lab.catalog(proxy), done, fail)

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
            url = mobile.lab_page(value)
        except ValueError as exc:
            self._error(exc)
            return
        if url == mobile.LAB_SEARCH:
            webbrowser.open(url)
            return
        proxy = self.read_proxy()
        self.status('正在从 Konami 读取谱面详情…')

        def done(result):
            entry, _ = result
            self.status('已从 Konami 读取谱面 %s' % entry.lab_id)
            dialog = tk.Toplevel(self.root)
            dialog.title('Konami 谱面详情')
            dialog.transient(self.root)
            content = ttk.Frame(dialog, padding=18)
            content.pack(fill='both', expand=True)
            ttk.Label(content, text=entry.title, style='Head.TLabel', wraplength=410).pack(anchor='w')
            info = '\n'.join(filter(None, (entry.artist, entry.chart_title,
                           '作者 ' + entry.author if entry.author else '',
                           '难度 ' + entry.difficulty if entry.difficulty else '', 'Lab ID ' + entry.lab_id)))
            ttk.Label(content, text=info, wraplength=410).pack(anchor='w', pady=12)
            ttk.Button(content, text='在官网打开', command=lambda: webbrowser.open(url)).pack(side='left')
            ttk.Button(content, text='关闭', command=dialog.destroy).pack(side='right', padx=(10, 0))

        self.runner.run(lambda: self.lab.detail(value, proxy), done, self._error)

    def load(self):
        if self.official_mode:
            self._show_custom()
        source = self.source.get()
        self.request += 1
        key = self.request
        self.status('正在加载移动端谱库…')

        def done(entries):
            if key == self.request:
                self.custom_entries = entries
                self.entries = entries
                self._render()
                self.status('已加载 %d 份移动端谱面' % len(entries))

        self.runner.run(lambda: mobile.catalog(source), done,
                        lambda exc: self._error(exc) if key == self.request else None)

    def _render(self):
        text = self.query.get().strip().casefold()
        self.visible = [e for e in self.entries if not text or text in ' '.join(
            (e.title, e.chart_title, e.artist, e.author, e.difficulty, e.lab_id)).casefold()]
        self.table.delete(*self.table.get_children())
        for i, e in enumerate(self.visible):
            self.table.insert('', 'end', iid=str(i), values=(e.title, e.chart_title, e.artist, e.author,
                                                               e.difficulty, e.lab_id))
        label = self.source_label if self.official_mode else '自定义来源'
        self.count.configure(text='%s · %d / %d' % (label, len(self.visible), len(self.entries)))
        self._sync()

    def _selected(self):
        rows = self.table.selection()
        return self.visible[int(rows[0])] if rows else None

    def _sync(self, _=None):
        entry = self._selected()
        for button in (self.preview, self.save, self.attach):
            button.configure(state='normal' if entry and entry.source else 'disabled')
        self.details.configure(state='normal' if entry and entry.lab_id else 'disabled')

    def _open_details(self):
        entry = self._selected()
        if entry and entry.lab_id:
            self._official(entry.lab_id)

    def _open_query(self, _=None):
        text = self.query.get().strip()
        if (len(text) == 8 and text.isascii() and text.isdigit()) or '://' in text:
            self._official(text)

    def _open_selected(self):
        if self.official_mode:
            self._open_details()
        else:
            self._preview()

    def _preview(self):
        entry = self._selected()
        if entry is None or not entry.source:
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
        if entry is None or not entry.source:
            return
        self.status('正在加入已下载…')

        def done(_):
            self.status('已加入已下载 · ' + entry.title)
            self.open_downloads()

        self.runner.run(lambda: mobile.save_download(entry, self.cache(), audio), done, self._error)

    def _error(self, exc):
        self.status('移动端谱面处理失败')
        messagebox.showerror('移动端谱库', str(exc), parent=self.root)
