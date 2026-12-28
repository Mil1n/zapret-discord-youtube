"""MIL1N Network Studio: separate read-only diagnostic UI."""
from __future__ import annotations

import argparse
import pathlib
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import VERSION
from . import inventory, latency, preferences, updates


def text(value, limit=500):
    return str(value if value is not None else '—').replace('\x00', '')[:limit]


def number(value, suffix=''):
    return '—' if value is None else f'{value:.1f}{suffix}'


def resource(name):
    base = pathlib.Path(getattr(sys, '_MEIPASS', pathlib.Path(__file__).resolve().parents[1]))
    return base / 'assets' / name


class Studio:
    def __init__(self, root, *, test_mode=False, settings_path=None):
        self.root = root
        self.test_mode = test_mode
        self.settings_path = settings_path
        self.prefs, warning = preferences.load_preferences(settings_path)
        self.snapshot = None
        self.samples = []
        self.releases = []
        self.release_result = None
        self.hash_result = None
        self._selected_file = None
        self.worker_events = queue.Queue()
        self.busy = set()
        self.stop_event = threading.Event()
        self.closed = False
        self.root.title('MIL1N Network Studio')
        self.root.geometry('1080x720')
        self.root.minsize(820, 570)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        try:
            self.root.iconbitmap(str(resource('icon.ico')))
        except tk.TclError:
            try:
                self.icon = tk.PhotoImage(file=str(resource('icon.png')))
                self.root.iconphoto(True, self.icon)
            except tk.TclError:
                pass
        self.style = ttk.Style(root)
        self.style.theme_use('clam')
        self.build()
        if warning:
            self.set_status(self.tr('Настройки не прочитаны. Используются стандартные.', 'Settings unavailable. Defaults are in use.'))
        self.root.after(70, self.poll)

    def tr(self, ru, en):
        return en if self.prefs.language == 'en' else ru

    def close(self):
        self.closed = True
        self.stop_event.set()
        self.root.destroy()

    def set_status(self, message):
        self.status.set(text(message, 600))

    def configure_style(self):
        self.colors = (dict(bg='#071525', panel='#10243a', raised='#1b3550',
                            fg='#eef5fd', muted='#adc0d4', accent='#56e0ce', border='#24455d', danger='#ffd38a')
                       if self.prefs.theme == 'dark' else
                       dict(bg='#e9eff6', panel='#ffffff', raised='#d5e5ef',
                            fg='#142c40', muted='#38566c', accent='#087e7e', border='#abc6d9', danger='#9b4b12'))
        c = self.colors
        self.root.configure(bg=c['bg'])
        s = self.style
        s.configure('.', background=c['bg'], foreground=c['fg'], font=('Segoe UI', 10))
        s.configure('TFrame', background=c['bg'])
        s.configure('Panel.TFrame', background=c['panel'])
        s.configure('TLabel', background=c['bg'], foreground=c['fg'])
        s.configure('Panel.TLabel', background=c['panel'], foreground=c['fg'])
        s.configure('Muted.TLabel', background=c['bg'], foreground=c['muted'])
        s.configure('Title.TLabel', font=('Segoe UI', 22, 'bold'), foreground=c['fg'])
        s.configure('Metric.TLabel', font=('Segoe UI', 24, 'bold'), background=c['panel'], foreground=c['accent'])
        s.configure('PanelTitle.TLabel', font=('Segoe UI', 14, 'bold'), background=c['panel'], foreground=c['fg'])
        s.configure('TButton', background=c['raised'], foreground=c['fg'], padding=(11, 8), bordercolor=c['border'])
        s.map('TButton', background=[('active', c['border']), ('disabled', c['panel'])],
              foreground=[('disabled', c['muted'])])
        s.configure('Accent.TButton', background=c['accent'], foreground=c['bg'])
        s.map('Accent.TButton', background=[('active', c['accent']), ('disabled', c['panel'])],
              foreground=[('disabled', c['muted']), ('!disabled', c['bg'])])
        s.configure('TNotebook', background=c['bg'], borderwidth=0)
        s.configure('TNotebook.Tab', padding=(12, 10), background=c['panel'], foreground=c['muted'])
        s.map('TNotebook.Tab', background=[('selected', c['raised'])], foreground=[('selected', c['fg'])])
        s.configure('Treeview', background=c['panel'], fieldbackground=c['panel'], foreground=c['fg'], rowheight=27, bordercolor=c['border'])
        s.map('Treeview', background=[('selected', c['raised'])], foreground=[('selected', c['fg'])])
        s.configure('Treeview.Heading', background=c['raised'], foreground=c['fg'], padding=7)
        s.configure('TEntry', fieldbackground=c['panel'], foreground=c['fg'], insertcolor=c['fg'])
        s.configure('TCombobox', fieldbackground=c['panel'], background=c['raised'], foreground=c['fg'], arrowcolor=c['fg'])
        s.map('TCombobox', fieldbackground=[('readonly',c['panel'])], foreground=[('readonly',c['fg'])])
        s.configure('TCheckbutton', background=c['bg'], foreground=c['fg'])
        s.configure('Vertical.TScrollbar', background=c['raised'], troughcolor=c['panel'])

    def label(self, parent, value, *, style='TLabel', wrap=840, **kw):
        return ttk.Label(parent, text=value, style=style, wraplength=wrap, **kw)

    def button(self, parent, value, command, *, accent=False):
        return ttk.Button(parent, text=value, command=command, style='Accent.TButton' if accent else 'TButton')

    def section(self, parent, title, description):
        self.label(parent, title, style='Title.TLabel').pack(anchor='w', pady=(0, 5))
        self.label(parent, description, style='Muted.TLabel').pack(anchor='w', pady=(0, 12))

    def tab(self, label):
        frame = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(frame, text=label)
        return frame

    def build(self):
        selected = self.tabs.index('current') if hasattr(self, 'tabs') else 0
        self.configure_style()
        for child in self.root.winfo_children():
            child.destroy()
        outer = ttk.Frame(self.root, padding=(18, 12))
        outer.pack(fill='both', expand=True)
        header = ttk.Frame(outer)
        header.pack(fill='x', pady=(0, 12))
        self.label(header, 'MIL1N  /  NETWORK STUDIO', style='Title.TLabel').pack(side='left')
        self.label(header, f'v{VERSION}  •  '+self.tr('Только чтение', 'Read-only'), style='Muted.TLabel').pack(side='right')
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill='both', expand=True)
        self.build_dashboard(self.tab(self.tr('Обзор', 'Overview')))
        self.build_inventory(self.tab(self.tr('Диагностика', 'Diagnostics')))
        self.build_latency(self.tab(self.tr('Монитор сети', 'Latency monitor')))
        self.build_updates(self.tab(self.tr('Версии и файлы', 'Versions & files')))
        self.build_preferences(self.tab(self.tr('Настройки', 'Preferences')))
        self.status = tk.StringVar(value=self.tr('Готово. Нет автоматических сетевых запросов.', 'Ready. No automatic network requests.'))
        ttk.Label(outer, textvariable=self.status, style='Muted.TLabel', wraplength=980).pack(fill='x', pady=(10, 0))
        self.tabs.select(min(selected, 4))
        self.render_snapshot()
        self.render_latency()
        self.render_updates()
        self.refresh_buttons()

    def build_dashboard(self, frame):
        self.section(frame, self.tr('Состояние компьютера', 'System overview'),
                     self.tr('Локальные данные о процессах, службах, драйверах и сетевых адаптерах. Без повышения прав.',
                             'Local process, service, driver, and network adapter information. No elevation.'))
        cards = ttk.Frame(frame)
        cards.pack(fill='x', pady=(0, 16))
        self.metric_labels = {}
        for index,(key,name) in enumerate([('processes',self.tr('Процессы','Processes')),('services',self.tr('Службы','Services')),
                                           ('drivers',self.tr('Драйверы','Drivers')),('adapters',self.tr('Адаптеры','Adapters'))]):
            cards.columnconfigure(index, weight=1)
            card = ttk.Frame(cards, style='Panel.TFrame', padding=15)
            card.grid(row=0, column=index, sticky='nsew', padx=(0, 6))
            self.label(card, name, style='Panel.TLabel').pack(anchor='w')
            label = self.label(card, '—', style='Metric.TLabel')
            label.pack(anchor='w', pady=(5, 0))
            self.metric_labels[key] = label
        card = ttk.Frame(frame, style='Panel.TFrame', padding=18)
        card.pack(fill='x', pady=(0, 10))
        self.label(card, self.tr('Сведения о системе','System details'), style='PanelTitle.TLabel').pack(anchor='w')
        self.platform_label = self.label(card, '—', style='Panel.TLabel')
        self.platform_label.pack(anchor='w', pady=(8, 10))
        self.overview_refresh = self.button(card, self.tr('Обновить состояние','Refresh status'), self.request_inventory, accent=True)
        self.overview_refresh.pack(anchor='w')
        self.label(frame, self.tr('Приложение не изменяет настройки Windows, не запускает/останавливает службы и не управляет сетевыми движками.',
                                  'The app does not change Windows settings, start/stop services, or control network engines.'), style='Muted.TLabel').pack(anchor='w', pady=(5,0))

    def build_inventory(self, frame):
        self.section(frame, self.tr('Локальная диагностика','Local diagnostics'),
                     self.tr('Просмотр фактического состояния; отсутствующие данные обозначаются отдельно. Конфликт нельзя доказать только по наличию драйвера.',
                             'Inspect factual status. Missing data is marked separately. Driver presence alone does not establish a conflict.'))
        row=ttk.Frame(frame)
        row.pack(fill='x', pady=(0, 8))
        self.inventory_choices={'processes':self.tr('Процессы','Processes'),'services':self.tr('Службы','Services'),'drivers':self.tr('Драйверы','Drivers'),'adapters':self.tr('Адаптеры','Adapters')}
        self.inv_choice=tk.StringVar(value=self.inventory_choices['adapters'])
        combo=ttk.Combobox(row,textvariable=self.inv_choice,values=list(self.inventory_choices.values()),state='readonly',width=17)
        combo.pack(side='left',padx=(0,8))
        combo.bind('<<ComboboxSelected>>',lambda _:self.render_inventory())
        self.inv_filter=tk.StringVar()
        entry=ttk.Entry(row,textvariable=self.inv_filter)
        entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        self.inv_filter.trace_add('write',lambda *_: self.render_inventory())
        self.inv_refresh=self.button(row,self.tr('Обновить','Refresh'),self.request_inventory,accent=True)
        self.inv_refresh.pack(side='right')
        grid=ttk.Frame(frame)
        grid.pack(fill='both',expand=True)
        grid.columnconfigure(0,weight=1);grid.rowconfigure(0,weight=1)
        self.tree=ttk.Treeview(grid,show='headings',selectmode='browse')
        self.tree.grid(row=0,column=0,sticky='nsew')
        scroll=ttk.Scrollbar(grid,orient='vertical',command=self.tree.yview)
        scroll.grid(row=0,column=1,sticky='ns')
        self.tree.configure(yscrollcommand=scroll.set)
        self.inv_details=self.label(frame,'',style='Muted.TLabel',wrap=950)
        self.inv_details.pack(anchor='w',pady=(7,0))

    def build_latency(self, frame):
        self.section(frame,self.tr('Монитор задержки','Latency monitor'),
                     self.tr('Одна выбранная IPv4-цель, ограниченная серия ICMP. Только по кнопке. Не сканирует сеть.',
                             'One manually selected IPv4 target, a bounded ICMP series. Starts only on click; no scanning.'))
        line=ttk.Frame(frame)
        line.pack(fill='x')
        self.target=tk.StringVar(value='127.0.0.1')
        self.label(line,self.tr('IPv4-адрес','IPv4 address')).pack(side='left',padx=(0,8))
        ttk.Entry(line,textvariable=self.target,width=24).pack(side='left',padx=(0,8))
        self.lat_start=self.button(line,self.tr('10 измерений','10 samples'),self.request_latency,accent=True)
        self.lat_start.pack(side='left',padx=(0,6))
        self.lat_stop=self.button(line,self.tr('Стоп','Stop'),self.stop_latency)
        self.lat_stop.pack(side='left')
        self.label(frame,self.tr('По умолчанию локальный компьютер. Вводите адрес только собственного или разрешённого узла. Цель не сохраняется.',
                                  'Default: this computer. Enter only an owned or authorized host. The target is not saved.'),style='Muted.TLabel').pack(anchor='w',pady=(8,10))
        self.chart=tk.Canvas(frame,height=220,bg=self.colors['panel'],highlightthickness=1,highlightbackground=self.colors['border'])
        self.chart.pack(fill='both',expand=True,pady=(0,10))
        self.chart.bind('<Configure>',lambda _:self.draw_chart())
        self.lat_summary=self.label(frame,'',wrap=960)
        self.lat_summary.pack(anchor='w',pady=(4,4))
        self.lat_details=self.label(frame,'',style='Muted.TLabel',wrap=960)
        self.lat_details.pack(anchor='w')

    def build_updates(self,frame):
        self.section(frame,self.tr('Центр версий и целостности','Version & integrity center'),
                     self.tr('Проверяет только выпуски Network Studio вручную. Не загружает и не запускает программы.','Manually checks only Network Studio releases. No executable downloads or launches.'))
        version_row=ttk.Frame(frame)
        version_row.pack(fill='x',pady=(0,8))
        self.label(version_row,self.tr('Установленная версия: ','Installed version: ')+VERSION).pack(side='left')
        self.update_button=self.button(version_row,self.tr('Проверить выпуски','Check releases'),self.request_updates,accent=True)
        self.update_button.pack(side='right')
        self.update_status=self.label(frame,'',style='Muted.TLabel')
        self.update_status.pack(fill='x',pady=(0,8))
        changelog_frame=ttk.Frame(frame)
        changelog_frame.pack(fill='both',expand=True,pady=(0,12))
        self.changelog=tk.Text(changelog_frame,bg=self.colors['panel'],fg=self.colors['fg'],height=6,wrap='word',relief='flat',padx=9,pady=8,state='disabled')
        self.changelog.pack(side='left',fill='both',expand=True)
        scroll=ttk.Scrollbar(changelog_frame,orient='vertical',command=self.changelog.yview)
        scroll.pack(side='right',fill='y');self.changelog.config(yscrollcommand=scroll.set)
        card=ttk.Frame(frame,style='Panel.TFrame',padding=12)
        card.pack(fill='x')
        self.label(card,self.tr('SHA-256 файла','File SHA-256'),style='PanelTitle.TLabel').pack(anchor='w')
        file_row=ttk.Frame(card,style='Panel.TFrame')
        file_row.pack(fill='x',pady=(8,6))
        self.file_label=self.label(file_row,self.tr('Файл не выбран','No file selected'),style='Panel.TLabel',wrap=570)
        self.file_label.pack(side='left',fill='x',expand=True)
        self.choose_button=self.button(file_row,self.tr('Выбрать файл','Choose file'),self.choose_file)
        self.choose_button.pack(side='right')
        hash_row=ttk.Frame(card,style='Panel.TFrame')
        hash_row.pack(fill='x',pady=(0,6))
        self.expected=tk.StringVar()
        self.label(hash_row,self.tr('Ожидаемый хэш (необязательно)','Expected hash (optional)'),style='Panel.TLabel').pack(side='left',padx=(0,8))
        ttk.Entry(hash_row,textvariable=self.expected).pack(side='left',fill='x',expand=True,padx=(0,6))
        self.hash_button=self.button(hash_row,self.tr('Проверить','Verify'),self.request_hash,accent=True)
        self.hash_button.pack(side='right')
        self.hash_text=tk.StringVar()
        ttk.Entry(card,textvariable=self.hash_text,state='readonly').pack(fill='x')
        self.hash_status=self.label(card,'',style='Panel.TLabel',wrap=890)
        self.hash_status.pack(anchor='w',pady=(5,0))
        self.label(card,self.tr('Совпадение хэша проверяет целостность, но не подтверждает личность издателя.',
                                'A matching hash verifies integrity, not the publisher’s identity.'),style='Panel.TLabel').pack(anchor='w',pady=(5,0))

    def build_preferences(self,frame):
        self.section(frame,self.tr('Персонализация и копия','Personalization & backup'),
                     self.tr('Сохраняются только язык и тема Network Studio; не сохраняются адреса, отчёты или чужие настройки.',
                             'Only Network Studio language and theme are saved; no addresses, reports or external settings.'))
        self.language=tk.StringVar(value=self.prefs.language)
        self.theme=tk.StringVar(value=self.prefs.theme)
        row=ttk.Frame(frame)
        row.pack(fill='x',pady=(0,8))
        self.label(row,self.tr('Язык (ru/en)','Language (ru/en)')).pack(side='left',padx=(0,10))
        ttk.Combobox(row,values=['ru','en'],textvariable=self.language,state='readonly',width=10).pack(side='left')
        row=ttk.Frame(frame)
        row.pack(fill='x',pady=(0,10))
        self.label(row,self.tr('Тема (dark/light)','Theme (dark/light)')).pack(side='left',padx=(0,10))
        ttk.Combobox(row,values=['dark','light'],textvariable=self.theme,state='readonly',width=10).pack(side='left')
        self.save_ui=self.button(frame,self.tr('Сохранить настройки','Save preferences'),self.save_ui_prefs,accent=True)
        self.save_ui.pack(anchor='w',pady=(0,12))
        card=ttk.Frame(frame,style='Panel.TFrame',padding=15)
        card.pack(fill='x')
        self.label(card,self.tr('Резервная копия','Preferences backup'),style='PanelTitle.TLabel').pack(anchor='w')
        self.label(card,self.tr('Импорт покажет предварительный просмотр до изменения. Экспорт не содержит сетевых данных.',
                                'Import shows a preview before any change. Exports contain no network information.'),style='Panel.TLabel').pack(anchor='w',pady=(6,12))
        buttons=ttk.Frame(card,style='Panel.TFrame')
        buttons.pack(fill='x')
        self.export_ui=self.button(buttons,self.tr('Экспорт JSON','Export JSON'),self.export_prefs)
        self.export_ui.pack(side='left',padx=(0,8))
        self.import_ui=self.button(buttons,self.tr('Импорт JSON','Import JSON'),self.import_prefs)
        self.import_ui.pack(side='left')
        self.label(frame,self.tr('Проверка обновлений только вручную. Программа не требует прав администратора.',
                                  'Update check is manual only. The program does not require administrator privileges.'),style='Muted.TLabel').pack(anchor='w',pady=(12,0))

    def begin(self, name, job):
        if name in self.busy or self.closed:
            return
        self.busy.add(name)
        self.refresh_buttons()
        def worker():
            try:
                result=job()
                self.worker_events.put((name,'result',result))
            except Exception:
                # Do not log paths, addresses, potentially sensitive stdout or exception data.
                self.worker_events.put((name,'error',None))
        threading.Thread(target=worker,daemon=True,name='network-studio-'+name).start()

    def refresh_buttons(self):
        for widget,enabled in [
            (self.overview_refresh,'inventory' not in self.busy),
            (self.inv_refresh,'inventory' not in self.busy),
            (self.lat_start,'latency' not in self.busy),
            (self.lat_stop,'latency' in self.busy),
            (self.update_button,'updates' not in self.busy),
            (self.choose_button,'hash' not in self.busy),
            (self.hash_button,'hash' not in self.busy and self._selected_file is not None),
            (self.save_ui,not self.busy),(self.import_ui,not self.busy)]:
            widget.state(['!disabled'] if enabled else ['disabled'])

    def poll(self):
        if self.closed:
            return
        while True:
            try:
                name,kind,value=self.worker_events.get_nowait()
            except queue.Empty:
                break
            if name=='latency' and kind=='sample':
                self.samples.append(value)
                self.render_latency()
                continue
            self.busy.discard(name)
            if kind=='error':
                if name=='updates':
                    self.release_result=False
                    self.releases=[]
                    self.render_updates()
                    self.update_status.config(text=self.tr('Не удалось получить список выпусков.','Could not retrieve releases.'))
                elif name=='hash':
                    self.hash_result=None
                    self.render_updates()
                    self.hash_status.config(text=self.tr('Файл недоступен, изменился или превышает лимит 1 ГБ.','File unavailable, changed, or exceeds the 1 GB limit.'))
                self.set_status(self.tr('Операция недоступна или завершилась ошибкой.','Operation unavailable or failed.'))
            elif name=='inventory':
                self.snapshot=value;self.render_snapshot();self.set_status(self.tr('Состояние получено.','Status loaded.'))
            elif name=='latency':
                self.samples=list(value);self.render_latency();self.set_status(self.tr('Серия завершена.','Series finished.'))
            elif name=='updates':
                self.releases=value;self.release_result=True;self.render_updates();self.set_status(self.tr('Проверка версий завершена.','Version check finished.'))
            elif name=='hash':
                self.hash_result=value;self.render_updates();self.set_status(self.tr('Проверка файла завершена.','File check finished.'))
            self.refresh_buttons()
        self.root.after(70,self.poll)

    def request_inventory(self):
        self.set_status(self.tr('Читаю локальное состояние…','Reading local state…'))
        self.begin('inventory',inventory.snapshot)

    def render_snapshot(self):
        data=self.snapshot or {}
        for k,label in self.metric_labels.items():
            value=data.get(k)
            unavailable=data.get('platform')!='Windows' or any(str(e).startswith(k+':') for e in data.get('errors',[]))
            label.config(text=str(len(value)) if isinstance(value,list) and not unavailable else '—')
        self.platform_label.config(text=text(data.get('platform'),300))
        self.render_inventory()

    def render_inventory(self):
        key=next((k for k,v in self.inventory_choices.items() if v==self.inv_choice.get()),'adapters')
        keys={'processes':('name','pid'),'services':('name','state','start_mode'),'drivers':('name','state','start_mode'),'adapters':('name','status','link_speed')}[key]
        headings={'name':self.tr('Название','Name'),'pid':'PID','state':self.tr('Состояние','State'),'start_mode':self.tr('Тип запуска','Start mode'),'status':self.tr('Статус','Status'),'link_speed':self.tr('Скорость соединения','Link speed')}
        self.tree.delete(*self.tree.get_children())
        self.tree.configure(columns=keys)
        for k in keys:
            self.tree.heading(k,text=headings[k])
            self.tree.column(k,width=320 if k=='name' else 150,minwidth=70,anchor='w')
        data=self.snapshot or {}
        rows=data.get(key)
        query=self.inv_filter.get().casefold().strip()
        if isinstance(rows,list):
            for row in rows:
                if isinstance(row,dict):
                    values=tuple(text(row.get(k),200) for k in keys)
                    if not query or query in ' '.join(values).casefold():
                        self.tree.insert('', 'end',values=values)
        count=len(self.tree.get_children())
        detail=self.tr('Нажмите «Обновить» для чтения.','Click Refresh to read.') if self.snapshot is None else self.tr('Строк: ','Rows: ')+str(count)
        unavailable=data.get('platform')!='Windows' or any(str(e).startswith(key+':') for e in data.get('errors',[]))
        if self.snapshot is not None and (not isinstance(rows,list) or unavailable):
            detail+=' · '+self.tr('Данные недоступны.','Data unavailable.')
        # Only known statuses from our module, not raw command output.
        notes=[str(x) for x in data.get('notes',[]) if str(x).startswith(key+':')]
        if any('truncated' in note for note in notes):
            detail+=' · '+self.tr('Список ограничен.','List truncated.')
        if any('partial-fields' in note or 'invalid-rows' in note for note in notes):
            detail+=' · '+self.tr('Часть полей недоступна.','Partial fields unavailable.')
        self.inv_details.config(text=detail)

    def request_latency(self):
        try:
            target=latency.validate_target(self.target.get())
        except Exception:
            self.set_status(self.tr('Введите корректный IPv4-адрес разрешённого узла.','Enter a valid authorized IPv4 address.'));return
        if 'latency' in self.busy:return
        self.samples=[];self.render_latency()
        self.stop_event=threading.Event()
        self.set_status(self.tr('Измеряю задержку…','Measuring latency…'))
        self.begin('latency',lambda:latency.monitor_latency(target,count=10,interval=1.0,timeout=1.0,
                    stop_event=self.stop_event,on_sample=lambda value:self.worker_events.put(('latency','sample',value))))

    def stop_latency(self):
        self.stop_event.set()
        self.set_status(self.tr('Останавливаю после текущего измерения…','Stopping after current sample…'))

    def render_latency(self):
        summary=latency.summarize(self.samples)
        self.lat_summary.config(text=self.tr('Ответы: ','Replies: ')+f'{summary.received}/{summary.sent}   •   '+
            self.tr('Потери: ','Loss: ')+number(summary.loss_percent,'%')+'   •   '+
            self.tr('Средняя: ','Average: ')+number(summary.avg_ms,' ms')+'   •   '+
            self.tr('Джиттер: ','Jitter: ')+number(summary.jitter_ms,' ms'))
        self.lat_details.config(text=self.tr('Мин./макс.: ','Min/max: ')+number(summary.min_ms,' ms')+' / '+number(summary.max_ms,' ms')+
            '   •   '+self.tr('Таймауты / недоступно / ошибки: ','Timeouts / unreachable / errors: ')+f'{summary.timeouts}/{summary.unreachable}/{summary.errors}'+
            '   •   '+self.tr('ICMP не измеряет скорость загрузки или доступность приложений.','ICMP does not measure download speed or app availability.'))
        self.draw_chart()

    def draw_chart(self):
        chart=self.chart
        chart.delete('all')
        width=max(chart.winfo_width(),120);height=max(chart.winfo_height(),100)
        x0=50;x1=max(x0+10,width-20);y0=20;y1=max(y0+10,height-32)
        values=[s.latency_ms for s in self.samples if s.status=='ok' and s.latency_ms is not None]
        scale=max([10.0]+values)*1.12
        c=self.colors
        for i in range(5):
            y=y1-(y1-y0)*i/4
            chart.create_line(x0,y,x1,y,fill=c['border'])
            chart.create_text(x0-8,y,text=f'{scale*i/4:.0f}',anchor='e',fill=c['muted'])
        chart.create_text(x0,y1+12,text='ms',fill=c['muted'],anchor='w')
        previous=None
        for i,sample in enumerate(self.samples[:10]):
            x=x0+(x1-x0)*i/9
            if sample.status=='ok' and sample.latency_ms is not None:
                y=y1-(y1-y0)*sample.latency_ms/scale
                if previous:chart.create_line(*previous,x,y,fill=c['accent'],width=2)
                chart.create_oval(x-4,y-4,x+4,y+4,fill=c['accent'],outline='')
                previous=(x,y)
            else:
                previous=None
                chart.create_line(x-4,y1-4,x+4,y1+4,fill=c['danger'],width=2)
                chart.create_line(x-4,y1+4,x+4,y1-4,fill=c['danger'],width=2)

    def request_updates(self):
        self.set_status(self.tr('Проверяю публичные выпуски Network Studio…','Checking public Network Studio releases…'))
        self.begin('updates',updates.fetch_companion_releases)

    def render_updates(self):
        if not self.release_result:
            note=self.tr('Версии ещё не проверялись.','Versions not checked yet.')
        elif self.releases:
            newest=self.releases[0]
            comparison=updates.compare_versions(VERSION,newest['tag'].removeprefix('network-studio-v'))
            note=(self.tr('Доступна более новая версия: ','A newer version is available: ') if comparison<0 else self.tr('Последний опубликованный выпуск: ','Latest published release: '))+newest['tag']
        else:
            note=self.tr('Выпуски Network Studio не найдены.','No Network Studio releases found.')
        self.update_status.config(text=note)
        self.changelog.config(state='normal');self.changelog.delete('1.0','end')
        for release in self.releases[:8]:
            self.changelog.insert('end',text(release.get('tag'))+'  '+text(release.get('published_at'))+'\n'+text(release.get('notes'),2500)+'\n\n')
        self.changelog.config(state='disabled')
        self.file_label.config(text=self._selected_file.name if self._selected_file else self.tr('Файл не выбран','No file selected'))
        self.hash_text.set('')
        self.hash_status.config(text='')
        if self.hash_result:
            self.hash_text.set(self.hash_result.get('sha256',''))
            match=self.hash_result.get('matches')
            note=self.tr('Хэш рассчитан.','Hash calculated.') if match is None else (self.tr('Хэш совпадает.','Checksum matches.') if match else self.tr('Хэш НЕ совпадает.','Checksum DOES NOT match.'))
            self.hash_status.config(text=note)

    def choose_file(self):
        path=filedialog.askopenfilename(parent=self.root)
        if path:
            self._selected_file=pathlib.Path(path);self.hash_result=None;self.render_updates();self.refresh_buttons()

    def request_hash(self):
        if self._selected_file is None:return
        selected=self._selected_file
        value=self.expected.get().strip()
        if value:
            try: value=updates.normalize_checksum(value)
            except Exception:self.set_status(self.tr('Введите 64 шестнадцатеричных символа.','Enter 64 hexadecimal characters.'));return
        self.hash_result=None;self.render_updates()
        self.set_status(self.tr('Читаю выбранный файл…','Reading selected file…'))
        self.begin('hash',lambda: updates.verify_checksum(selected,value) if value else {'sha256':updates.hash_file(selected),'matches':None})

    def save_ui_prefs(self):
        try:
            p=preferences.Preferences(language=self.language.get(),theme=self.theme.get())
            preferences.save_preferences(p,self.settings_path)
            self.prefs=p;self.build()
            self.set_status(self.tr('Настройки сохранены.','Preferences saved.'))
        except Exception:
            self.set_status(self.tr('Не удалось сохранить настройки.','Could not save preferences.'))

    def export_prefs(self):
        path=filedialog.asksaveasfilename(parent=self.root,defaultextension='.json',initialfile='NetworkStudio-settings.json',filetypes=[('JSON','*.json')])
        if not path:return
        try:
            overwrite=pathlib.Path(path).exists()
            if overwrite and not messagebox.askyesno('Network Studio',self.tr('Перезаписать выбранный файл?','Overwrite the selected file?'),parent=self.root):return
            preferences.export_preferences(self.prefs,path,overwrite=overwrite)
            self.set_status(self.tr('Копия сохранена.','Backup saved.'))
        except Exception:self.set_status(self.tr('Экспорт не выполнен.','Export failed.'))

    def import_prefs(self):
        path=filedialog.askopenfilename(parent=self.root,filetypes=[('JSON','*.json')])
        if not path:return
        try:
            p=preferences.preview_import(path)
            if not messagebox.askyesno('Network Studio',self.tr('Применить только настройки интерфейса?','Apply UI preferences only?')+f'\n{p.language} / {p.theme}',parent=self.root):return
            preferences.apply_import(p,confirmed=True,path=self.settings_path)
            self.prefs=p;self.build();self.set_status(self.tr('Настройки восстановлены.','Preferences restored.'))
        except Exception:self.set_status(self.tr('Импорт не выполнен. Текущие настройки сохранены.','Import failed. Existing preferences retained.'))


def self_test():
    import hashlib
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        path=pathlib.Path(td)
        sample=path/'test.txt';sample.write_bytes(b'Network Studio')
        assert updates.hash_file(sample)==hashlib.sha256(b'Network Studio').hexdigest()
        prefs=preferences.Preferences(language='en',theme='light')
        settings=path/'settings.json';preferences.save_preferences(prefs,settings)
        assert preferences.load_preferences(settings)[0]==prefs
        assert latency.summarize([]).sent==0
        # The test performs no network requests and changes no system configuration.
    return 0


def smoke_ui():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root=tk.Tk()
        app=Studio(root,test_mode=True,settings_path=pathlib.Path(td)/'settings.json')
        root.update_idletasks()
        app.snapshot={'platform':'Windows fixture','processes':[{'name':'Fixture','pid':1}],
                      'services':[],'drivers':[],'adapters':[{'name':'Fixture adapter','status':'Up','link_speed':'1 Gbps'}],'notes':[]}
        app.render_snapshot()
        assert app.metric_labels['adapters'].cget('text')=='1'
        assert len(app.tree.get_children())==1
        for idx in range(5):
            app.tabs.select(idx);root.update_idletasks()
        app.prefs=preferences.Preferences(language='en',theme='light');app.build();root.update_idletasks()
        assert 'Overview' in app.tabs.tab(0,'text')
        app.close()
    return 0


def main():
    parser=argparse.ArgumentParser(description='MIL1N Network Studio')
    parser.add_argument('--self-test',action='store_true')
    parser.add_argument('--smoke-ui',action='store_true')
    args=parser.parse_args()
    if args.self_test:return self_test()
    if args.smoke_ui:return smoke_ui()
    root=tk.Tk()
    Studio(root)
    root.mainloop()
    return 0
