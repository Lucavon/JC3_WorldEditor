// Removing the editor again (docs/work-plans/installer.md section 5, "Uninstall"): a small window with what to remove, then
// tools/setup/install.py uninstall, run with the Python the install was made with. Started by Windows' installed apps
// (`--uninstall --game G`) or the Start menu's setup shortcut. The program then runs from the workspace it removes, so it first
// copies itself to the temporary folder and starts that copy.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Jc3Setup
{
    public class UninstallOptions
    {
        public bool RemoveIni, RemoveGameData = true, RemoveProjects, KeepPackages;
    }

    public static class Uninstaller
    {
        // The game folder this exe belongs to when it runs from <game>\workspace\setup\; null otherwise.
        public static string GameOfExe()
        {
            string dir = Path.GetDirectoryName(Application.ExecutablePath);
            if (!string.Equals(Path.GetFileName(dir), "setup", StringComparison.OrdinalIgnoreCase)) return null;
            string ws = Path.GetDirectoryName(dir);
            return string.Equals(Path.GetFileName(ws), "workspace", StringComparison.OrdinalIgnoreCase) ? Path.GetDirectoryName(ws) : null;
        }

        // When this exe lies inside the workspace it is about to remove: a copy in the temporary folder, started with the same
        // arguments; true = that copy runs now, this one ends.
        public static bool Relocate(string[] args)
        {
            string game = GameOfExe();
            if (game == null) return false;
            string copy = Path.Combine(Path.GetTempPath(), "JC3MapEditor-Uninstall-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");
            File.Copy(Application.ExecutablePath, copy);
            var rest = new List<string>(args);
            if (rest.IndexOf("--game") < 0) { rest.Add("--game"); rest.Add(game); }
            Process.Start(copy, Engine.Args(rest.ToArray()));
            return true;
        }

        public static Dictionary<string, object> Record(string game)
        {
            try
            {
                return new JavaScriptSerializer().DeserializeObject(File.ReadAllText(Path.Combine(game, "workspace", "install.json"))) as Dictionary<string, object>;
            }
            catch (Exception) { return null; }
        }

        public static int Run(string game, UninstallOptions o, Action<Dictionary<string, object>> onEvent, Action<string> onLine)
        {
            Dictionary<string, object> rec = Record(game);
            string py = Engine.S(rec, "base_python");
            if (rec == null) { onLine("There is no install of this setup in " + game + " (no workspace\\install.json)."); return 1; }
            if (py.Length == 0 || !File.Exists(py)) py = Engine.S(rec, "python");
            if (!Engine.Present) { onLine("This setup program carries no uninstall engine."); return 1; }
            var args = new List<string> { "uninstall", "--game", game, "--progress" };
            if (o.RemoveIni) args.Add("--remove-ini");
            if (o.RemoveGameData) args.Add("--remove-game-data");
            if (o.RemoveProjects) args.Add("--remove-projects");
            if (o.KeepPackages) args.Add("--keep-packages");
            return Engine.Stream(py, Path.Combine(Engine.Dir, "tools", "setup", "install.py"), Engine.Args(args.ToArray()), delegate(string l)
            {
                Dictionary<string, object> e = Engine.Event(l);
                if (e != null) onEvent(e);
                else onLine(l);
            }, null, 30 * 60 * 1000);
        }
    }

    public class UninstallForm : Form
    {
        readonly string game;
        readonly VStack page = new VStack();
        readonly LayerPanel layer = new LayerPanel();
        readonly Panel host = new Panel(), footer = new Panel();
        readonly FluentButton go = new FluentButton("Uninstall", true), close = new FluentButton("Cancel", false);
        readonly ToggleItem ini, data, projects;
        readonly List<string[]> rows = new List<string[]>();
        bool running, done;

        public UninstallForm(string game)
        {
            this.game = game;
            Text = "Uninstall JC3 Map Editor";
            AutoScaleMode = AutoScaleMode.None;
            Font = Ui.Body;
            ClientSize = new Size(Ui.S(720), Ui.S(560));
            MinimumSize = SizeFromClientSize(new Size(Ui.S(560), Ui.S(420)));
            StartPosition = FormStartPosition.CenterScreen;
            Icon = Theme.MakeAppIcon(Ui.S(32));
            BackColor = Ui.T.Base;
            ini = new ToggleItem { Key = "ini", Title = "Remove the game settings (jc3mod.ini)", Detail = "Off: the file stays beside the game, ready for a new install." };
            data = new ToggleItem { Key = "data", Title = "Remove the game data", Detail = "What the setup made from the game's files and the editor's builds (workspace\\build, workspace\\extracted). A new install makes it again.", On = true, Initial = true };
            projects = new ToggleItem { Key = "projects", Title = "Remove your projects", Detail = "Everything in workspace\\projects. This cannot be undone." };

            page.Padding = new Padding(Ui.S(24), Ui.S(16), Ui.S(32), Ui.S(16));
            page.BackColor = Ui.T.Layer;
            page.Margin = Padding.Empty;
            // vertical scrolling only: the page always takes the host's width, so a horizontal bar would only ever show by rounding. The order
            // matters: WinForms ignores these while AutoScroll is on.
            host.AutoScroll = false;
            host.HorizontalScroll.Enabled = false;
            host.HorizontalScroll.Visible = false;
            host.HorizontalScroll.Maximum = 0;
            host.AutoScroll = true;
            host.BackColor = Ui.T.Layer;
            host.Controls.Add(page);
            host.Resize += delegate { Reflow(); };
            footer.BackColor = Ui.T.Layer;
            footer.Paint += delegate(object s, PaintEventArgs e) { using (var b = new SolidBrush(Ui.T.CardStroke)) e.Graphics.FillRectangle(b, 0, 0, footer.Width, Ui.Hair); };
            footer.Controls.Add(go);
            footer.Controls.Add(close);
            go.Click += delegate { Start(); };
            close.Click += delegate { Close(); };
            AcceptButton = go;
            CancelButton = close;
            layer.Controls.Add(host);
            layer.Controls.Add(footer);
            layer.Dock = DockStyle.Fill;
            layer.BackColor = Ui.T.Base;
            layer.Layout += delegate
            {
                int inset = Ui.S(8), h = Ui.S(64);
                footer.SetBounds(Ui.Hair, layer.Height - h, Math.Max(0, layer.Width - Ui.Hair), h);
                host.SetBounds(inset, inset, Math.Max(0, layer.Width - inset), Math.Max(0, layer.Height - h - inset));
                int x = footer.Width - Ui.S(24);
                foreach (FluentButton b in new FluentButton[] { close, go })
                {
                    Size sz = b.GetPreferredSize(Size.Empty);
                    x -= sz.Width;
                    b.SetBounds(x, (h - sz.Height) / 2, sz.Width, sz.Height);
                    x -= Ui.S(8);
                }
            };
            Controls.Add(layer);
            Fill();
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            Theme.ApplyToWindow(Handle, Ui.T);
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (running) e.Cancel = true;              // the files are half removed: let it finish
            base.OnFormClosing(e);
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            Engine.Cleanup();
        }

        void Reflow()
        {
            int h = page.GetPreferredSize(new Size(host.ClientSize.Width, 0)).Height;
            host.AutoScrollMinSize = new Size(0, h);
            page.SetBounds(0, host.AutoScrollPosition.Y, host.ClientSize.Width, h);
            page.PerformLayout();
        }

        void Add(Control c, int top, int bottom)
        {
            c.Margin = new Padding(0, Ui.S(top), 0, Ui.S(bottom));
            page.Controls.Add(c);
        }

        void Fill()
        {
            page.SuspendLayout();
            while (page.Controls.Count > 0) { Control c = page.Controls[0]; page.Controls.RemoveAt(0); c.Dispose(); }
            Add(new TextBlock("Uninstall JC3 Map Editor", Ui.Heading, false), 0, 12);
            Dictionary<string, object> rec = Uninstaller.Record(game);
            var card = new StatusCard();
            if (rec == null)
            {
                Add(new TextBlock("There is no install of this setup in this game folder (no workspace\\install.json).", Ui.Body, false), 0, 12);
                go.Enabled = false;
            }
            else if (!done)
            {
                Add(new TextBlock("This removes the editor (version " + Engine.S(rec, "version") + ") from " + game + ": its files, the private Python "
                    + "environment, Godot's two files, the mod's dinput8.dll (another mod's DLL that the install moved aside comes back), the "
                    + "shortcuts and the entry in Windows' installed apps. The game itself, its saves and the dropzone folder stay.", Ui.Body, false), 0, 12);
                var opts = new ToggleList();
                opts.Items.Add(ini);
                opts.Items.Add(data);
                opts.Items.Add(projects);
                opts.Enabled = !running;
                Add(opts, 4, 12);
            }
            foreach (string[] r in rows) card.Add(r[0] == "ok" ? StepState.Ok : r[0] == "warn" ? StepState.Warn : r[0] == "bad" ? StepState.Bad : StepState.Pending, r[1], r.Length > 2 ? r[2] : null);
            if (rows.Count > 0) Add(card, 4, 12);
            page.ResumeLayout(false);
            go.Enabled = rec != null && !running && !done;
            close.Text = done ? "Close" : "Cancel";
            close.Enabled = !running;
            Reflow();
        }

        void Start()
        {
            if (projects.On && MessageBox.Show(this, "Your projects in workspace\\projects will be deleted. This cannot be undone. Go on?", Text,
                MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
            var o = new UninstallOptions { RemoveIni = ini.On, RemoveGameData = data.On, RemoveProjects = projects.On };
            running = true;
            rows.Clear();
            Fill();
            string lastLine = "";
            var t = new Thread(delegate()
            {
                int code = Uninstaller.Run(game, o, delegate(Dictionary<string, object> e) { BeginInvoke(new MethodInvoker(delegate { OnEvent(e); })); },
                    delegate(string l) { if (l.Trim().Length > 0) lastLine = l; });
                BeginInvoke(new MethodInvoker(delegate
                {
                    running = false;
                    done = code == 0;
                    foreach (string[] r in rows) if (r[0] == "now") r[0] = done ? "ok" : "bad";
                    if (!done) rows.Add(new string[] { "bad", "The uninstall stopped", lastLine });
                    else rows.Add(new string[] { "ok", "The editor is removed", "Steam's launch options for Just Cause 3 still hold the editor's line: you may clear them in Steam." });
                    Fill();
                }));
            });
            t.IsBackground = true;
            t.Start();
        }

        void OnEvent(Dictionary<string, object> e)
        {
            string kind = Engine.S(e, "event");
            if (kind == "step")
            {
                foreach (string[] r in rows) if (r[0] == "now") r[0] = "ok";
                rows.Add(new string[] { "now", Engine.S(e, "title") });
            }
            else if (kind == "warning") rows.Add(new string[] { "warn", Engine.S(e, "text") });
            else if (kind == "failed") rows.Add(new string[] { "bad", Engine.S(e, "error") });
            Fill();
        }
    }
}
