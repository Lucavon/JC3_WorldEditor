"""Selection window: tick mods, drag to order (bottom wins), Merge / Install / Rollback (docs/modmerge.md "Window")."""
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import core, install
from .core import MergeError

ON, OFF = "☑", "☐"


class App:
    def __init__(self, root, layout, vanilla_factory):
        self.tk, self.lay, self.vf = root, layout, vanilla_factory
        self.q = queue.Queue()
        self.busy = False
        root.title("JC3 mod merger")
        root.geometry("900x620")
        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text="Profile:").pack(side="left")
        self.prof = tk.StringVar()
        self.cb = ttk.Combobox(top, textvariable=self.prof, width=24, state="readonly")
        self.cb.pack(side="left", padx=4)
        self.cb.bind("<<ComboboxSelected>>", lambda e: self.load_profile())
        ttk.Button(top, text="New...", command=self.new_profile).pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="left", padx=4)
        ttk.Label(top, text="dropzone: " + layout.dropzone, foreground="#666").pack(side="right")

        mid = ttk.Frame(root, padding=(6, 0))
        mid.pack(fill="both", expand=True)
        ttk.Label(mid, text="Tick mods to use; drag rows to order them. Later (lower) mods win conflicts.").pack(anchor="w")
        self.tv = ttk.Treeview(mid, columns=("use", "kind", "files", "version", "title"), show="tree headings", height=10)
        for c, w, t in (("#0", 200, "mod"), ("use", 50, "use"), ("kind", 60, "kind"), ("files", 70, "files"),
                        ("version", 90, "version"), ("title", 300, "title")):
            self.tv.heading(c, text=t)
            self.tv.column(c, width=w, stretch=(c == "title"), anchor="w" if c in ("#0", "title") else "center")
        self.tv.pack(fill="both", expand=True, pady=4)
        self.tv.bind("<Button-1>", self.on_click)
        self.tv.bind("<B1-Motion>", self.on_drag)
        self.tv.bind("<space>", lambda e: self.toggle(self.tv.focus()))
        self.drag = None

        bar = ttk.Frame(root, padding=6)
        bar.pack(fill="x")
        self.buttons = [ttk.Button(bar, text="Save profile", command=self.save),
                        ttk.Button(bar, text="Merge (preview)", command=self.merge),
                        ttk.Button(bar, text="Install into dropzone", command=self.install),
                        ttk.Button(bar, text="Undo last install", command=self.rollback),
                        ttk.Button(bar, text="Status", command=self.status)]
        for b in self.buttons:
            b.pack(side="left", padx=3)
        self.out = tk.Text(root, height=14, wrap="none", font=("Consolas", 9))
        self.out.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.refresh()
        root.after(100, self.pump)

    # ---------------------------------------------------------------- list
    def refresh(self):
        mods, problems = core.scan(self.lay, core.HashCache(self.lay))
        self.mods = mods
        profs = core.list_profiles(self.lay)
        self.cb["values"] = profs
        if not self.prof.get() and profs:
            rec = core.rj(self.lay.record) or {}
            self.prof.set(rec.get("profile") if rec.get("profile") in profs else profs[0])
        self.load_profile()
        for p in problems:
            self.log("problem: " + p)

    def load_profile(self):
        sel = []
        if self.prof.get():
            try:
                sel = core.load_profile(self.lay, self.prof.get())["mods"]
            except MergeError as e:
                self.log("profile: %s" % e)
        self.tv.delete(*self.tv.get_children())
        for n in [m for m in sel if m in self.mods] + [m for m in self.mods if m not in sel]:
            d = self.mods[n].describe()
            self.tv.insert("", "end", iid=n, text=n, values=(ON if n in sel else OFF, d["kind"], d["files"], d["version"],
                                                            d["title"] if d["title"] != n else d["description"][:80]))
        for m in sel:
            if m not in self.mods:
                self.log("profile mod %r is missing from %s" % (m, self.lay.mods))

    def selected(self):
        return [i for i in self.tv.get_children() if self.tv.set(i, "use") == ON]

    def toggle(self, iid):
        if iid:
            self.tv.set(iid, "use", OFF if self.tv.set(iid, "use") == ON else ON)

    def on_click(self, e):
        iid = self.tv.identify_row(e.y)
        self.drag = iid
        if iid and self.tv.identify_column(e.x) == "#1":
            self.toggle(iid)

    def on_drag(self, e):
        tgt = self.tv.identify_row(e.y)
        if self.drag and tgt and tgt != self.drag:
            self.tv.move(self.drag, "", self.tv.index(tgt))

    # ---------------------------------------------------------------- actions
    def new_profile(self):
        n = simpledialog.askstring("New profile", "Profile name:", parent=self.tk)
        if n:
            try:
                core.save_profile(self.lay, n, {"mods": self.selected(), "picks": {}})
            except MergeError as e:
                messagebox.showerror("New profile", str(e))
                return
            self.prof.set(n)
            self.refresh()

    def save(self):
        n = self.prof.get()
        if not n:
            return self.new_profile()
        prof = core.rj(core.profile_path(self.lay, n), {}) or {}
        prof["mods"] = self.selected()
        prof.setdefault("picks", {})
        core.save_profile(self.lay, n, prof)
        self.log("saved profile %s: %s" % (n, " < ".join(prof["mods"]) or "(no mods)"))
        return True

    def merge(self):
        if self.save():
            n = self.prof.get()
            self.run(lambda: self.log(core.render(core.merge(self.lay, n, self.vf(), log=self.log), full=False)))

    def install(self):
        if not self.save():
            return
        n = self.prof.get()

        def job():
            v = self.vf()
            p = install.install(self.lay, n, v, dry_run=True, log=self.log)
            move = force = False
            if p["unmanaged_conflict"] or p["unmanaged_extra"]:
                move = self.ask("Unmanaged files",
                                "dropzone holds %d file(s) the merger did not write (%d of them differ from the merge).\n\n"
                                "Move them to special-mods\\_unmanaged\\ now? (No = leave them; install stops if any "
                                "differ from the merge.)" % (len(p["unmanaged_conflict"]) + len(p["unmanaged_extra"]),
                                                              len(p["unmanaged_conflict"])))
            if p["hand"]:
                force = self.ask("Changed by hand", "%d dropzone file(s) were changed by hand since the last install. "
                                 "Replace them (they are backed up)?" % len(p["hand"]))
            install.install(self.lay, n, v, force=force, move_unmanaged=move, log=self.log)
        self.run(job)

    def rollback(self):
        if messagebox.askyesno("Undo last install", "Restore dropzone to its state before the last install?"):
            self.run(lambda: install.rollback(self.lay, log=self.log))

    def status(self):
        self.run(lambda: install.status(self.lay, log=self.log))

    # ---------------------------------------------------------------- plumbing
    def ask(self, title, msg):
        ev, box = threading.Event(), []
        self.q.put(("ask", (title, msg, ev, box)))
        ev.wait()
        return box[0]

    def run(self, fn):
        if self.busy:
            return
        self.busy = True
        for b in self.buttons:
            b.state(["disabled"])

        def wrap():
            try:
                fn()
            except MergeError as e:
                self.log("error: %s" % e)
            except Exception as e:          # noqa: BLE001  (show, don't crash the window)
                self.log("failed: %r" % e)
            self.q.put(("done", None))
        threading.Thread(target=wrap, daemon=True).start()

    def log(self, s):
        self.q.put(("log", s))

    def pump(self):
        try:
            while True:
                k, v = self.q.get_nowait()
                if k == "log":
                    self.out.insert("end", v.rstrip("\n") + "\n")
                    self.out.see("end")
                elif k == "ask":
                    title, msg, ev, box = v
                    box.append(messagebox.askyesno(title, msg, parent=self.tk))
                    ev.set()
                elif k == "done":
                    self.busy = False
                    for b in self.buttons:
                        b.state(["!disabled"])
        except queue.Empty:
            pass
        self.tk.after(100, self.pump)


def run(layout, vanilla_factory):
    root = tk.Tk()
    App(root, layout, vanilla_factory)
    root.mainloop()
