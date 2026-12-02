"""Mobile chart source tab for the existing Tkinter application."""

from dataclasses import replace
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

import ub_mobile as mobile
import ub_lab as lab
import ub_preview as preview


class MobilePage:
    def __init__(self, parent, root, runner, colors, cache, status, open_downloads,
                 read_proxy, configure_proxy, game_dir, preview_dir):
        self.root, self.runner, self.colors = root, runner, colors
        self.cache, self.status, self.open_downloads = cache, status, open_downloads
        self.lab = mobile.LabClient()
        self.read_proxy = read_proxy
        self.game_dir, self.preview_dir = game_dir, preview_dir
        self.entries = []
        self.visible = []
        self.request = 0
        self.downloaded = mobile.saved_lab_charts(cache())
        self.account_file = Path(cache()).parent / 'lab_account.json'
        self.account = lab.load_account(self.account_file)
        self.linked = {}
        self.official_entries = {e.lab_id: e for e in mobile.bundled_lab_entries()}
        self.official_entries.update(self.downloaded)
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
        ttk.Button(modes, text='官网搜索', command=lambda: self._official('')).pack(side='right')
        ttk.Button(modes, text='代理设置', command=configure_proxy).pack(side='right', padx=6)
        self.account_pick = ttk.Button(modes, text='Lab 账号', command=self._configure_account)
        self.account_pick.pack(side='right', padx=6)
        self.refresh = ttk.Button(modes, text='同步公开目录', command=self.refresh_official)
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
        self.online_search = ttk.Button(self.commands, text='在 Lab. 按曲名搜索', command=self._open_query)
        self.online_search.pack(side='left', padx=8)

        body = ttk.Frame(page)
        body.pack(fill='both', expand=True)
        columns = ('title', 'chart_title', 'artist', 'author', 'difficulty', 'lab_id', 'source')
        self.table = ttk.Treeview(body, columns=columns, show='headings', selectmode='browse')
        labels = ('曲名', '谱面名', '艺人', '作者', '难度', 'Lab. ID', '谱面文件')
        for key, label, width in zip(columns, labels, (206, 125, 125, 98, 65, 83, 88)):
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
        self.save = ttk.Button(self.file_actions, text='下载谱面', style='Accent.TButton', command=self._save, state='disabled')
        self.save.pack(side='right', padx=8)
        self.attach = ttk.Button(self.file_actions, text='配音频并加入', command=self._add_audio, state='disabled')
        self.attach.pack(side='right')
        self.associate = ttk.Button(self.file_actions, text='关联谱面…', command=self._associate, state='disabled')
        self.associate.pack(side='right', padx=(0, 8))
        self.file_actions.pack(side='right')
        self._show_official()

    def activate(self):
        if not self.activated:
            self.activated = True
            if self.official_mode:
                self.refresh_official(complete=False)

    def _show_official(self):
        if not self.official_mode:
            self.request += 1
        self.official_mode = True
        self.custom.pack_forget()
        self.refresh.configure(state='normal')
        self.online_search.configure(state='normal')
        self.official_pick.configure(style='Accent.TButton')
        self.custom_pick.configure(style='TButton')
        self._show_official_entries()

    def _show_custom(self):
        if self.official_mode:
            self.request += 1
        self.official_mode = False
        self.custom.pack(fill='x', before=self.commands)
        self.refresh.configure(state='disabled')
        self.online_search.configure(state='disabled')
        self.official_pick.configure(style='TButton')
        self.custom_pick.configure(style='Accent.TButton')
        self.entries = self.custom_entries
        self._render()

    def _show_official_entries(self):
        self.entries = []
        for lab_id, entry in self.official_entries.items():
            source = self.linked.get(lab_id) or self.downloaded.get(lab_id)
            self.entries.append(replace(entry, source=source.source, audio=source.audio) if source else entry)
        self._render()

    def refresh_official(self, complete=True, title=''):
        self.request += 1
        key = self.request
        self.refresh.configure(state='disabled')
        self.online_search.configure(state='disabled')
        self.status('正在读取 Lab. 官方公开谱面…')
        proxy = self.read_proxy()

        def update(entries, pages, total):
            if key == self.request:
                self.official_entries.update((entry.lab_id, entry) for entry in entries)
                self.source_label = 'Konami 公开目录 · 同步中'
                self._show_official_entries()
                self.status('已读取 %d 页、%d 份谱面…' % (pages, total))

        def on_page(entries, pages, total):
            self.runner.q.put((update, (entries, pages, total), {}))

        def enable():
            self.refresh.configure(state='normal')
            self.online_search.configure(state='normal')

        def done(result):
            if key == self.request:
                entries, proxied = result
                self.official_entries.update((entry.lab_id, entry) for entry in entries)
                self.source_label = 'Konami 公开目录 · ' + ('代理' if proxied else '默认网络')
                enable()
                self._show_official_entries()
                self.status('本次读取 %d 份 Lab. 公开谱面' % len(entries))

        def fail(exc):
            if key == self.request:
                enable()
                self.source_label = 'Konami 公开目录 · 同步中断'
                self._show_official_entries()
                self.status('%s 已保留读取到的条目。' % exc)

        def work():
            cancelled = lambda: key != self.request
            if title:
                return self.lab.search_song(title, proxy, on_page, cancelled)
            if complete:
                return self.lab.public_catalog(proxy, on_page, cancelled)
            return self.lab.catalog(proxy)

        self.runner.run(work, done, fail)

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
            self.official_entries[entry.lab_id] = entry
            if self.official_mode:
                self.query.set(entry.lab_id)
                self._show_official_entries()
                if self.visible:
                    self.table.selection_set('0')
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
            if entry.lab_id not in self.linked and entry.lab_id not in self.downloaded:
                ttk.Label(content, text='官网详情提供目录信息。已有 .eve 或 .txt 时，可在谱库中关联并预览。',
                          wraplength=410).pack(anchor='w', pady=(0, 10))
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
                self.linked.update((entry.lab_id, entry) for entry in entries if entry.lab_id)
                for entry in entries:
                    if entry.lab_id and entry.lab_id not in self.official_entries:
                        self.official_entries[entry.lab_id] = entry
                self.entries = entries
                self._render()
                self.status('已加载 %d 份移动端谱面' % len(entries))

        self.runner.run(lambda: mobile.catalog(source), done,
                        lambda exc: self._error(exc) if key == self.request else None)

    def _render(self):
        selected = self._selected()
        text = self.query.get().strip().casefold()
        self.visible = [e for e in self.entries if not text or text in ' '.join(
            (e.title, e.chart_title, e.artist, e.author, e.difficulty, e.lab_id)).casefold()]
        self.table.delete(*self.table.get_children())
        for i, e in enumerate(self.visible):
            self.table.insert('', 'end', iid=str(i), values=(e.title, e.chart_title, e.artist, e.author,
                                                               e.difficulty, e.lab_id,
                                                               '可预览' if e.source
                                                               else ('可直连' if e.lab_id else '仅目录')))
            if selected and ((e.lab_id and e.lab_id == selected.lab_id)
                             or (e.source and e.source == selected.source)):
                self.table.selection_set(str(i))
        label = self.source_label if self.official_mode else '自定义来源'
        self.count.configure(text='%s · %d / %d' % (label, len(self.visible), len(self.entries)))
        self._sync()

    def _selected(self):
        rows = self.table.selection()
        return self.visible[int(rows[0])] if rows else None

    def _sync(self, _=None):
        entry = self._selected()
        for button in (self.preview, self.attach):
            button.configure(state='normal' if entry and entry.source else 'disabled')
        self.save.configure(state='normal' if entry and (entry.source or entry.lab_id) else 'disabled')
        self.details.configure(state='normal' if entry and entry.lab_id else 'disabled')
        self.associate.configure(state='normal' if self.official_mode and entry and entry.lab_id else 'disabled')

    def _open_details(self):
        entry = self._selected()
        if entry and entry.lab_id:
            self._official(entry.lab_id)

    def _open_query(self, _=None):
        text = self.query.get().strip()
        if (len(text) == 8 and text.isascii() and text.isdigit()) or '://' in text:
            self._official(text)
        elif text and self.official_mode and not self.online_search.instate(['disabled']):
            self.refresh_official(title=text)

    def _open_selected(self):
        entry = self._selected()
        if entry and entry.source:
            self._preview()
        elif self.official_mode:
            self._open_details()

    def _associate(self):
        entry = self._selected()
        if not entry or not entry.lab_id:
            return
        file = filedialog.askopenfilename(parent=self.root, title='关联已取得的 Lab. 谱面文件',
                                         filetypes=[('已解码谱面', '*.eve *.txt')])
        if file:
            linked = replace(entry, source=str(Path(file).resolve()), audio='')

            def done(_):
                self.linked[entry.lab_id] = linked
                if self.official_mode:
                    self._show_official_entries()
                self.status('已关联 Lab. 谱面 · ' + entry.title)

            self.runner.run(lambda: mobile.fetch_chart(linked), done, self._error)

    def _preview(self):
        entry = self._selected()
        if entry is None or not entry.source:
            return
        self.status('正在读取移动端谱面…')
        game = self.game_dir()

        def work():
            return preview.prepare_mobile(entry, self.preview_dir, game=game)

        def done(playback):
            self.status('已打开谱面预览')
            preview.Player(self.root, entry.title, playback, self.colors, game, self.runner)

        self.runner.run(work, done, self._error)

    def _add_audio(self):
        path = filedialog.askopenfilename(parent=self.root, title='为谱面选择本地音源',
                                         filetypes=[('音频', '*.wav *.mp3 *.ogg *.flac *.m4a *.aac *.opus')])
        if path:
            self._save(path)

    def _save(self, audio=''):
        entry = self._selected()
        if entry is None or not (entry.source or entry.lab_id):
            return
        # 没有本地账号时，公开谱面由中继提供。
        account = self.account if not entry.source else None
        self.status('正在下载谱面…')
        cache = self.cache()

        def done(downloaded):
            self.downloaded = downloaded
            if self.official_mode:
                self._show_official_entries()
            self.status('已加入已下载 · ' + entry.title)
            self.open_downloads()

        def work():
            target = entry
            if not entry.source:
                chart = lab.fetch(account, entry.lab_id)
                playable = lab.entry(chart, Path(cache) / 'lab-src')
                target = replace(entry, source=playable.source)
            mobile.save_download(target, cache, audio)
            return mobile.saved_lab_charts(cache)

        self.runner.run(work, done, self._error)

    def _configure_account(self):
        """Store the mobile token pair, which is what makes direct downloads work."""
        dialog = tk.Toplevel(self.root)
        dialog.title('jubeat Lab. 账号')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill='both', expand=True)
        token = tk.StringVar(value=self.account.token if self.account else '')
        device = tk.StringVar(value=self.account.device_id if self.account else '')
        proxy = tk.StringVar(value=self.account.proxy if self.account else (self.read_proxy() or ''))
        for row, (label, variable) in enumerate((('登录令牌', token), ('设备标识', device),
                                                 ('接口代理', proxy))):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky='w', pady=4)
            ttk.Entry(form, textvariable=variable, width=62).grid(row=row, column=1, sticky='we', pady=4)
        ttk.Label(form, text='令牌来自已登录的移动端客户端，只保存在本机。',
                  style='Dim.TLabel').grid(row=3, column=0, columnspan=2, sticky='w', pady=(8, 0))
        actions = ttk.Frame(form)
        actions.grid(row=4, column=0, columnspan=2, sticky='e', pady=(12, 0))

        def register():
            """Let the store create its own guest account instead of asking for one."""
            self.status('正在注册新账号…')

            def done(account):
                self.account = account
                try:
                    lab.save_account(self.account_file, account.token, account.device_id,
                                     account.proxy)
                except OSError as exc:
                    messagebox.showerror('jubeat Lab.', str(exc), parent=dialog)
                    return
                dialog.destroy()
                self.status('已注册新账号 %s' % (account.player_id or ''))

            self.runner.run(lambda: lab.enroll(proxy.get().strip()), done, self._error)

        def confirm():
            values = (token.get().strip(), device.get().strip(), proxy.get().strip())
            if not values[0] or not values[1]:
                messagebox.showwarning('jubeat Lab.', '请填写令牌与设备标识。', parent=dialog)
                return
            try:
                lab.save_account(self.account_file, *values)
            except OSError as exc:
                messagebox.showerror('jubeat Lab.', str(exc), parent=dialog)
                return
            self.account = lab.Account(*values)
            dialog.destroy()
            self.status('正在验证 Lab. 账号…')
            self.runner.run(self.account.sign_in, lambda _: self.status('Lab. 账号可用，可直接下载谱面'),
                            self._error)

        ttk.Button(actions, text='取消', command=dialog.destroy).pack(side='right')
        ttk.Button(actions, text='保存', style='Accent.TButton',
                   command=confirm).pack(side='right', padx=(0, 8))
        ttk.Button(actions, text='注册新账号', command=register).pack(side='right', padx=(0, 8))
        dialog.grab_set()
        dialog.wait_window()

    def _error(self, exc):
        self.status('移动端谱面处理失败')
        messagebox.showerror('移动端谱库', str(exc), parent=self.root)
