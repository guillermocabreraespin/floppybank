"""Ventana del programa. Tkinter porque viene con Python y funciona también en Windows XP."""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .bank import DAMAGED, EMPTY, MAX_SLOTS, USED, Bank, ImageDisk
from .device import PhysicalDisk, is_admin, list_devices, relaunch_as_admin
from .fat12 import ATTR_ARCHIVE, BY_SIZE, GEOMETRIES, FatError, Node, Volume, dos_time
from .repair import check_image

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.expanduser("~"), "FloppyBank")
IMAGE_TYPES = [("Disquetes", "*.dsk *.img *.ima *.flp *.vfd *.bin"), ("Todos los ficheros", "*")]
STATE_COLORS = {USED: "#0b5cad", EMPTY: "#555555", DAMAGED: "#c0271f", "sin formato": "#999999"}
UP = ".. (subir)"


def human(n):
    if n < 1024:
        return "%d B" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%.2f MB" % (n / 1048576.0)


def safe_name(name):
    """Nombre válido en el PC: un disco dañado no debe poder escribir fuera de la carpeta."""
    clean = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).strip(" .")
    return clean or "sin_nombre"


def node_from_disk(path):
    stamp = dos_time(os.path.getmtime(path))
    name = os.path.basename(path.rstrip("/\\"))
    if os.path.isdir(path):
        return Node(name, attr=0x10, stamp=stamp, children=[node_from_disk(os.path.join(path, n)) for n in sorted(os.listdir(path))])
    with open(path, "rb") as f:
        return Node(name, f.read(), ATTR_ARCHIVE, stamp)


def write_node_to_disk(vol, entry, directory):
    target = os.path.join(directory, safe_name(entry.name))
    if entry.is_dir:
        if not os.path.isdir(target):
            os.makedirs(target)
        count = 0
        for child in vol.entries(entry.path):
            count += write_node_to_disk(vol, child, target)
        return count
    with open(target, "wb") as f:
        f.write(vol.read_file(entry))
    return 1


class App(tk.Tk):
    def __init__(self):
        tk.Tk.__init__(self)
        self.title("FloppyBank")
        self.geometry("1040x640")
        self.minsize(820, 500)
        self.disk = None
        self.bank = None
        self.slots = []
        self.current_slot = None
        self.folder = ""
        self.clipboard = None
        self.devices = []
        self.jobs = queue.Queue()
        self.busy = False
        self._set_icon()
        self._style()
        self._build()
        self.after(100, self._poll_jobs)
        # La ventana sale antes de abrir el USB: el sistema puede pedir la contraseña.
        self.after(150, self.refresh_devices)
        self.after(3000, self._auto_refresh)
        self.protocol("WM_DELETE_WINDOW", self._quit)

    # --- Construcción ------------------------------------------------------

    def _set_icon(self):
        try:
            if sys.platform == "win32":
                self.iconbitmap(default=os.path.join(HERE, "assets", "logo.ico"))
            self.logo = tk.PhotoImage(file=os.path.join(HERE, "assets", "logo32.png"))
            self.icon_big = tk.PhotoImage(file=os.path.join(HERE, "assets", "logo64.png"))
            self.iconphoto(True, self.icon_big, self.logo)
        except tk.TclError:
            self.logo = None

    def _style(self):
        style = ttk.Style(self)
        if sys.platform != "win32" and "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Treeview", rowheight=22)
        style.configure("Title.TLabel", font=("TkDefaultFont", 11, "bold"))

    def _build(self):
        top = ttk.Frame(self, padding=(8, 8, 8, 4))
        top.pack(fill="x")
        if self.logo:
            ttk.Label(top, image=self.logo).pack(side="left", padx=(0, 6))
        ttk.Label(top, text="USB:").pack(side="left")
        self.device_var = tk.StringVar()
        self.device_box = ttk.Combobox(top, textvariable=self.device_var, state="readonly", width=48)
        self.device_box.pack(side="left", padx=4)
        self.device_box.bind("<<ComboboxSelected>>", lambda e: self.open_selected())
        ttk.Button(top, text="Abrir copia…", command=self.open_image).pack(side="left", padx=2)
        ttk.Button(top, text="Reparar USB", command=self.repair_usb).pack(side="right", padx=2)
        ttk.Button(top, text="Formatear USB", command=self.format_usb).pack(side="right", padx=2)

        panes = ttk.PanedWindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8, pady=4)

        left = ttk.Frame(panes)
        ttk.Label(left, text="Disquetes", style="Title.TLabel").pack(anchor="w")
        self.slot_tree = ttk.Treeview(left, columns=("pos", "name", "files", "state"), show="headings", selectmode="browse")
        for col, text, width in (("pos", "Pos.", 44), ("name", "Nombre", 110), ("files", "Ficheros", 72), ("state", "Estado", 84)):
            self.slot_tree.heading(col, text=text)
            self.slot_tree.column(col, width=width, stretch=col == "name", anchor="w")
        for state, color in STATE_COLORS.items():
            self.slot_tree.tag_configure(state, foreground=color)
        scroll = ttk.Scrollbar(left, command=self.slot_tree.yview)
        self.slot_tree.configure(yscrollcommand=scroll.set)
        self.slot_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.slot_tree.bind("<<TreeviewSelect>>", lambda e: self._slot_selected())
        panes.add(left, weight=1)

        right = ttk.Frame(panes, padding=(8, 0, 0, 0))
        self.where = ttk.Label(right, text="Elija un USB", style="Title.TLabel")
        self.where.pack(anchor="w")
        bar = ttk.Frame(right)
        bar.pack(fill="x", pady=4)
        for text, fn in (
            ("Añadir ficheros…", self.add_files), ("Añadir carpeta…", self.add_folder), ("Sacar al PC…", self.extract),
            ("Nueva carpeta", self.new_folder),
        ):
            ttk.Button(bar, text=text, command=fn).pack(side="left", padx=(0, 3))
        bar2 = ttk.Frame(right)
        bar2.pack(fill="x", pady=(0, 4))
        for text, fn in (
            ("Copiar", self.copy), ("Cortar", self.cut), ("Pegar", self.paste),
            ("Renombrar…", self.rename), ("Borrar", self.delete),
        ):
            ttk.Button(bar2, text=text, command=fn).pack(side="left", padx=(0, 3))
        frame = ttk.Frame(right)
        frame.pack(fill="both", expand=True)
        self.file_tree = ttk.Treeview(frame, columns=("size", "date"), selectmode="extended")
        self.file_tree.heading("#0", text="Nombre")
        self.file_tree.heading("size", text="Tamaño")
        self.file_tree.heading("date", text="Fecha")
        self.file_tree.column("#0", width=240)
        self.file_tree.column("size", width=90, anchor="e", stretch=False)
        self.file_tree.column("date", width=130, stretch=False)
        fscroll = ttk.Scrollbar(frame, command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=fscroll.set)
        self.file_tree.pack(side="left", fill="both", expand=True)
        fscroll.pack(side="left", fill="y")
        self.file_tree.bind("<Double-1>", lambda e: self._open_row())
        self.file_tree.bind("<Return>", lambda e: self._open_row())
        self.file_tree.bind("<Delete>", lambda e: self.delete())
        for seq, fn in (("<Control-c>", self.copy), ("<Control-x>", self.cut), ("<Control-v>", self.paste)):
            self.file_tree.bind(seq, lambda e, f=fn: f())
        bar3 = ttk.Frame(right)
        bar3.pack(fill="x", pady=(4, 0))
        ttk.Label(bar3, text="Este disquete:").pack(side="left", padx=(0, 4))
        for text, fn in (
            ("Exportar imagen…", self.export_image), ("Importar imagen…", self.import_image),
            ("Reparar", self.repair_slot), ("Formatear…", self.format_slot),
        ):
            ttk.Button(bar3, text=text, command=fn).pack(side="left", padx=(0, 3))
        panes.add(right, weight=3)

        bottom = ttk.Frame(self, padding=(8, 2, 8, 6))
        bottom.pack(fill="x")
        self.status = ttk.Label(bottom, text="Listo")
        self.status.pack(side="left")
        self.progress = ttk.Progressbar(bottom, length=220, maximum=1000)

    # --- Trabajos en segundo plano ------------------------------------------

    def run_job(self, title, work, done):
        """``work(progreso, cancelado)`` se ejecuta en un hilo; ``done(resultado)`` en la ventana."""
        if self.busy:
            messagebox.showinfo("FloppyBank", "Espere a que termine la operación en curso.")
            return
        self.busy = True
        self.status.configure(text=title)
        self.progress.configure(value=0)
        self.progress.pack(side="right")

        def progress(a, b):
            self.jobs.put(("progress", a, b))

        def runner():
            try:
                result = work(progress, lambda: False)
            except Exception as exc:  # El error se muestra al usuario.
                self.jobs.put(("error", exc, done))
            else:
                self.jobs.put(("done", result, done))

        thread = threading.Thread(target=runner)
        thread.daemon = True
        thread.start()

    def _poll_jobs(self):
        try:
            while True:
                item = self.jobs.get_nowait()
                if item[0] == "progress":
                    self.progress.configure(value=1000.0 * item[1] / max(item[2], 1))
                else:
                    self.busy = False
                    self.progress.pack_forget()
                    self.status.configure(text="Listo")
                    if item[0] == "error":
                        self.fail(item[1])
                    elif item[2]:
                        try:
                            item[2](item[1])
                        except Exception as exc:  # Un fallo aquí no debe dejar la ventana bloqueada.
                            self.fail(exc)
        except queue.Empty:
            pass
        finally:
            self.after(100, self._poll_jobs)

    def fail(self, exc):
        messagebox.showerror("FloppyBank", str(exc))
        self.log("ERROR: %s" % exc)

    def guarded(self, fn, *args):
        try:
            return fn(*args)
        except (FatError, OSError) as exc:
            self.fail(exc)
            return None

    def log(self, text):
        try:
            if not os.path.isdir(DATA_DIR):
                os.makedirs(DATA_DIR)
            with open(os.path.join(DATA_DIR, "registro.txt"), "a", encoding="utf-8") as f:
                f.write("%s  %s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), self.disk.name if self.disk else "-", text))
        except OSError:
            pass

    # --- USB -----------------------------------------------------------------

    def _auto_refresh(self):
        if not self.busy:
            self.refresh_devices()
        self.after(3000, self._auto_refresh)

    def refresh_devices(self):
        try:
            devices = list_devices()
        except Exception:  # Consulta periódica: un fallo pasajero no debe molestar.
            return
        before = [d.path + str(d.size) for d in self.devices]
        if before == [d.path + str(d.size) for d in devices]:
            self.devices = devices
            return
        self.devices = devices
        self.device_box["values"] = [d.display for d in devices]
        if self.disk is not None and self.disk.is_physical:
            if self.disk.device.path not in [d.path for d in devices]:
                self.close_disk()
                self.status.configure(text="El USB se ha desconectado")
                self.device_var.set("")
        if self.disk is None and len(devices) >= 1 and not self.device_var.get():
            self.device_box.current(0)
            self.open_selected()

    def close_disk(self):
        if self.disk is not None:
            self.disk.close()
        self.disk = self.bank = None
        self.slots = []
        self.current_slot = None
        self.slot_tree.delete(*self.slot_tree.get_children())
        self.file_tree.delete(*self.file_tree.get_children())
        self.where.configure(text="Elija un USB")

    def open_selected(self):
        index = self.device_box.current()
        if index < 0 or index >= len(self.devices):
            return
        device = self.devices[index]
        self.close_disk()
        try:
            disk = PhysicalDisk(device)
        except Exception as exc:
            self.fail(exc)
            self.device_var.set("")
            return
        self._use_disk(disk)

    def open_image(self):
        path = filedialog.askopenfilename(title="Copia del USB o disquete", filetypes=[("Imágenes", "*.img *.bin *.raw"), ("Todos los ficheros", "*")])
        if not path:
            return
        self.close_disk()
        self.device_var.set("")
        try:
            disk = ImageDisk(path)
        except OSError as exc:
            self.fail(exc)
            return
        self._use_disk(disk)

    def _use_disk(self, disk):
        self.disk = disk
        folder = safe_name(disk.serial or disk.name)
        self.bank = Bank(disk, os.path.join(DATA_DIR, "copias", folder))
        self.reload_slots()

    def reload_slots(self, select=None):
        bank = self.bank
        if bank is None:
            return
        self.run_job("Leyendo los disquetes…", lambda p, c: bank.list_slots(p, c), lambda slots: self._show_slots(slots, select))

    def _show_slots(self, slots, select=None):
        self.slots = slots
        self.slot_tree.delete(*self.slot_tree.get_children())
        for s in slots:
            self.slot_tree.insert("", "end", iid=str(s.index), values=("%02d" % s.index, s.label, s.files or "", s.state), tags=(s.state,))
        if not slots:
            self.where.configure(text="Este USB no está preparado: pulse «Formatear USB»")
            self.file_tree.delete(*self.file_tree.get_children())
            return
        bad = sum(1 for s in slots if s.state == DAMAGED)
        used = sum(1 for s in slots if s.state == USED)
        self.status.configure(text="%d disquetes con datos de %d%s" % (used, len(slots), ", %d dañados" % bad if bad else ""))
        target = select if select is not None else (self.current_slot if self.current_slot is not None else slots[0].index)
        if target < len(slots):
            self.slot_tree.selection_set(str(target))
            self.slot_tree.see(str(target))

    def _slot_selected(self):
        selection = self.slot_tree.selection()
        if not selection:
            return
        slot = int(selection[0])
        if slot != self.current_slot:
            self.folder = ""
        self.current_slot = slot
        self.show_files()

    # --- Ficheros ------------------------------------------------------------

    def show_files(self):
        self.file_tree.delete(*self.file_tree.get_children())
        if self.current_slot is None or self.bank is None:
            return
        info = self.slots[self.current_slot] if self.current_slot < len(self.slots) else None
        try:
            vol = self.bank.volume(self.current_slot)
            items = vol.entries(self.folder)
        except (FatError, OSError) as exc:
            self.where.configure(text="Disquete %02d: %s" % (self.current_slot, exc))
            return
        name = " — " + info.label if info and info.label else ""
        where = "/" + self.folder if self.folder else ""
        free = human(vol.free_bytes)
        self.where.configure(text="Disquete %02d%s  %s   (libres %s)" % (self.current_slot, name, where, free))
        if self.folder:
            self.file_tree.insert("", "end", iid="..", text=UP)
        for e in sorted(items, key=lambda x: (not x.is_dir, x.name.upper())):
            text = ("[%s]" % e.name) if e.is_dir else e.name
            self.file_tree.insert("", "end", iid=e.name, text=text, values=("" if e.is_dir else human(e.size), e.stamp))

    def _open_row(self):
        selected = self.file_tree.selection()
        if not selected:
            return
        if selected[0] == "..":
            self.folder = self.folder.rpartition("/")[0]
            self.show_files()
            return
        try:
            entry = self.bank.volume(self.current_slot).find(self._path(selected[0]))
        except FatError as exc:
            self.fail(exc)
            return
        if entry.is_dir:
            self.folder = entry.path
            self.show_files()

    def _path(self, name):
        return self.folder + "/" + name if self.folder else name

    def _selected_names(self):
        return [i for i in self.file_tree.selection() if i != ".."]

    def _editable_volume(self, slot=None):
        """Abre un disquete para modificarlo. Si está dañado, antes hay que repararlo."""
        slot = self.current_slot if slot is None else slot
        if self.bank is None or slot is None:
            raise FatError("Elija primero un disquete")
        data = self.bank.read_slot(slot)
        report = check_image(data)
        serious = [t for t in list(report.fixed) + list(report.problems) if "marca de volumen" not in t and "Windows" not in t and "INFO" not in t]
        if serious:
            raise FatError("El disquete %02d tiene daños. Púlse «Reparar» antes de modificarlo:\n\n%s" % (slot, "\n".join(serious[:5])))
        return Volume(data)

    def _commit(self, slot, vol, text):
        self.bank.save_volume(slot, vol)
        self.log("Disquete %02d: %s" % (slot, text))
        self.slots[slot] = self.bank.info(slot) if slot < len(self.slots) else None
        s = self.slots[slot]
        self.slot_tree.item(str(slot), values=("%02d" % s.index, s.label, s.files or "", s.state), tags=(s.state,))
        if slot == self.current_slot:
            self.show_files()

    def add_files(self):
        paths = filedialog.askopenfilenames(title="Ficheros para añadir")
        if paths:
            self.guarded(self._add_paths, list(paths))

    def add_folder(self):
        path = filedialog.askdirectory(title="Carpeta para añadir")
        if path:
            self.guarded(self._add_paths, [path])

    def _add_paths(self, paths):
        vol = self._editable_volume()
        renamed = []
        for path in paths:
            node = node_from_disk(path)
            overwrite = False
            if vol.exists(self._path(node.name)) and not node.is_dir:
                if not messagebox.askyesno("Ya existe", "¿Sustituir %s?" % node.name):
                    continue
                overwrite = True
            stored = vol.put_node(self.folder, node, overwrite)
            if stored.upper() != node.name.upper():
                renamed.append("%s → %s" % (node.name, stored))
        self._commit(self.current_slot, vol, "añadidos %s" % ", ".join(os.path.basename(p) for p in paths))
        if renamed:
            messagebox.showinfo("Nombres cortos", "El disquete solo admite nombres de 8 letras:\n\n" + "\n".join(renamed))

    def extract(self):
        names = self._selected_names()
        if not names:
            messagebox.showinfo("Sacar al PC", "Seleccione los ficheros")
            return
        directory = filedialog.askdirectory(title="Carpeta de destino")
        if directory:
            self.guarded(self._extract, names, directory)

    def _extract(self, names, directory):
        vol = self.bank.volume(self.current_slot)
        count = 0
        for n in names:
            count += write_node_to_disk(vol, vol.find(self._path(n)), directory)
        self.status.configure(text="%d ficheros copiados a %s" % (count, directory))

    def new_folder(self):
        name = ask_text(self, "Nueva carpeta", "Nombre (hasta 8 letras):")
        if name:
            self.guarded(self._new_folder, name)

    def _new_folder(self, name):
        vol = self._editable_volume()
        vol.mkdir(self.folder, name)
        self._commit(self.current_slot, vol, "carpeta %s" % name)

    def copy(self):
        self._to_clipboard(False)

    def cut(self):
        self._to_clipboard(True)

    def _to_clipboard(self, cut):
        names = self._selected_names()
        if not names:
            messagebox.showinfo("Copiar", "Seleccione los ficheros")
            return
        self.clipboard = {"slot": self.current_slot, "folder": self.folder, "names": names, "cut": cut}
        verb = "cortados" if cut else "copiados"
        self.status.configure(text="%d elementos %s del disquete %02d. Elija destino y pulse Pegar." % (len(names), verb, self.current_slot))

    def paste(self):
        if not self.clipboard:
            messagebox.showinfo("Pegar", "Primero use Copiar o Cortar")
            return
        self.guarded(self._paste)

    def _paste(self):
        clip = self.clipboard
        dst_slot = self.current_slot
        src_paths = [clip["folder"] + "/" + n if clip["folder"] else n for n in clip["names"]]
        dst = self._editable_volume(dst_slot)
        if clip["slot"] == dst_slot:
            if clip["cut"]:
                for p in src_paths:
                    dst.move(p, self.folder)
                self._commit(dst_slot, dst, "movidos %s" % ", ".join(clip["names"]))
                self.clipboard = None
                return
            nodes = [dst.get_node(p) for p in src_paths]
        else:
            src = self._editable_volume(clip["slot"]) if clip["cut"] else self.bank.volume(clip["slot"])
            nodes = [src.get_node(p) for p in src_paths]
        for node in nodes:
            overwrite = False
            if dst.exists(self._path(node.name)):
                if clip["slot"] == dst_slot and clip["folder"] == self.folder:
                    raise FatError("%s ya está en esta carpeta" % node.name)
                if not messagebox.askyesno("Ya existe", "¿Sustituir %s en el disquete %02d?" % (node.name, dst_slot)):
                    continue
                overwrite = True
            dst.put_node(self.folder, node, overwrite)
        # Primero se escribe el destino; el original solo se borra si eso ha ido bien.
        self._commit(dst_slot, dst, "pegados %s" % ", ".join(n.name for n in nodes))
        if clip["cut"]:
            for p in src_paths:
                src.delete(p)
            self._commit(clip["slot"], src, "movidos al disquete %02d: %s" % (dst_slot, ", ".join(clip["names"])))
            self.clipboard = None

    def rename(self):
        names = self._selected_names()
        if len(names) != 1:
            messagebox.showinfo("Renombrar", "Seleccione un solo fichero")
            return
        new = ask_text(self, "Renombrar", "Nuevo nombre (8 letras y 3 de extensión):", names[0])
        if new and new != names[0]:
            self.guarded(self._rename, names[0], new)

    def _rename(self, old, new):
        vol = self._editable_volume()
        vol.rename(self._path(old), new)
        self._commit(self.current_slot, vol, "renombrado %s a %s" % (old, new))

    def delete(self):
        names = self._selected_names()
        if not names:
            return
        if messagebox.askyesno("Borrar", "¿Borrar del disquete %02d?\n\n%s" % (self.current_slot, "\n".join(names[:12]))):
            self.guarded(self._delete, names)

    def _delete(self, names):
        vol = self._editable_volume()
        for n in names:
            vol.delete(self._path(n))
        self._commit(self.current_slot, vol, "borrados %s" % ", ".join(names))

    # --- Imágenes y disquete completo -------------------------------------------

    def export_image(self):
        if self.current_slot is None:
            return
        path = filedialog.asksaveasfilename(
            title="Exportar imagen", initialfile="disquete%02d.img" % self.current_slot, defaultextension=".img", filetypes=IMAGE_TYPES
        )
        if path:
            self.guarded(self._export, path)

    def _export(self, path):
        data = self.bank.read_slot(self.current_slot)
        with open(path, "wb") as f:
            f.write(data)
        self.status.configure(text="Exportado: %s" % path)

    def import_image(self):
        if self.current_slot is None:
            return
        path = filedialog.askopenfilename(title="Importar imagen", filetypes=IMAGE_TYPES)
        if path:
            self.guarded(self._import, path)

    def _import(self, path):
        with open(path, "rb") as f:
            data = f.read()
        try:
            vol = Volume(data)
        except FatError:
            raise FatError("%s no es una imagen de disquete compatible" % os.path.basename(path))
        expected = vol.total * 512
        if len(data) < expected:
            raise FatError("La imagen está incompleta: tiene %s y debería tener %s" % (human(len(data)), human(expected)))
        if expected not in BY_SIZE and not messagebox.askyesno("Formato", "El emulador original no usa este tamaño (%s). ¿Continuar?" % human(expected)):
            return
        info = self.slots[self.current_slot]
        if info.state not in (EMPTY, "sin formato") and not messagebox.askyesno(
            "Sustituir", "El disquete %02d tiene %d ficheros. ¿Sustituirlo por %s?" % (self.current_slot, info.files, os.path.basename(path))
        ):
            return
        self.bank.write_image(self.current_slot, data[:expected])
        self.log("Disquete %02d: importado %s" % (self.current_slot, path))
        self.reload_slots(self.current_slot)

    def repair_slot(self):
        if self.current_slot is None:
            return
        self.guarded(self._repair_slot)

    def _repair_slot(self):
        slot = self.current_slot
        report = self.bank.repair_slot(slot)
        lines = list(report.fixed) + ["SIN RESOLVER: " + p for p in report.problems]
        self.log("Disquete %02d reparado: %s" % (slot, "; ".join(lines)))
        messagebox.showinfo("Reparar", "\n".join(lines) if lines else "El disquete %02d no necesita reparación." % slot)
        self.reload_slots(slot)

    def format_slot(self):
        if self.current_slot is None:
            return
        info = self.slots[self.current_slot]
        extra = "\n\nSe borrarán sus %d ficheros." % info.files if info.files else ""
        if messagebox.askyesno("Formatear", "¿Formatear el disquete %02d?%s" % (self.current_slot, extra)):
            self.guarded(self._format_slot)

    def _format_slot(self):
        slot = self.current_slot
        self.bank.format_slot(slot)
        self.log("Disquete %02d: formateado" % slot)
        self.reload_slots(slot)

    # --- USB completo ------------------------------------------------------------

    def format_usb(self):
        if self.bank is None:
            messagebox.showinfo("Formatear", "Conecte un USB")
            return
        FormatDialog(self)

    def start_format(self, count, geometry, quick, backup):
        bank = self.bank
        name = "antes-de-formatear-%s.img" % time.strftime("%Y%m%d-%H%M%S")
        directory = bank.backup_dir

        def work(progress, cancelled):
            saved = None
            if backup:
                if not os.path.isdir(directory):
                    os.makedirs(directory)
                saved = bank.backup_region(os.path.join(directory, name), progress=progress)
            if hasattr(bank.disk, "prepare_write"):
                bank.disk.prepare_write()
            done = bank.format_all(count, geometry, quick, progress, cancelled)
            return done, saved

        def finished(result):
            self.log("USB formateado: %d disquetes" % result[0])
            text = "USB preparado con %d disquetes." % result[0]
            if result[1]:
                text += "\n\nCopia de lo que había: %s" % result[1]
            messagebox.showinfo("Formatear", text)
            self.current_slot = None
            self.reload_slots(0)

        self.run_job("Formateando…", work, finished)

    def repair_usb(self):
        if self.bank is None:
            messagebox.showinfo("Reparar", "Conecte un USB")
            return
        bank = self.bank
        self.run_job(
            "Comprobando todos los disquetes…",
            lambda p, c: (bank.structure_problems(), bank.plan_repair(p, c)),
            lambda r: RepairDialog(self, r[0], r[1]),
        )

    def start_repair(self, slots):
        bank = self.bank

        def work(progress, cancelled):
            results = {}
            if slots and hasattr(bank.disk, "prepare_write"):
                bank.disk.prepare_write()
            for i, slot in enumerate(slots):
                results[slot] = bank.repair_slot(slot)
                progress(i + 1, len(slots))
            return results, bank.repair_structure()

        def finished(result):
            lines = list(result[1])
            for slot in sorted(result[0]):
                report = result[0][slot]
                lines.append("Disquete %02d: %d arreglos%s" % (slot, len(report.fixed), ", SIN RESOLVER: " + "; ".join(report.problems) if report.problems else ""))
                for path in report.lost_data:
                    lines.append("    %s puede estar incompleto: compárelo con su copia" % path)
            self.log("Reparación: " + "; ".join(lines))
            messagebox.showinfo("Reparar USB", "\n".join(lines[:30]) if lines else "No había nada que reparar.")
            self.reload_slots(self.current_slot)

        self.run_job("Reparando…", work, finished)

    def _quit(self):
        if self.busy and not messagebox.askyesno("Salir", "Hay una operación en curso. Salir puede dejar el USB a medias. ¿Salir?"):
            return
        if self.disk is not None:
            self.disk.close()
        self.destroy()


def ask_text(parent, title, prompt, initial=""):
    dlg = tk.Toplevel(parent)
    dlg.title(title)
    dlg.transient(parent)
    dlg.resizable(False, False)
    result = []
    frame = ttk.Frame(dlg, padding=12)
    frame.pack()
    ttk.Label(frame, text=prompt).pack(anchor="w")
    var = tk.StringVar(value=initial)
    entry = ttk.Entry(frame, textvariable=var, width=30)
    entry.pack(pady=6)
    entry.focus_set()

    def accept(_event=None):
        result.append(var.get().strip())
        dlg.destroy()

    row = ttk.Frame(frame)
    row.pack(anchor="e")
    ttk.Button(row, text="Aceptar", command=accept).pack(side="left", padx=2)
    ttk.Button(row, text="Cancelar", command=dlg.destroy).pack(side="left")
    entry.bind("<Return>", accept)
    dlg.grab_set()
    parent.wait_window(dlg)
    return result[0] if result else ""


class FormatDialog(tk.Toplevel):
    """Preparar un USB para el emulador. Exige escribir BORRAR si es un USB real."""

    def __init__(self, app):
        tk.Toplevel.__init__(self, app)
        self.app = app
        self.title("Formatear USB para el emulador")
        self.transient(app)
        self.resizable(False, False)
        frame = ttk.Frame(self, padding=14)
        frame.pack()
        capacity = min(app.bank.capacity, MAX_SLOTS)
        ttk.Label(frame, text=app.disk.name, style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(
            frame, foreground="#c0271f", wraplength=430, justify="left",
            text="Se borrará lo que haya en estas posiciones. Si el USB se usa como memoria normal, sus ficheros dejarán de verse.",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 10))
        ttk.Label(frame, text="Disquetes:").grid(row=2, column=0, sticky="w")
        self.count = tk.StringVar(value=str(capacity))
        ttk.Spinbox(frame, from_=1, to=capacity, textvariable=self.count, width=6).grid(row=2, column=1, sticky="w") if hasattr(ttk, "Spinbox") else tk.Spinbox(
            frame, from_=1, to=capacity, textvariable=self.count, width=6
        ).grid(row=2, column=1, sticky="w")
        ttk.Label(frame, text="Formato:").grid(row=3, column=0, sticky="w", pady=4)
        self.geo = ttk.Combobox(frame, state="readonly", width=12, values=[g.name for g in GEOMETRIES])
        self.geo.current(0)
        self.geo.grid(row=3, column=1, sticky="w")
        self.quick = tk.IntVar(value=0)
        ttk.Checkbutton(frame, text="Rápido (no limpia los datos antiguos)", variable=self.quick).grid(row=4, column=0, columnspan=2, sticky="w")
        self.backup = tk.IntVar(value=1)
        ttk.Checkbutton(frame, text="Guardar antes una copia de lo que se va a borrar", variable=self.backup).grid(row=5, column=0, columnspan=2, sticky="w")
        self.confirm = tk.StringVar()
        row = 6
        self.need_confirm = app.disk.is_physical
        if self.need_confirm:
            ttk.Label(frame, text="Escriba BORRAR para confirmar:").grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 2))
            ttk.Entry(frame, textvariable=self.confirm, width=20).grid(row=row + 1, column=0, columnspan=2, sticky="w")
            row += 2
        buttons = ttk.Frame(frame)
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Formatear", command=self._go).pack(side="left", padx=3)
        ttk.Button(buttons, text="Cancelar", command=self.destroy).pack(side="left")
        self.grab_set()

    def _go(self):
        try:
            count = int(self.count.get())
        except ValueError:
            messagebox.showerror("Formatear", "Número de disquetes no válido", parent=self)
            return
        if not 1 <= count <= min(self.app.bank.capacity, MAX_SLOTS):
            messagebox.showerror("Formatear", "El número de disquetes debe estar entre 1 y %d" % min(self.app.bank.capacity, MAX_SLOTS), parent=self)
            return
        if self.need_confirm and self.confirm.get().strip().upper() != "BORRAR":
            messagebox.showerror("Formatear", "Escriba BORRAR para confirmar", parent=self)
            return
        geometry = GEOMETRIES[self.geo.current()].key
        quick, backup = bool(self.quick.get()), bool(self.backup.get())
        self.destroy()
        self.app.start_format(count, geometry, quick, backup)


class RepairDialog(tk.Toplevel):
    """Lista lo encontrado y deja elegir si se repara."""

    def __init__(self, app, structure, reports):
        tk.Toplevel.__init__(self, app)
        self.app = app
        self.reports = reports
        self.title("Reparar USB")
        self.geometry("620x420")
        self.transient(app)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        if not structure and not reports:
            ttk.Label(frame, text="No se ha encontrado ningún daño.", style="Title.TLabel").pack(anchor="w")
            ttk.Button(frame, text="Cerrar", command=self.destroy).pack(anchor="e", side="bottom")
            return
        text = tk.Text(frame, wrap="word", height=16)
        text.pack(fill="both", expand=True)
        for s in structure:
            text.insert("end", "USB: %s\n" % s)
        for slot in sorted(reports):
            report = reports[slot]
            text.insert("end", "\nDisquete %02d\n" % slot)
            for line in report.fixed:
                text.insert("end", "  · %s\n" % line)
            for line in report.problems:
                text.insert("end", "  ✗ %s (no se puede arreglar sin una copia)\n" % line)
        text.configure(state="disabled")
        ttk.Label(frame, wraplength=590, text="Antes de cambiar cada disquete se guarda una copia en %s" % app.bank.backup_dir).pack(anchor="w", pady=6)
        row = ttk.Frame(frame)
        row.pack(anchor="e")
        ttk.Button(row, text="Reparar", command=self._go).pack(side="left", padx=3)
        ttk.Button(row, text="Cancelar", command=self.destroy).pack(side="left")
        self.grab_set()

    def _go(self):
        slots = sorted(s for s, r in self.reports.items() if r.fixed)
        self.destroy()
        self.app.start_repair(slots)


def main():
    if sys.platform == "win32" and not is_admin():
        if relaunch_as_admin():
            return 0
    App().mainloop()
    return 0


__all__ = ["App", "main", "__version__"]
