// Steps 4 to 8 of the wizard (docs/work-plans/installer.md section 5). Every check and every write is the Python engine's
// (tools/setup: doctor.py, ini_plan.py, install.py; tools/editor/setup_vanilla.py once installed); these pages run it and draw its answer.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Windows.Forms;

namespace Jc3Setup
{
    static class PageUtil
    {
        public static StepState Map(string state)
        {
            return state == "ok" || state == "info" ? StepState.Ok : state == "warn" ? StepState.Warn : state == "bad" ? StepState.Bad : StepState.Pending;
        }

        public static string Last(string output)
        {
            string[] lines = (output ?? "").Trim().Split('\n');
            string l = lines[lines.Length - 1].Trim();
            return l.Length > 300 ? l.Substring(l.Length - 300) : l;
        }

        public static string Workspace(Session s) { return Path.Combine(s.Game.Path, "workspace"); }

        public static int Int(Dictionary<string, object> d, string key)
        {
            int v;
            return int.TryParse(Engine.S(d, key), out v) ? v : 0;
        }

        public static string Size(long bytes)
        {
            return bytes >= 1L << 30 ? (bytes / (double)(1L << 30)).ToString("0.0") + " GB" : (bytes / (double)(1L << 20)).ToString("0") + " MB";
        }

        public static void Open(string target)
        {
            try { Process.Start(target); } catch (Exception) { }
        }
    }

    // A progress row of a running job.
    class JobRow
    {
        public StepState S;
        public string Name, Title, Detail;
        public bool Now;
        public double Weight = 1;       // its share of the progress bar (the game data steps' own estimate, never shown as a time)
    }

    // Step 4: the line Steam has to pass to the game. Read-only: the setup never writes Steam's files.
    class SteamPage : StepPage
    {
        Dictionary<string, object> row;
        string problem;

        public SteamPage()
        {
            RailTitle = "Steam options";
            Heading = "Steam launch options";
        }

        public override void Open()
        {
            if (row == null && problem == null) Check();
            Fill();
        }

        void Check()
        {
            row = null;
            problem = null;
            Session s = Wizard.Session;
            if (!Engine.Present) { problem = "This build of the setup carries no checks (a development build)."; return; }
            RunResult r = Engine.Run(s.Python.Exe, Path.Combine(Engine.Dir, "tools", "setup", "doctor.py"), Engine.Args("--only", "steam", "--json", "--game", s.Game.Path), 60000);
            foreach (object o in Engine.List(Engine.JsonObject(r.Out), "rows")) { row = o as Dictionary<string, object>; break; }
            if (row == null) problem = "The check did not answer: " + PageUtil.Last(r.Out);
        }

        void Fill()
        {
            Session s = Wizard.Session;
            string steam = Locators.SteamRoot();
            icon = steam != null && File.Exists(Path.Combine(steam, "steam.exe")) ? IconOf(Path.Combine(steam, "steam.exe")) : null;
            Begin();
            Para("Steam starts Just Cause 3 with a line of launch options. This one tells the game to read the editor's files first; without it, "
                + "no island of yours shows in the game. In Steam: right-click Just Cause 3 > Properties > General > Launch options, paste the line, "
                + "close the window.");
            AddBlock(new CodeBlock(s.Release.LaunchOptions), Ui.S(4), Ui.S(8));
            Action("Copy the line", delegate { try { Clipboard.SetText(s.Release.LaunchOptions); } catch (Exception) { } });
            Action("Open Just Cause 3 in Steam", delegate { PageUtil.Open("steam://nav/games/details/" + s.Release.AppId); });
            Gap(8);
            if (problem != null)
            {
                State = StepState.Warn;
                Status(StepState.Warn, problem);
            }
            else
            {
                StepState st = PageUtil.Map(Engine.S(row, "state"));
                State = st == StepState.Ok ? StepState.Ok : StepState.Warn;
                Status(st, st == StepState.Ok ? "The line is set" : "Not set yet", Engine.S(row, "detail"));
            }
            Action("Check again", delegate { Check(); Fill(); });
            Note("The setup only reads Steam's settings and never changes them. You can go on now and set the line later.");
            End();
        }
    }

    // Step 5: the overview of jc3mod.ini. Nothing is written here; the choices go to the install (tools/setup/ini_plan.py).
    class SettingsPage : StepPage
    {
        Dictionary<string, object> model;
        string problem;
        readonly List<KeyValuePair<string[], List<ToggleItem>>> groups = new List<KeyValuePair<string[], List<ToggleItem>>>();
        readonly List<ToggleItem> recommended = new List<ToggleItem>();

        public SettingsPage()
        {
            RailTitle = "Game settings";
            Heading = "Game settings";
        }

        public override void Open()
        {
            if (model == null && problem == null) Load();
            Wizard.Session.Choices = Choices;
            Fill();
        }

        static string Pretty(string key)
        {
            string t = key.Replace('_', ' ');
            return t.Length == 0 ? t : char.ToUpperInvariant(t[0]) + t.Substring(1);
        }

        void Load()
        {
            Session s = Wizard.Session;
            if (!Engine.Present) { problem = "This build of the setup carries no game settings (a development build)."; return; }
            RunResult r = Engine.Run(s.Python.Exe, Path.Combine(Engine.Dir, "tools", "setup", "ini_plan.py"),
                Engine.Args("model", "--ini", Path.Combine(s.Game.Path, "jc3mod.ini"), "--template", Path.Combine(Engine.Dir, "mod", "jc3mod.ini"), "--json"), 60000);
            model = Engine.JsonObject(r.Out);
            if (model == null) { problem = "The settings could not be read: " + PageUtil.Last(r.Out); return; }
            var titles = new Dictionary<string, string>();
            foreach (object go in Engine.List(model, "groups"))
            {
                var g = (Dictionary<string, object>)go;
                var items = new List<ToggleItem>();
                foreach (object so in Engine.List(g, "sections"))
                {
                    var sec = (Dictionary<string, object>)so;
                    string name = Engine.S(sec, "name"), sw = Engine.S(sec, "switch");
                    bool ro = Engine.S(sec, "readonly") == "True", isNew = Engine.S(sec, "state") == "new";
                    titles[name] = Engine.S(sec, "title");
                    string badge = (ro ? "Set by the editor" : Engine.S(sec, "when") == "live" ? "Works at once" : "After a game restart") + (isNew ? ", new in this version" : "");
                    if (sw.Length > 0)
                    {
                        Add(items, name + "." + sw, Engine.S(sec, "title"), Engine.S(sec, "summary"), badge, Engine.S(sec, "on") == "True", !ro);
                        continue;
                    }
                    bool first = true;
                    foreach (object ko in Engine.List(sec, "keys"))
                    {
                        var k = (Dictionary<string, object>)ko;
                        if (Engine.S(k, "shown") != "toggle") continue;
                        string v = Engine.S(k, "value").Trim();
                        Add(items, name + "." + Engine.S(k, "key"), Engine.S(sec, "title") + ": " + Pretty(Engine.S(k, "key")).ToLowerInvariant(),
                            first ? Engine.S(sec, "summary") : "", badge, v.Length > 0 && v != "0", !ro);
                        first = false;
                    }
                }
                groups.Add(new KeyValuePair<string[], List<ToggleItem>>(new string[] { Engine.S(g, "title"), Engine.S(g, "summary") }, items));
            }
            foreach (object ro in Engine.List(model, "recommended"))
            {
                var r2 = (Dictionary<string, object>)ro;
                string sec = Engine.S(r2, "section");
                var t = new ToggleItem();
                t.Key = "rec:" + Engine.S(r2, "id");
                t.Title = Engine.S(r2, "title").Length > 0 ? Engine.S(r2, "title")
                    : (titles.ContainsKey(sec) ? titles[sec] : sec) + ": change " + Engine.S(r2, "key") + " from " + Engine.S(r2, "from") + " to " + Engine.S(r2, "to");
                t.Detail = Engine.S(r2, "why");
                t.On = t.Initial = true;
                recommended.Add(t);
            }
        }

        static void Add(List<ToggleItem> into, string key, string title, string detail, string badge, bool on, bool enabled)
        {
            var t = new ToggleItem();
            t.Key = key;
            t.Title = title;
            t.Detail = detail;
            t.Badge = badge;
            t.On = t.Initial = on;
            t.Enabled = enabled;
            into.Add(t);
        }

        // What the install writes beside the merge: the switches flipped here, and the recommended changes left on (ini_plan.py "choices").
        public Dictionary<string, object> Choices()
        {
            var set = new Dictionary<string, object>();
            var rec = new List<object>();
            foreach (var g in groups)
                foreach (ToggleItem t in g.Value)
                    if (t.On != t.Initial) set[t.Key] = t.On ? "1" : "0";
            foreach (ToggleItem t in recommended)
                if (t.On) rec.Add(t.Key.Substring(4));
            var d = new Dictionary<string, object>();
            d["set"] = set;
            d["recommended"] = rec;
            return d;
        }

        static bool AllOn(List<ToggleItem> items)
        {
            foreach (ToggleItem t in items) if (t.Enabled && !t.On) return false;
            return true;
        }

        ToggleList ListOf(List<ToggleItem> items)
        {
            var l = new ToggleList();
            l.Items.AddRange(items);
            l.Changed += delegate { };
            return l;
        }

        void Fill()
        {
            Begin();
            if (problem != null)
            {
                State = StepState.Warn;
                Status(StepState.Warn, problem, "The install writes the shipped settings then.");
                End();
                return;
            }
            Dictionary<string, object> counts = model["counts"] as Dictionary<string, object>;
            if (Engine.S(model, "mode") == "fresh")
                Para("These are the mod's switches in the game: the file jc3mod.ini beside JustCause3.exe. The defaults are right for the editor. "
                    + "Nothing is written before the install.");
            else
                Para("Your jc3mod.ini stays as you have it: " + PageUtil.Int(counts, "kept") + " settings are kept, " + PageUtil.Int(counts, "new")
                    + " new ones come with their defaults, and " + PageUtil.Int(counts, "unknown") + " lines of your own stay untouched. "
                    + "A switch you flip here is written with the install, and a copy of the old file is kept.");
            if (recommended.Count > 0)
            {
                AddBlock(new TextBlock("Recommended changes", Ui.BodySemibold, false), Ui.S(8), Ui.S(4));
                AddBlock(ListOf(recommended), Ui.S(4), Ui.S(12));
            }
            foreach (var g in groups)
            {
                if (g.Value.Count == 0) continue;
                List<ToggleItem> items = g.Value;
                ToggleList list = ListOf(items);
                if (items.Exists(delegate(ToggleItem t) { return t.Enabled; }))
                {
                    // one button per group: everything on, or (when it all is) everything off; the list is repainted, the page stays where it is
                    var head = new HeaderRow(g.Key[0], AllOn(items) ? "Switch all off" : "Switch all on");
                    head.Button.Click += delegate
                    {
                        bool on = !AllOn(items);
                        foreach (ToggleItem t in items) if (t.Enabled) t.On = on;
                        head.Button.Text = on ? "Switch all off" : "Switch all on";
                        head.PerformLayout();
                        list.Invalidate();
                    };
                    list.Changed += delegate
                    {
                        head.Button.Text = AllOn(items) ? "Switch all off" : "Switch all on";
                        head.PerformLayout();
                    };
                    AddBlock(head, Ui.S(8), Ui.S(2));
                }
                else AddBlock(new TextBlock(g.Key[0], Ui.BodySemibold, false), Ui.S(8), Ui.S(2));
                Note(g.Key[1]);
                AddBlock(list, Ui.S(4), Ui.S(12));
            }
            Note("The other values (keys, speeds, folders) stay as shipped; they are described in the file itself.");
            State = StepState.Ok;
            End();
        }
    }

    // Step 6: the summary, then the install itself (tools/setup/install.py, with Godot copied first when it comes from elsewhere).
    class InstallPage : StepPage
    {
        Dictionary<string, object> plan;
        string problem, failure;
        bool running, done;
        readonly List<JobRow> rows = new List<JobRow>();
        ToggleItem startMenu, desktop, download;

        public InstallPage()
        {
            RailTitle = "Install";
            Heading = "Install";
        }

        public override bool CanGoOn { get { return done && !running; } }

        public override void Open()
        {
            if (!running && !done && plan == null) LoadPlan();
            Fill();
        }

        void LoadPlan()
        {
            plan = null;
            problem = null;
            Session s = Wizard.Session;
            if (!Engine.Present) { problem = "This build of the setup carries no files to install (a development build)."; return; }
            Cursor old = Wizard.Cursor;
            Wizard.Cursor = Cursors.WaitCursor;
            try
            {
                RunResult r = Engine.Run(s.Python.Exe, Path.Combine(Engine.Dir, "tools", "setup", "install.py"),
                    Engine.Args("plan", "--payload", Engine.PayloadFile(), "--game", s.Game.Path), 180000);
                plan = Engine.JsonObject(r.Out);
                if (plan == null) problem = "The install could not be planned: " + PageUtil.Last(r.Out);
            }
            finally { Wizard.Cursor = old; }
            if (startMenu == null)
            {
                startMenu = new ToggleItem { Key = "start_menu", Title = "Start menu shortcuts", Detail = "\"JC3 Map Editor\" and \"JC3 Map Editor setup\" (repair and uninstall)", On = true, Initial = true };
                desktop = new ToggleItem { Key = "desktop", Title = "Desktop shortcut", Detail = "\"JC3 Map Editor\" on the desktop", On = true, Initial = true };
                download = new ToggleItem { Key = "download", Title = "Download numpy and Pillow from pypi.org",
                    Detail = "The editor's tools need these two Python packages. This setup does not carry them, so they come from the Python Package Index (about 25 MB).",
                    On = true, Initial = true };
            }
        }

        List<string> Running()
        {
            var l = new List<string>();
            foreach (object o in Engine.List(plan, "running")) l.Add(Convert.ToString(o));
            return l;
        }

        void Fill()
        {
            Session s = Wizard.Session;
            Begin();
            if (problem != null)
            {
                State = StepState.Bad;
                Para("This writes the editor into the game's folder.");
                Status(StepState.Bad, problem);
                Action("Check again", delegate { LoadPlan(); Fill(); });
                End();
                return;
            }
            if (!running && !done && failure == null) Summary(s);
            if (rows.Count > 0)
            {
                if (done) Para("Installed. The next step prepares the data the editor reads from the game's files.");
                foreach (JobRow r in rows) Status(r.S, r.Now ? r.Title + "…" : r.Title, r.Detail);
            }
            if (failure != null)
            {
                Status(StepState.Bad, "The install stopped", failure);
                Note("Nothing is lost: running the install again repairs what is half done.");
                Action("Try again", delegate { failure = null; rows.Clear(); LoadPlan(); Fill(); });
            }
            State = done ? StepState.Ok : failure != null ? StepState.Bad : StepState.Pending;
            End();
        }

        void Summary(Session s)
        {
            string ws = PageUtil.Workspace(s), kind = Engine.S(plan, "kind"), ver = Engine.S(plan, "version");
            Para("This writes the editor into the game's folder. Outside it, only the Start menu shortcuts and the entry in Windows' installed apps are added.");
            if (kind == "update") Status(StepState.Ok, "Updates version " + Engine.S(plan, "old_version") + " to " + ver,
                Engine.S(plan, "files") + " files; old ones that are not in the new version are removed, unless you changed them");
            else if (kind == "repair") Status(StepState.Ok, "Repairs version " + ver + ": every file is copied again", ws);
            else if (kind == "other") Status(StepState.Warn, "A workspace folder is there that this setup did not make: files with the same names are replaced", ws);
            else Status(StepState.Ok, "Installs version " + ver + " into the workspace folder", ws);
            string dll = Engine.S(plan, "dll");
            if (dll == "foreign") Status(StepState.Warn, "Another mod's dinput8.dll is moved aside as dinput8.dll.before-jc3mod", "Only one mod can use that name. Uninstalling the editor puts it back.");
            else Status(StepState.Ok, dll == "ours" ? "The mod's dinput8.dll is replaced by this version's" : "dinput8.dll goes into the game folder: it loads the mod when the game starts");
            Status(StepState.Ok, Engine.S(plan, "ini") == "update" ? "jc3mod.ini: your settings stay, and a copy of the old file is kept" : "jc3mod.ini is made with the settings of the last step");
            GodotInfo g = s.Godot;
            if (g == null || !g.Found) Status(StepState.Warn, "Godot is not there yet: the editor cannot start until it is", "Step 2 says where it goes.");
            else if (!string.Equals(g.Source, Path.Combine(ws, "godot"), StringComparison.OrdinalIgnoreCase)) Status(StepState.Ok, "Godot is copied into the workspace", g.Source);
            bool wheels = PageUtil.Int(plan, "wheels") > 0;
            if (wheels) Status(StepState.Ok, "numpy and Pillow come with this setup", "Installed into a private Python environment: your Python stays as it is.");
            long free;
            if (long.TryParse(Engine.S(plan, "free_bytes"), out free) && free < 6L * (1L << 30))
                Status(StepState.Warn, "Little free space on this drive: " + PageUtil.Size(free), "The editor's files and the game data need about 6 GB, builds more.");
            List<string> busy = Running();
            if (busy.Count > 0) Status(StepState.Bad, string.Join(" and ", busy.ToArray()) + " is running: close it first");
            var opts = new ToggleList();
            opts.Items.Add(startMenu);
            opts.Items.Add(desktop);
            if (!wheels) opts.Items.Add(download);
            AddBlock(opts, Ui.S(4), Ui.S(12));
            Button go = Action("Install", delegate { Start(); });
            ((FluentButton)go).Primary = true;
            go.Enabled = busy.Count == 0;
            Action("Check again", delegate { LoadPlan(); Fill(); });
        }

        void Start()
        {
            Session s = Wizard.Session;
            var o = new InstallOptions();
            o.Game = s.Game.Path;
            o.Python = s.Python.Exe;
            o.Godot = s.Godot;
            o.Choices = s.Choices != null ? s.Choices() : null;
            o.Packages = PageUtil.Int(plan, "wheels") > 0 ? "wheels" : download.On ? "online" : "skip";
            o.ReplaceForeignDll = Engine.S(plan, "dll") == "foreign";
            o.SetupExe = Application.ExecutablePath;
            o.StartMenu = startMenu.On ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "JC3 Map Editor") : null;
            o.Desktop = desktop.On ? Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory) : null;
            o.Register = true;
            running = true;
            failure = null;
            rows.Clear();
            Wizard.Busy = true;
            Fill();
            var lastLines = new List<string>();
            var t = new Thread(delegate()
            {
                int code = Installer.Run(s.Release, o, delegate(Dictionary<string, object> e) { Wizard.BeginInvoke(new MethodInvoker(delegate { OnEvent(e); })); },
                    delegate(string line) { lock (lastLines) { lastLines.Add(line); if (lastLines.Count > 20) lastLines.RemoveAt(0); } });
                Wizard.BeginInvoke(new MethodInvoker(delegate
                {
                    running = false;
                    Wizard.Busy = false;
                    if (code != 0 && failure == null) lock (lastLines) failure = lastLines.Count > 0 ? lastLines[lastLines.Count - 1] : "install.py ended with " + code;
                    done = code == 0 && failure == null;
                    if (!done) foreach (JobRow r in rows) if (r.Now) { r.S = StepState.Bad; r.Now = false; }
                    Fill();
                }));
            });
            t.IsBackground = true;
            t.Start();
        }

        JobRow Current()
        {
            for (int i = rows.Count - 1; i >= 0; i--) if (rows[i].Now) return rows[i];
            return null;
        }

        void OnEvent(Dictionary<string, object> e)
        {
            string kind = Engine.S(e, "event");
            JobRow cur = Current();
            if (kind == "step")
            {
                if (cur != null) { cur.Now = false; cur.S = StepState.Ok; }
                rows.Add(new JobRow { S = StepState.Pending, Name = Engine.S(e, "name"), Title = Engine.S(e, "title"), Now = true });
            }
            else if (kind == "files" && cur != null) cur.Detail = Engine.S(e, "done") + " of " + Engine.S(e, "total") + " files";
            else if (kind == "warning") rows.Add(new JobRow { S = StepState.Warn, Title = Engine.S(e, "text") });
            else if (kind == "failed")
            {
                if (cur != null) { cur.Now = false; cur.S = StepState.Bad; }
                failure = Engine.S(e, "error");
            }
            else if (kind == "done")
            {
                if (cur != null) { cur.Now = false; cur.S = StepState.Ok; }
                Wizard.Session.InstalledPython = Engine.S(e, "python");
                Wizard.Session.Packages = Engine.S(e, "packages");
                if (cur != null && cur.Name == "record") cur.Detail = null;
            }
            Fill();
        }
    }

    // Step 7: the data made from the game's own files (tools/editor/setup_vanilla.py of the installed editor). While it runs: a progress panel
    // on top (the part, a bar over all parts, a turning ring beside the tool's latest line), then the parts in a box that scrolls on its own.
    // No time guesses: the steps' own minutes are for a fast PC with an NVMe drive, so they only weigh the parts on the bar.
    class DataPage : StepPage
    {
        Dictionary<string, object> check;
        string problem, failure;
        bool running, finished;
        Process proc;
        readonly List<JobRow> rows = new List<JobRow>();
        volatile ProgressPanel progress;
        volatile string lastLine = "Starting…";

        // --render --demo running: the page as it looks part way (tools/setup/test_wizard.py draws it; nothing runs)
        public static bool Demo;

        public DataPage()
        {
            RailTitle = "Game data";
            Heading = "Game data";
        }

        public override bool CanGoOn { get { return !running; } }

        string Script { get { return Path.Combine(PageUtil.Workspace(Wizard.Session), "tools", "editor", "setup_vanilla.py"); } }

        public override void Open()
        {
            if (Demo && rows.Count == 0) DemoState();
            if (!running && check == null && problem == null) Check();
            Fill();
        }

        void DemoState()
        {
            check = new Dictionary<string, object>();
            string[] names = { "catalog", "terrain", "maps", "models", "thumbs", "schema" };
            string[] about = { "List every file in the game's archives", "Read the game's terrain", "Make the world maps", "Read the game's models",
                               "Draw a picture of every model", "Read the game's object types" };
            for (int i = 0; i < names.Length; i++)
                rows.Add(new JobRow { S = i < 2 ? StepState.Ok : StepState.Pending, Name = names[i], Title = about[i], Now = i == 2,
                                      Detail = i < 2 ? Took(i == 0 ? 74 : 412) : null, Weight = i + 1 });
            running = true;
            lastLine = "map 14 of 64: heights, rivers, coast";
        }

        void Check()
        {
            check = null;
            problem = null;
            Session s = Wizard.Session;
            if (string.IsNullOrEmpty(s.Packages)) { problem = "numpy and Pillow are not installed, and this step needs them. Run the setup again to install them."; return; }
            RunResult r = Engine.Run(s.InstalledPython, Script, Engine.Args("--check", "--json"), 120000);
            check = Engine.JsonObject(r.Out);
            if (check == null) problem = "The check did not answer: " + PageUtil.Last(r.Out);
        }

        List<object> Todo() { return new List<object>(Engine.List(check, "todo")); }

        static string Took(double seconds)
        {
            int s = (int)Math.Round(seconds);
            return "done in " + (s < 90 ? s + " s" : (s / 60) + " min " + (s % 60) + " s");
        }

        int CurrentIndex()
        {
            for (int i = 0; i < rows.Count; i++) if (rows[i].Now) return i;
            return -1;
        }

        void Fill()
        {
            Begin();
            int cur = CurrentIndex();
            ScrollBox box = null;
            if (running && rows.Count > 0)
            {
                double all = 0, done = 0;
                foreach (JobRow r in rows) { all += r.Weight; if (r.S == StepState.Ok) done += r.Weight; }
                var p = new ProgressPanel();
                p.Title = cur >= 0 ? "Part " + (cur + 1) + " of " + rows.Count + ": " + rows[cur].Title : "Preparing the game data";
                p.Fraction = all > 0 ? (float)(done / all) : 0f;
                p.SetLine(lastLine);
                progress = p;
                AddBlock(p, 0, Ui.S(8));
                Action("Stop", delegate { if (proc != null) Engine.KillTree(proc.Id); });
                Gap(4);
            }
            else progress = null;
            Para("The editor reads data made from the game's own files: the list of every file in its archives, the game's terrain and maps, its "
                + "models and their pictures. This makes it once and writes about 5 GB into the workspace. How long it takes depends a lot on the PC "
                + "and on the drive the game is on; the PC stays usable meanwhile.");
            if (problem != null) { State = StepState.Warn; Status(StepState.Warn, problem); End(); return; }
            int todo = Demo ? rows.Count : Todo().Count;
            if (todo == 0 && !running)
            {
                State = StepState.Ok;
                Status(StepState.Ok, finished ? "Done: the game data is ready" : "The game data is there and matches this game");
            }
            else if (!running && rows.Count == 0)
            {
                State = StepState.Pending;
                Status(StepState.Pending, todo + (todo == 1 ? " part to make" : " parts to make"));
                Button now = Action("Prepare it now", delegate { Start(null); });
                ((FluentButton)now).Primary = true;
                Action("Copy it from another PC's file…", delegate
                {
                    FolderPicker.PickFile(Wizard, "vanilla_data.zip from another PC (made there with: setup_vanilla.py --export)", "Game data (*.zip)", "*.zip",
                        delegate(string picked) { if (picked != null) Start(picked); });
                });
                Note("Or press Next and prepare it later: running this setup again offers this step again.");
            }
            if (rows.Count > 0)
            {
                box = new ScrollBox(Ui.S(216));
                foreach (JobRow r in rows) box.Card.Add(r.S, r.Now ? r.Title + "…" : r.Title, r.Now ? "working on it now" : r.Detail);
                AddBlock(box, Ui.S(4), Ui.S(12));
            }
            if (failure != null)
            {
                State = StepState.Bad;
                Status(StepState.Bad, "Stopped", failure);
                Action("Continue", delegate { failure = null; rows.Clear(); Start(null); });
            }
            if (running || rows.Count > 0) Note("Finished parts are kept: if this stops or you close the setup, the next run continues where it stopped.");
            End();
            if (box != null && cur >= 0) box.Show(cur);
        }

        // A line of the tool's own output for the progress panel: the step headers (with their time guesses) and blank lines are left out,
        // and a tool start reads "Running <script>".
        static string Clean(string line)
        {
            string l = (line ?? "").Trim();
            if (l.Length == 0 || l.StartsWith("@@")) return null;
            if (System.Text.RegularExpressions.Regex.IsMatch(l, @"^\[\d+/\d+\]|step\(s\) to run|^all done in")) return null;
            if (l.StartsWith("$ python "))
            {
                string script = l.Substring(9).Split(' ')[0];
                return "Running " + Path.GetFileName(script);
            }
            return l;
        }

        void Start(string from)
        {
            Session s = Wizard.Session;
            running = true;
            failure = null;
            rows.Clear();
            lastLine = "Starting…";
            Wizard.Busy = true;
            Fill();
            string args = from == null ? "--progress" : Engine.Args("--from", from, "--progress");
            var last = new List<string>();
            var t = new Thread(delegate()
            {
                int code = Engine.Stream(s.InstalledPython, Script, args, delegate(string line)
                {
                    Dictionary<string, object> e = Engine.Event(line);
                    if (e != null) { Wizard.BeginInvoke(new MethodInvoker(delegate { OnEvent(e); })); return; }
                    lock (last) { last.Add(line); if (last.Count > 20) last.RemoveAt(0); }
                    string shown = Clean(line);
                    if (shown == null) return;
                    lastLine = shown;
                    ProgressPanel p = progress;
                    if (p != null) p.SetLine(shown);
                }, delegate(Process p) { proc = p; }, 6 * 60 * 60 * 1000);
                Wizard.BeginInvoke(new MethodInvoker(delegate
                {
                    running = false;
                    proc = null;
                    Wizard.Busy = false;
                    if (code != 0 && failure == null) lock (last) failure = last.Count > 0 ? last[last.Count - 1] : "stopped";
                    foreach (JobRow r in rows) if (r.Now) { r.Now = false; r.S = code == 0 ? StepState.Ok : StepState.Bad; }
                    finished = code == 0;
                    Check();
                    Fill();
                }));
            });
            t.IsBackground = true;
            t.Start();
        }

        void OnEvent(Dictionary<string, object> e)
        {
            string kind = Engine.S(e, "event"), name = Engine.S(e, "name");
            if (kind == "plan")
            {
                rows.Clear();
                foreach (object o in Engine.List(e, "steps"))
                {
                    var st = (Dictionary<string, object>)o;
                    double w;
                    if (!double.TryParse(Engine.S(st, "minutes"), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out w) || w <= 0) w = 1;
                    rows.Add(new JobRow { S = StepState.Pending, Name = Engine.S(st, "name"), Title = Engine.S(st, "about"), Weight = w });
                }
            }
            foreach (JobRow r in rows)
            {
                if (r.Name != name) continue;
                if (kind == "step") r.Now = true;
                if (kind == "step_done")
                {
                    r.Now = false;
                    r.S = StepState.Ok;
                    double sec;
                    r.Detail = double.TryParse(Engine.S(e, "seconds"), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out sec) ? Took(sec) : "done";
                }
            }
            if (kind == "failed") failure = Engine.S(e, "error");
            Fill();
        }
    }

    // Step 8: every check of the installed editor once more (its own doctor.py), starting the editor, and whose program this is.
    class DonePage : StepPage
    {
        Dictionary<string, object> report;
        string problem;

        public DonePage()
        {
            RailTitle = "Done";
            Heading = "Done";
        }

        public override void Open()
        {
            Check();
            Fill();
        }

        void Check()
        {
            report = null;
            problem = null;
            Session s = Wizard.Session;
            string py = string.IsNullOrEmpty(s.InstalledPython) ? s.Python.Exe : s.InstalledPython;
            string doctor = Path.Combine(PageUtil.Workspace(s), "tools", "setup", "doctor.py");
            if (!File.Exists(doctor)) { problem = "The editor is not installed yet."; return; }
            Cursor old = Wizard.Cursor;
            Wizard.Cursor = Cursors.WaitCursor;
            try
            {
                RunResult r = Engine.Run(py, doctor, "--json", 180000);
                report = Engine.JsonObject(r.Out);
                if (report == null) problem = "The checks did not answer: " + PageUtil.Last(r.Out);
            }
            finally { Wizard.Cursor = old; }
        }

        void Fill()
        {
            Session s = Wizard.Session;
            string ws = PageUtil.Workspace(s);
            Begin();
            if (problem != null) { State = StepState.Bad; Status(StepState.Bad, problem); }
            else
            {
                Para("The editor is installed. Here is every check once more.");
                int bad = 0, warn = 0;
                string group = null;
                foreach (object o in Engine.List(report, "rows"))
                {
                    var r = (Dictionary<string, object>)o;
                    if (Engine.S(r, "group") != group)
                    {
                        group = Engine.S(r, "group");
                        AddBlock(new TextBlock(group, Ui.BodySemibold, false), Ui.S(4), Ui.S(2));
                    }
                    StepState st = PageUtil.Map(Engine.S(r, "state"));
                    if (st == StepState.Bad) bad++;
                    if (st == StepState.Warn) warn++;
                    string fix = Engine.S(r, "fix");
                    Status(st, Engine.S(r, "title"), Engine.S(r, "detail") + (st != StepState.Ok && fix.Length > 0 ? "\n→ " + fix : ""));
                }
                State = bad > 0 ? StepState.Bad : warn > 0 ? StepState.Warn : StepState.Ok;
                Gap(4);
                string start = Path.Combine(ws, "godot", "editor", "start_editor.cmd");
                Button go = Action("Start the editor", delegate { StartEditor(ws); });
                ((FluentButton)go).Primary = true;
                go.Enabled = File.Exists(start) && s.Godot != null && s.Godot.Found;
                string handbook = Path.Combine(ws, "docs", "handbook");
                if (Directory.Exists(handbook))
                    Action("Open the handbook", delegate { PageUtil.Open(handbook); });
                Action("Check again", delegate { Check(); Fill(); });
            }
            Gap(14);
            Note("JC3 Map Editor is free software under the MIT licence. It is an unofficial fan tool, not affiliated with or endorsed by "
                + "Avalanche Studios or Square Enix; Just Cause 3 belongs to its owners. The editor contains parts by others, each under its own licence.");
            Action("Licences…", delegate { using (var d = new LicensesDialog()) d.ShowDialog(Wizard); });
            End();
        }

        void StartEditor(string ws)
        {
            string why = EditorStart.Run(ws);  // the shortcuts' way too (--start-editor)
            if (why != null) MessageBox.Show(Wizard, why, "JC3 Map Editor", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}
