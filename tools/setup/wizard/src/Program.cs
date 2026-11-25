// JC3 Map Editor setup (docs/work-plans/installer.md). Without arguments: the wizard. For tests and for looking without a window:
//   --locate [--game PATH]     what the three locators find, as JSON on standard output; no window
//   --payload                  the names of the files this exe carries
//   --render FILE [--page N]   draws page N (1 = the first step) into a PNG without showing a window
//   --licenses                 the licence texts this exe carries: one line "group | title | characters" each
//   --render-licenses FILE     draws the Licences window into a PNG without showing it
//   --unattended --game G --python P [--godot SRC] [--packages wheels|online|skip] [--choices FILE] [--no-start-menu] [--desktop]
//                [--no-register] [--no-godot-import]
//                              installs without a window (the same Installer as the Install page); progress on standard output
//   --start-editor [--ws WORKSPACE]
//                              starts the installed editor with no console window (the shortcuts; WORKSPACE defaults to the folder above this exe's
//                              `setup` folder); says in a window what is missing, if anything
//   --uninstall [--game G] [--quiet [--remove-ini] [--remove-game-data] [--remove-projects]]
//                              the uninstall window; --quiet runs it without a window. G defaults to the game this exe sits in
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Jc3Setup
{
    static class Program
    {
        static string Arg(string[] args, string name)
        {
            int i = Array.IndexOf(args, name);
            return i >= 0 && i + 1 < args.Length ? args[i + 1] : null;
        }

        [STAThread]
        static int Main(string[] args)
        {
            if (Array.IndexOf(args, "--start-editor") >= 0)  // the shortcuts: the editor, no console window, no payload read (EditorStart)
            {
                string why = EditorStart.Run(Arg(args, "--ws") ?? EditorStart.WorkspaceOfExe());
                if (why == null) return 0;
                if (Array.IndexOf(args, "--quiet") >= 0)
                {
                    Console.Error.WriteLine(why);
                    return 1;
                }
                Application.EnableVisualStyles();
                MessageBox.Show(why, "JC3 Map Editor", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            }
            Release rel;
            try
            {
                rel = Payload.LoadRelease();
            }
            catch (Exception e)
            {
                if (args.Length > 0) Console.Error.WriteLine(e.Message);
                else MessageBox.Show(e.Message, "JC3 Map Editor setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }
            if (Array.IndexOf(args, "--payload") >= 0)
            {
                foreach (string name in Payload.List()) Console.Out.WriteLine(name);
                return 0;
            }
            if (Array.IndexOf(args, "--locate") >= 0)
            {
                Console.Out.WriteLine(new JavaScriptSerializer().Serialize(Locate(rel, Arg(args, "--game"))));
                return 0;
            }
            if (Array.IndexOf(args, "--licenses") >= 0)
            {
                foreach (LicenseEntry e in LicenseIndex.Load())
                    Console.Out.WriteLine(e.Group + " | " + e.Title + " | " + LicenseIndex.Text(e).Length);
                return 0;
            }
            if (Array.IndexOf(args, "--unattended") >= 0) return Unattended(rel, args);
            bool quiet = Array.IndexOf(args, "--quiet") >= 0;
            if (Array.IndexOf(args, "--uninstall") >= 0 && quiet) return QuietUninstall(args);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if (Array.IndexOf(args, "--uninstall") >= 0)
            {
                if (Uninstaller.Relocate(args)) return 0;
                string game = Arg(args, "--game") ?? Uninstaller.GameOfExe();
                Ui.Load();
                if (game == null)
                {
                    MessageBox.Show("Start the uninstall from Windows' installed apps, or from the setup program in <Just Cause 3>\\workspace\\setup.",
                        "JC3 Map Editor setup", MessageBoxButtons.OK, MessageBoxIcon.Information);
                    return 2;
                }
                Application.Run(new UninstallForm(game));
                return 0;
            }
            if (Arg(args, "--render") != null || Arg(args, "--render-licenses") != null || Arg(args, "--render-sheet") != null)
            {
                Ui.ForcedTheme = Arg(args, "--theme");
                string sc = Arg(args, "--scale");
                if (sc != null) Ui.ForcedScale = float.Parse(sc, System.Globalization.CultureInfo.InvariantCulture);
            }
            Ui.Load();
            string sheet = Arg(args, "--render-sheet");
            if (sheet != null)
            {
                Sheet.Render(sheet);
                return 0;
            }
            string renderLicenses = Arg(args, "--render-licenses");
            if (renderLicenses != null)
            {
                using (var d = new LicensesDialog())
                {
                    Draw(d, renderLicenses);
                }
                return 0;
            }
            string render = Arg(args, "--render");
            if (render != null)
            {
                int page = int.Parse(Arg(args, "--page") ?? "1");
                DataPage.Demo = Arg(args, "--demo") == "running";      // the game data page part way, with nothing running (its test draws it)
                using (var form = new WizardForm(rel, Arg(args, "--game")))
                {
                    for (int i = 0; i < page; i++) form.GoTo(i);        // in order: a later step reads what the earlier ones found
                    Draw(form, render);
                }
                return 0;
            }
            Application.Run(new WizardForm(rel, Arg(args, "--game")));
            return 0;
        }

        // An install without a window (tests, and players who script it): the same Installer the Install page runs.
        static int Unattended(Release rel, string[] args)
        {
            string game = Arg(args, "--game"), python = Arg(args, "--python");
            if (game == null || python == null) { Console.Error.WriteLine("--unattended needs --game and --python"); return 2; }
            GameInfo g = Locators.CheckGame(game, rel, "browse");
            // the same three blocks as the first page; an unsupported exe is a warning there and here
            string stop = !g.Found ? g.Problem : g.WorkspaceKind == "git" ? "the workspace folder is a developer checkout (git): the installer never writes into one"
                : !g.Writable ? "your account cannot write into " + g.Path : null;
            if (stop != null) { Console.Out.WriteLine("SETUP FAILED: " + stop); return 1; }
            if (!g.Supported) Console.Out.WriteLine("WARNING: " + g.Problem);
            PythonInfo p = Locators.ProbePython(python, "browse", rel);
            if (!p.Usable) { Console.Out.WriteLine("SETUP FAILED: " + python + ": " + p.Problem); return 1; }
            if (!Engine.Present) { Console.Out.WriteLine("SETUP FAILED: this build of the setup carries no files to install"); return 1; }
            var o = new InstallOptions();
            o.Game = g.Path;
            o.Python = p.Exe;
            o.Godot = Arg(args, "--godot") != null ? Locators.AcceptGodot(Arg(args, "--godot"), rel) : Locators.CheckGodotFolder(System.IO.Path.Combine(g.Workspace, "godot"), rel);
            o.Packages = Arg(args, "--packages") ?? "wheels";
            if (Arg(args, "--choices") != null)
                o.Choices = new JavaScriptSerializer().DeserializeObject(System.IO.File.ReadAllText(Arg(args, "--choices"))) as Dictionary<string, object>;
            o.SetupExe = Application.ExecutablePath;
            o.StartMenu = Array.IndexOf(args, "--no-start-menu") >= 0 ? null
                : System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "JC3 Map Editor");
            o.Desktop = Array.IndexOf(args, "--desktop") >= 0 ? Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory) : null;
            o.Register = Array.IndexOf(args, "--no-register") < 0;
            o.GodotImport = Array.IndexOf(args, "--no-godot-import") < 0;
            o.ReplaceForeignDll = Array.IndexOf(args, "--replace-foreign-dll") >= 0;
            var serializer = new JavaScriptSerializer();
            object outLock = new object();
            int code = Installer.Run(rel, o, delegate(Dictionary<string, object> e) { lock (outLock) Console.Out.WriteLine("@@ " + serializer.Serialize(e)); },
                delegate(string l) { lock (outLock) Console.Out.WriteLine(l); });
            Engine.Cleanup();
            return code;
        }

        static int QuietUninstall(string[] args)
        {
            string game = Arg(args, "--game") ?? Uninstaller.GameOfExe();
            if (game == null) { Console.Error.WriteLine("--uninstall --quiet needs --game"); return 2; }
            var o = new UninstallOptions();
            o.RemoveIni = Array.IndexOf(args, "--remove-ini") >= 0;
            o.RemoveGameData = Array.IndexOf(args, "--remove-game-data") >= 0;
            o.RemoveProjects = Array.IndexOf(args, "--remove-projects") >= 0;
            var serializer = new JavaScriptSerializer();
            int code = Uninstaller.Run(game, o, delegate(Dictionary<string, object> e) { Console.Out.WriteLine("@@ " + serializer.Serialize(e)); },
                delegate(string l) { Console.Out.WriteLine(l); });
            Engine.Cleanup();
            return code;
        }

        // Draws a window into a PNG without ever showing it. A hidden form does not create its children's handles by itself, and
        // without them nothing is drawn: Control.CreateControl(ignoreVisible) is the framework's own way to make them.
        static void Draw(Form form, string file)
        {
            var create = typeof(Control).GetMethod("CreateControl", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic,
                null, new Type[] { typeof(bool) }, null);
            create.Invoke(form, new object[] { true });
            form.PerformLayout();
            // Only the client area: the frame DrawToBitmap draws for a never-shown form is a Windows 7 style one no player ever sees.
            Point o = form.PointToScreen(Point.Empty);
            int dx = o.X - form.Left, dy = o.Y - form.Top;
            using (var bmp = new Bitmap(form.Width, form.Height))
            using (var client = new Bitmap(form.ClientSize.Width, form.ClientSize.Height))
            using (Graphics g = Graphics.FromImage(client))
            {
                form.DrawToBitmap(bmp, new Rectangle(0, 0, form.Width, form.Height));
                g.DrawImageUnscaled(bmp, -dx, -dy);
                client.Save(file, ImageFormat.Png);
            }
        }

        // Everything the locators know, for a test or a bug report.
        static Dictionary<string, object> Locate(Release rel, string gamePath)
        {
            GameInfo g = gamePath != null ? Locators.CheckGame(gamePath, rel, "browse") : Locators.FindGame(rel);
            var game = new Dictionary<string, object>();
            game["path"] = g.Path;
            game["source"] = g.Source;
            game["found"] = g.Found;
            game["supported"] = g.Supported;
            game["writable"] = g.Writable;
            game["workspace"] = g.WorkspaceKind;
            game["problem"] = g.Problem;
            var godot = new Dictionary<string, object>();
            if (g.Found)
            {
                GodotInfo gd = Locators.CheckGodotFolder(System.IO.Path.Combine(g.Workspace, "godot"), rel);
                godot["found"] = gd.Found;
                godot["hash_known"] = gd.HashKnown;
                godot["hash_ok"] = gd.HashOk;
                godot["missing"] = gd.Missing;
            }
            var pythons = new List<object>();
            foreach (PythonInfo p in Locators.FindPythons(rel))
            {
                var d = new Dictionary<string, object>();
                d["exe"] = p.Exe;
                d["from"] = p.From;
                d["version"] = p.VersionText;
                d["usable"] = p.Usable;
                d["problem"] = p.Problem;
                pythons.Add(d);
            }
            var o = new Dictionary<string, object>();
            o["release"] = rel.Version;
            o["steam"] = Locators.SteamRoot();
            o["game"] = game;
            o["godot"] = godot;
            o["pythons"] = pythons;
            return o;
        }
    }
}
