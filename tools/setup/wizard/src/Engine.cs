// The Python side of the setup, run from the wizard (docs/work-plans/installer.md section 3): the checks, the ini model, the install
// itself. The engine's files (tools/setup, the ini template and its description, version.json) are unpacked from the payload into a
// temporary folder once and run with the Python the player chose; the payload zip is written beside them for install.py to read.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace Jc3Setup
{
    public class RunResult
    {
        public int Code = -1;
        public string Out = "";
        public bool Ok { get { return Code == 0; } }
    }

    public static class Engine
    {
        static string dir, payload;
        static readonly object gate = new object();
        static readonly string[] Files = { "mod/jc3mod.ini", "mod/jc3mod.meta.json", "tools/release/version.json" };

        // The folder with the engine's files; unpacked on first use. Null when this build of the setup carries no engine (a bare
        // development build of the wizard): the pages then say so.
        public static string Dir
        {
            get
            {
                lock (gate)
                {
                    if (dir != null) return dir;
                    string d = Path.Combine(Path.GetTempPath(), "jc3setup-" + Process.GetCurrentProcess().Id);
                    int n = Payload.ExtractWhere(d, delegate(string name)
                    {
                        return (name.StartsWith("tools/setup/", StringComparison.Ordinal) && !name.EndsWith("/")) || Array.IndexOf(Files, name) >= 0;
                    });
                    if (n == 0 || !File.Exists(Path.Combine(d, "tools", "setup", "install.py"))) return null;
                    dir = d;
                    return dir;
                }
            }
        }

        public static bool Present { get { return Dir != null; } }

        // The payload as a zip file on disk (about the size of this exe), for install.py.
        public static string PayloadFile()
        {
            lock (gate)
            {
                if (payload != null) return payload;
                string p = Path.Combine(Dir, "payload.zip");
                using (Stream s = Payload.Open())
                using (FileStream f = File.Create(p)) s.CopyTo(f);
                payload = p;
                return payload;
            }
        }

        public static void Cleanup()
        {
            try { if (dir != null) Directory.Delete(dir, true); } catch (Exception) { }
        }

        // A command-line argument quoted the way the C runtime reads it back (CommandLineToArgvW rules).
        public static string Quote(string a)
        {
            if (a.Length > 0 && a.IndexOfAny(new char[] { ' ', '\t', '"' }) < 0) return a;
            var sb = new StringBuilder("\"");
            int slashes = 0;
            foreach (char c in a)
            {
                if (c == '\\') { slashes++; continue; }
                if (c == '"') { sb.Append('\\', slashes * 2 + 1); sb.Append('"'); slashes = 0; continue; }
                sb.Append('\\', slashes);
                slashes = 0;
                sb.Append(c);
            }
            sb.Append('\\', slashes * 2);
            return sb.Append('"').ToString();
        }

        public static string Args(params string[] parts)
        {
            var sb = new StringBuilder();
            foreach (string p in parts)
            {
                if (p == null) continue;
                if (sb.Length > 0) sb.Append(' ');
                sb.Append(Quote(p));
            }
            return sb.ToString();
        }

        static ProcessStartInfo Info(string python, string script, string args)
        {
            var psi = new ProcessStartInfo(python, "-X utf8 " + Quote(script) + (args.Length > 0 ? " " + args : ""));
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            psi.WorkingDirectory = Path.GetDirectoryName(script);
            psi.EnvironmentVariables["OPENBLAS_NUM_THREADS"] = "1";        // numpy's BLAS would commit memory per CPU thread in every tool
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";             // lines arrive as they are printed (the tools it starts inherit it): the pages show live progress

            psi.EnvironmentVariables.Remove("PYTHONPATH");
            psi.EnvironmentVariables.Remove("PYTHONHOME");
            return psi;
        }

        // Runs a script and waits for it. Output and errors together.
        public static RunResult Run(string python, string script, string args, int timeoutMs)
        {
            var r = new RunResult();
            var all = new StringBuilder();
            r.Code = Stream(python, script, args, delegate(string line) { lock (all) all.AppendLine(line); }, null, timeoutMs);
            r.Out = all.ToString();
            return r;
        }

        // Runs a script and hands every line of its output to `line` as it comes (on a background thread). `started` gets the process,
        // for a Stop button. Returns the exit code; -1 when it cannot start or ran past the time limit (then it is ended).
        public static int Stream(string python, string script, string args, Action<string> line, Action<Process> started, int timeoutMs)
        {
            Process p;
            try { p = Process.Start(Info(python, script, args)); }
            catch (Exception e) { line("cannot start " + python + ": " + e.Message); return -1; }
            using (p)
            {
                if (started != null) started(p);
                p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) line(e.Data); };
                p.BeginErrorReadLine();
                var reader = new Thread(delegate()
                {
                    string l;
                    while ((l = p.StandardOutput.ReadLine()) != null) line(l);
                });
                reader.IsBackground = true;
                reader.Start();
                if (!p.WaitForExit(timeoutMs))
                {
                    KillTree(p.Id);
                    reader.Join(2000);
                    return -1;
                }
                reader.Join();
                p.WaitForExit();
                return p.ExitCode;
            }
        }

        // Ends a process and everything it started (a Python tool starts workers of its own).
        public static void KillTree(int pid)
        {
            try
            {
                var psi = new ProcessStartInfo("taskkill", "/PID " + pid + " /T /F");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                using (Process k = Process.Start(psi)) k.WaitForExit(10000);
            }
            catch (Exception) { }
        }

        // `@@ {json}` progress lines of the tools: the event as a dictionary, null for any other line.
        public static Dictionary<string, object> Event(string line)
        {
            if (line == null || !line.StartsWith("@@ ", StringComparison.Ordinal)) return null;
            try { return Json(line.Substring(3)) as Dictionary<string, object>; }
            catch (Exception) { return null; }
        }

        public static object Json(string text)
        {
            var js = new JavaScriptSerializer();
            js.MaxJsonLength = int.MaxValue;
            return js.DeserializeObject(text);
        }

        // The first JSON object in a tool's output (some tools print a line or two before it).
        public static Dictionary<string, object> JsonObject(string output)
        {
            int at = output.IndexOf('{');
            if (at < 0) return null;
            try { return Json(output.Substring(at)) as Dictionary<string, object>; }
            catch (Exception) { return null; }
        }

        public static string S(Dictionary<string, object> d, string key)
        {
            object v;
            return d != null && d.TryGetValue(key, out v) && v != null ? Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture) : "";
        }

        public static IEnumerable<object> List(Dictionary<string, object> d, string key)
        {
            object v;
            if (d != null && d.TryGetValue(key, out v) && v is IEnumerable && !(v is string))
                foreach (object o in (IEnumerable)v) yield return o;
        }
    }

    // Starting the installed editor: the Done page's button and the shortcuts (`--start-editor` of the setup program kept in workspace\setup). It runs
    // godot\editor\start_editor.cmd (the one way the editor starts: Godot's import pass, then the editor) with no console window, after checking
    // that what the cmd needs is there, so a player sees a plain sentence instead of a console that closes.
    public static class EditorStart
    {
        // The workspace of a kept setup program (workspace\setup\<exe>): the parent of its folder. Null when the program runs from anywhere else.
        public static string WorkspaceOfExe()
        {
            string d = Path.GetDirectoryName(System.Windows.Forms.Application.ExecutablePath);
            return string.Equals(Path.GetFileName(d), "setup", StringComparison.OrdinalIgnoreCase) ? Path.GetDirectoryName(d) : null;
        }

        // Starts the editor. Null = started; else what is missing, in plain words.
        public static string Run(string ws)
        {
            if (string.IsNullOrEmpty(ws) || !Directory.Exists(ws))
                return "The map editor's folder was not found. Start it from the Start menu, or run the setup again (Repair).";
            string cmd = Path.Combine(ws, "godot", "editor", "start_editor.cmd");
            if (!File.Exists(cmd)) return "The map editor is not in " + Path.Combine(ws, "godot", "editor") + ". Run the setup again (Repair).";
            string godot = Path.Combine(ws, "godot");
            if (Directory.GetFiles(godot, "Godot_v*_win64.exe").Length == 0)   // (the console twin ends in _console.exe)
                return "Godot is not in " + godot + ". Run the setup again (Repair): its Godot step puts it there.";
            try
            {
                var psi = new ProcessStartInfo(Environment.GetEnvironmentVariable("ComSpec") ?? "cmd.exe", "/c " + Engine.Quote(cmd));
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = Path.GetDirectoryName(cmd);
                Process.Start(psi);
            }
            catch (Exception e)
            {
                return "The map editor could not be started: " + e.Message;
            }
            return null;
        }
    }

    // What the Install page (and --unattended) passes to install.py.
    public class InstallOptions
    {
        public string Game = "", Python = "", Packages = "wheels", SetupExe, StartMenu, Desktop;
        public GodotInfo Godot;
        public Dictionary<string, object> Choices;
        public bool Register = true, GodotImport = true, ReplaceForeignDll;
    }

    public static class Installer
    {
        // Copies Godot when it comes from elsewhere, then runs install.py. Events of install.py (and the Godot copy) go to `onEvent`,
        // other lines to `onLine`; both are called on background threads. Returns install.py's exit code.
        public static int Run(Release rel, InstallOptions o, Action<Dictionary<string, object>> onEvent, Action<string> onLine)
        {
            string ws = Path.Combine(o.Game, "workspace"), target = Path.Combine(ws, "godot");
            if (o.Godot != null && o.Godot.Found && !string.Equals(Path.GetFullPath(o.Godot.Source).TrimEnd('\\'), Path.GetFullPath(target).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase))
            {
                onEvent(Ev("step", "godot_copy", "Copying Godot into the workspace"));
                try { Locators.InstallGodot(o.Godot, target, rel); }
                catch (Exception e)
                {
                    var f = Ev("failed", "godot_copy", null);
                    f["error"] = "Godot could not be copied: " + e.Message;
                    onEvent(f);
                    return 1;
                }
            }
            string choices = null;
            if (o.Choices != null)
            {
                choices = Path.Combine(Engine.Dir, "choices.json");
                File.WriteAllText(choices, new JavaScriptSerializer().Serialize(o.Choices), new UTF8Encoding(false));
            }
            var args = new List<string> { "install", "--payload", Engine.PayloadFile(), "--game", o.Game, "--progress", "--packages", o.Packages };
            if (choices != null) { args.Add("--choices"); args.Add(choices); }
            if (o.ReplaceForeignDll) args.Add("--replace-foreign-dll");
            if (o.SetupExe != null) { args.Add("--setup-exe"); args.Add(o.SetupExe); }
            if (o.StartMenu != null) { args.Add("--start-menu"); args.Add(o.StartMenu); }
            if (o.Desktop != null) { args.Add("--desktop"); args.Add(o.Desktop); }
            if (o.Register) args.Add("--register");
            if (!o.GodotImport) args.Add("--no-godot-import");
            return Engine.Stream(o.Python, Path.Combine(Engine.Dir, "tools", "setup", "install.py"), Engine.Args(args.ToArray()), delegate(string l)
            {
                Dictionary<string, object> e = Engine.Event(l);
                if (e != null) onEvent(e);
                else onLine(l);
            }, null, 60 * 60 * 1000);
        }

        static Dictionary<string, object> Ev(string kind, string name, string title)
        {
            var d = new Dictionary<string, object>();
            d["event"] = kind;
            d["name"] = name;
            if (title != null) d["title"] = title;
            return d;
        }
    }
}
