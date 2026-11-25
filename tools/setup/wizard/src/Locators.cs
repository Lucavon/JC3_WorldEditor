// The three things the wizard must find before any Python tool can run: the game folder, Godot, Python
// (docs/work-plans/installer.md section 3). No window code here: tests/LocatorTests.cs runs these on built folders.
// Every number and file name comes from Release (the payload's tools/release/version.json), never from this file.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using Microsoft.Win32;

namespace Jc3Setup
{
    // What this release expects, read from the payload (written by tools/release from tools/setup/doctor.py's constants).
    public class Release
    {
        public string Version = "dev";
        public string AppId = "";
        public long ExeTimestamp;
        public string[] GodotFiles = new string[0];
        public Dictionary<string, string> GodotSha256 = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public int[] MinPython = new int[] { 3, 0 };
        public string LaunchOptions = "";

        public static Release FromJson(string json)
        {
            var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
            var r = new Release();
            r.Version = Str(d, "version", "dev");
            r.AppId = Str(d, "app_id", "");
            r.ExeTimestamp = Convert.ToInt64(d["exe_timestamp"]);
            r.LaunchOptions = Str(d, "launch_options", "");
            var files = new List<string>();
            foreach (object o in (IEnumerable)d["godot_files"]) files.Add((string)o);
            r.GodotFiles = files.ToArray();
            var min = new List<int>();
            foreach (object o in (IEnumerable)d["min_python"]) min.Add(Convert.ToInt32(o));
            r.MinPython = min.ToArray();
            object sha;
            if (d.TryGetValue("godot_sha256", out sha) && sha is Dictionary<string, object>)
                foreach (var kv in (Dictionary<string, object>)sha) r.GodotSha256[kv.Key] = (string)kv.Value;
            return r;
        }

        static string Str(Dictionary<string, object> d, string key, string def)
        {
            object v;
            return d.TryGetValue(key, out v) && v != null ? v.ToString() : def;
        }

        public string MinPythonText { get { return MinPython[0] + "." + MinPython[1]; } }
    }

    public class GameInfo
    {
        public string Path = "";
        public string Source = "";          // "steam", "browse", ""
        public bool Found;                  // JustCause3.exe and archives_win64 are there
        public bool Supported;              // the exe is the build the mod supports
        public long Timestamp;
        public bool Writable;
        public string Workspace = "";       // <Path>\workspace
        public string WorkspaceKind = "";   // "none", "installed", "git", "other"
        public string Problem = "";         // words for the page; "" = fine
    }

    public class GodotInfo
    {
        public bool Found;
        public string Folder = "";
        public string Source = "";          // where the files are: a folder or a zip
        public bool HashKnown;              // the release pins hashes
        public bool HashOk;
        public List<string> Missing = new List<string>();
        public string Problem = "";
    }

    public class PythonInfo
    {
        public string Exe = "";
        public string From = "";            // "py launcher", "registry", "PATH", "browse"
        public bool Runs;
        public int Major, Minor, Patch, Bits;
        public bool HasVenv;
        public bool Usable;                 // runs, 64-bit, new enough, has venv
        public string Problem = "";
        public string VersionText { get { return Runs ? Major + "." + Minor + "." + Patch + ", " + Bits + "-bit" : "does not run"; } }
    }

    public static class Locators
    {
        // ---------------------------------------------------------------- the game
        public static string SteamRoot()
        {
            string[][] places = new string[][] {
                new string[] { "HKCU", @"Software\Valve\Steam", "SteamPath" },
                new string[] { "HKLM32", @"SOFTWARE\Valve\Steam", "InstallPath" },
                new string[] { "HKLM64", @"SOFTWARE\Valve\Steam", "InstallPath" } };
            foreach (string[] p in places)
            {
                try
                {
                    RegistryKey hive = p[0] == "HKCU" ? RegistryKey.OpenBaseKey(RegistryHive.CurrentUser, RegistryView.Default)
                        : RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, p[0] == "HKLM32" ? RegistryView.Registry32 : RegistryView.Registry64);
                    using (hive)
                    using (RegistryKey k = hive.OpenSubKey(p[1]))
                    {
                        string v = k == null ? null : k.GetValue(p[2]) as string;
                        if (!string.IsNullOrEmpty(v) && Directory.Exists(v)) return System.IO.Path.GetFullPath(v);
                    }
                }
                catch (Exception) { }
            }
            return null;
        }

        // Every Steam library of this PC (the Steam folder itself is one), from steamapps\libraryfolders.vdf. Both formats: the
        // current one ("0" { "path" "..." }) and the old one ("1" "D:\\Lib").
        public static List<string> SteamLibraries(string steamRoot)
        {
            var libs = new List<string>();
            libs.Add(steamRoot);
            string file = System.IO.Path.Combine(steamRoot, "steamapps", "libraryfolders.vdf");
            if (!File.Exists(file)) return libs;
            try
            {
                var root = Vdf.Get(Vdf.Parse(File.ReadAllText(file)), "libraryfolders") as Dictionary<string, object>;
                if (root == null) return libs;
                foreach (var kv in root)
                {
                    int index;
                    if (!int.TryParse(kv.Key, out index)) continue;
                    string path = kv.Value as string ?? Vdf.GetString(kv.Value, "path");
                    if (string.IsNullOrEmpty(path)) continue;
                    path = path.Replace('/', '\\');
                    bool seen = false;
                    foreach (string l in libs) if (string.Equals(l.TrimEnd('\\'), path.TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) seen = true;
                    if (!seen) libs.Add(path);
                }
            }
            catch (Exception) { }
            return libs;
        }

        // The game's folder as Steam knows it (the app manifest's installdir), or null.
        public static string FindGameInSteam(string steamRoot, string appId)
        {
            if (steamRoot == null) return null;
            foreach (string lib in SteamLibraries(steamRoot))
            {
                string manifest = System.IO.Path.Combine(lib, "steamapps", "appmanifest_" + appId + ".acf");
                if (!File.Exists(manifest)) continue;
                try
                {
                    string dir = Vdf.GetString(Vdf.Parse(File.ReadAllText(manifest)), "AppState", "installdir");
                    if (string.IsNullOrEmpty(dir)) continue;
                    string path = System.IO.Path.Combine(lib, "steamapps", "common", dir);
                    if (Directory.Exists(path)) return path;
                }
                catch (Exception) { }
            }
            return null;
        }

        // TimeDateStamp of a PE file's header; 0 when it is not one.
        public static long PeTimestamp(string file)
        {
            try
            {
                using (var f = File.OpenRead(file))
                using (var r = new BinaryReader(f))
                {
                    if (f.Length < 0x40 || r.ReadUInt16() != 0x5A4D) return 0;
                    f.Position = 0x3C;
                    uint pe = r.ReadUInt32();
                    if (pe + 12 > f.Length) return 0;
                    f.Position = pe;
                    if (r.ReadUInt32() != 0x00004550) return 0;
                    f.Position = pe + 8;
                    return r.ReadUInt32();
                }
            }
            catch (Exception) { return 0; }
        }

        public static GameInfo CheckGame(string path, Release rel, string source)
        {
            var g = new GameInfo();
            g.Source = source;
            if (string.IsNullOrEmpty(path))
            {
                g.Problem = "Just Cause 3 was not found through Steam. Point to its folder.";
                return g;
            }
            // The player may point at the exe, at the workspace folder, or at the game folder.
            if (File.Exists(path)) path = System.IO.Path.GetDirectoryName(path);
            if (string.Equals(System.IO.Path.GetFileName(path.TrimEnd('\\')), "workspace", StringComparison.OrdinalIgnoreCase)
                && File.Exists(System.IO.Path.Combine(System.IO.Path.GetDirectoryName(path.TrimEnd('\\')), "JustCause3.exe")))
                path = System.IO.Path.GetDirectoryName(path.TrimEnd('\\'));
            g.Path = System.IO.Path.GetFullPath(path);
            g.Workspace = System.IO.Path.Combine(g.Path, "workspace");
            string exe = System.IO.Path.Combine(g.Path, "JustCause3.exe");
            g.Found = File.Exists(exe) && Directory.Exists(System.IO.Path.Combine(g.Path, "archives_win64"));
            if (!g.Found)
            {
                g.Problem = "This is not a Just Cause 3 folder: it has no JustCause3.exe with an archives_win64 folder beside it.";
                return g;
            }
            g.Timestamp = PeTimestamp(exe);
            g.Supported = g.Timestamp == rel.ExeTimestamp;
            g.Writable = CanWrite(g.Path);
            g.WorkspaceKind = !Directory.Exists(g.Workspace) ? "none"
                : Directory.Exists(System.IO.Path.Combine(g.Workspace, ".git")) ? "git"
                : File.Exists(System.IO.Path.Combine(g.Workspace, "install.json")) ? "installed"
                : Directory.GetFileSystemEntries(g.Workspace).Length == 0 ? "none" : "other";
            if (!g.Supported)
                g.Problem = "JustCause3.exe is not the Steam build the mod supports: its DLL would switch itself off. Update the game through Steam.";
            else if (!g.Writable)
                g.Problem = "This folder cannot be written to with your account.";
            else if (g.WorkspaceKind == "git")
                g.Problem = "The workspace folder here is a developer checkout (git). The installer does not write into it; it can only check it.";
            return g;
        }

        public static GameInfo FindGame(Release rel)
        {
            string path = FindGameInSteam(SteamRoot(), rel.AppId);
            return CheckGame(path, rel, path == null ? "" : "steam");
        }

        // A real write test: creating and deleting a file says more than reading permissions.
        public static bool CanWrite(string folder)
        {
            try
            {
                string probe = System.IO.Path.Combine(folder, "jc3setup-" + Guid.NewGuid().ToString("N") + ".tmp");
                using (File.Create(probe, 1, FileOptions.DeleteOnClose)) { }
                return true;
            }
            catch (Exception) { return false; }
        }

        // ---------------------------------------------------------------- Godot
        public static string Sha256(Stream s)
        {
            using (var h = SHA256.Create())
            {
                var sb = new StringBuilder();
                foreach (byte b in h.ComputeHash(s)) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        // Are Godot's files in this folder (workspace\godot, or a folder the player points at)?
        public static GodotInfo CheckGodotFolder(string folder, Release rel)
        {
            var g = new GodotInfo();
            g.Folder = folder;
            g.Source = folder;
            g.HashKnown = rel.GodotSha256.Count > 0;
            g.HashOk = true;
            foreach (string name in rel.GodotFiles)
            {
                string file = System.IO.Path.Combine(folder, name);
                if (!File.Exists(file))
                {
                    g.Missing.Add(name);
                    continue;
                }
                string want;
                if (rel.GodotSha256.TryGetValue(name, out want))
                    using (var s = File.OpenRead(file))
                        if (!string.Equals(Sha256(s), want, StringComparison.OrdinalIgnoreCase)) g.HashOk = false;
            }
            g.Found = g.Missing.Count == 0;
            if (!g.Found) g.Problem = "Not here: " + string.Join(", ", g.Missing.ToArray());
            else if (!g.HashOk) g.Problem = "These files differ from the official Godot download.";
            return g;
        }

        // What the player pointed at: a folder with the files, one of the exe files, or the zip Godot is downloaded as.
        public static GodotInfo AcceptGodot(string path, Release rel)
        {
            if (Directory.Exists(path)) return CheckGodotFolder(path, rel);
            if (File.Exists(path) && !path.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
                return CheckGodotFolder(System.IO.Path.GetDirectoryName(path), rel);
            var g = new GodotInfo();
            g.Source = path;
            g.HashKnown = rel.GodotSha256.Count > 0;
            g.HashOk = true;
            if (!File.Exists(path))
            {
                g.Problem = "No such file or folder.";
                return g;
            }
            try
            {
                using (ZipArchive zip = ZipFile.OpenRead(path))
                {
                    foreach (string name in rel.GodotFiles)
                    {
                        ZipArchiveEntry entry = FindEntry(zip, name);
                        if (entry == null)
                        {
                            g.Missing.Add(name);
                            continue;
                        }
                        string want;
                        if (rel.GodotSha256.TryGetValue(name, out want))
                            using (Stream s = entry.Open())
                                if (!string.Equals(Sha256(s), want, StringComparison.OrdinalIgnoreCase)) g.HashOk = false;
                    }
                }
            }
            catch (Exception e)
            {
                g.Problem = "This zip cannot be read (" + e.Message + ").";
                return g;
            }
            g.Found = g.Missing.Count == 0;
            if (!g.Found) g.Problem = "This zip does not hold " + string.Join(", ", g.Missing.ToArray()) + ". The right download is the standard Windows 64-bit one.";
            else if (!g.HashOk) g.Problem = "The files in this zip differ from the official Godot download.";
            return g;
        }

        static ZipArchiveEntry FindEntry(ZipArchive zip, string fileName)
        {
            foreach (ZipArchiveEntry e in zip.Entries)
                if (string.Equals(e.Name, fileName, StringComparison.OrdinalIgnoreCase)) return e;
            return null;
        }

        // Puts Godot's files into workspace\godot from what AcceptGodot found (a folder or a zip). Existing files are replaced.
        public static void InstallGodot(GodotInfo from, string workspaceGodot, Release rel)
        {
            Directory.CreateDirectory(workspaceGodot);
            if (Directory.Exists(from.Source))
            {
                foreach (string name in rel.GodotFiles)
                {
                    string src = System.IO.Path.Combine(from.Source, name), dst = System.IO.Path.Combine(workspaceGodot, name);
                    if (!string.Equals(System.IO.Path.GetFullPath(src), System.IO.Path.GetFullPath(dst), StringComparison.OrdinalIgnoreCase))
                        File.Copy(src, dst, true);
                }
                return;
            }
            using (ZipArchive zip = ZipFile.OpenRead(from.Source))
                foreach (string name in rel.GodotFiles)
                {
                    string tmp = System.IO.Path.Combine(workspaceGodot, name + ".part");
                    FindEntry(zip, name).ExtractToFile(tmp, true);
                    string dst = System.IO.Path.Combine(workspaceGodot, name);
                    if (File.Exists(dst)) File.Delete(dst);
                    File.Move(tmp, dst);
                }
        }

        // ---------------------------------------------------------------- Python
        const string ProbeCode = "import sys,struct,json\ntry:\n import venv,ensurepip,ctypes\n ok=True\nexcept Exception:\n ok=False\n"
            + "print('JC3PROBE'+json.dumps({'v':list(sys.version_info[:3]),'bits':struct.calcsize('P')*8,'exe':sys.executable,'venv':ok}))";

        // Runs a program without a window and returns its output; null when it cannot start or takes longer than the limit.
        public static string Run(string exe, string args, int timeoutMs, out int exitCode)
        {
            exitCode = -1;
            try
            {
                var psi = new ProcessStartInfo(exe, args);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                using (Process p = Process.Start(psi))
                {
                    var err = new StringBuilder();
                    p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) err.AppendLine(e.Data); };
                    p.BeginErrorReadLine();
                    var read = p.StandardOutput.ReadToEndAsync();
                    if (!p.WaitForExit(timeoutMs))
                    {
                        try { p.Kill(); } catch (Exception) { }
                        return null;
                    }
                    p.WaitForExit();
                    exitCode = p.ExitCode;
                    return read.Result;
                }
            }
            catch (Exception) { return null; }
        }

        // One candidate, judged by running it (never by its path: the empty Store alias in WindowsApps is a file named python.exe
        // that is no Python, and a real Microsoft Store Python lives behind the same kind of path).
        public static PythonInfo ProbePython(string exe, string from, Release rel)
        {
            var p = new PythonInfo();
            p.Exe = exe;
            p.From = from;
            int code;
            string outText = Run(exe, "-I -c \"exec(" + PyLiteral(ProbeCode) + ")\"", 15000, out code);
            int at = outText == null ? -1 : outText.IndexOf("JC3PROBE", StringComparison.Ordinal);
            if (at < 0)
            {
                p.Problem = "This is not a working Python.";
                return p;
            }
            try
            {
                string json = outText.Substring(at + 8).Trim();
                int nl = json.IndexOf('\n');
                if (nl >= 0) json = json.Substring(0, nl);
                var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
                var v = new List<int>();
                foreach (object o in (IEnumerable)d["v"]) v.Add(Convert.ToInt32(o));
                p.Major = v[0];
                p.Minor = v[1];
                p.Patch = v[2];
                p.Bits = Convert.ToInt32(d["bits"]);
                p.HasVenv = Convert.ToBoolean(d["venv"]);
                string real = d["exe"] as string;
                if (!string.IsNullOrEmpty(real)) p.Exe = real;
                p.Runs = true;
            }
            catch (Exception)
            {
                p.Problem = "This is not a working Python.";
                return p;
            }
            bool newEnough = p.Major > rel.MinPython[0] || (p.Major == rel.MinPython[0] && p.Minor >= rel.MinPython[1]);
            if (p.Bits != 64) p.Problem = "This is a 32-bit Python; the tools need the 64-bit one.";
            else if (!newEnough) p.Problem = "Too old: the tools need Python " + rel.MinPythonText + " or newer.";
            else if (!p.HasVenv) p.Problem = "This Python lacks the venv module (a cut-down install).";
            p.Usable = p.Problem == "";
            return p;
        }

        // The probe as one Python string literal without double quotes, so it survives the command line unchanged.
        static string PyLiteral(string code)
        {
            return "'" + code.Replace("\\", "\\\\").Replace("'", "\\'").Replace("\n", "\\n") + "'";
        }

        // Every Python on this PC we can find: the py launcher's list, the registry, PATH. Each is run once; doubles are dropped.
        public static List<PythonInfo> FindPythons(Release rel)
        {
            var candidates = new List<string[]>();
            int code;
            string list = Run("py.exe", "-0p", 10000, out code);
            if (list != null)
                foreach (string line in list.Split('\n'))
                {
                    int at = line.IndexOf(":\\", StringComparison.Ordinal);
                    if (at > 0) candidates.Add(new string[] { line.Substring(at - 1).Trim(), "py launcher" });
                }
            foreach (RegistryHive hive in new RegistryHive[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
                foreach (RegistryView view in new RegistryView[] { RegistryView.Registry64, RegistryView.Registry32 })
                {
                    try
                    {
                        using (RegistryKey root = RegistryKey.OpenBaseKey(hive, view))
                        using (RegistryKey core = root.OpenSubKey(@"Software\Python\PythonCore"))
                        {
                            if (core == null) continue;
                            foreach (string ver in core.GetSubKeyNames())
                                using (RegistryKey ip = core.OpenSubKey(ver + @"\InstallPath"))
                                {
                                    if (ip == null) continue;
                                    string exe = ip.GetValue("ExecutablePath") as string;
                                    string dir = ip.GetValue(null) as string;
                                    if (string.IsNullOrEmpty(exe) && !string.IsNullOrEmpty(dir)) exe = System.IO.Path.Combine(dir, "python.exe");
                                    if (!string.IsNullOrEmpty(exe)) candidates.Add(new string[] { exe, "registry" });
                                }
                        }
                    }
                    catch (Exception) { }
                }
            foreach (string dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
            {
                if (dir.Trim() == "") continue;
                try
                {
                    string exe = System.IO.Path.Combine(dir.Trim().Trim('"'), "python.exe");
                    if (File.Exists(exe)) candidates.Add(new string[] { exe, "PATH" });
                }
                catch (Exception) { }
            }
            var found = new List<PythonInfo>();
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var tried = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string[] c in candidates)
            {
                if (!tried.Add(c[0]) || !File.Exists(c[0])) continue;
                PythonInfo p = ProbePython(c[0], c[1], rel);
                if (p.Runs && seen.Add(p.Exe)) found.Add(p);
            }
            found.Sort(delegate(PythonInfo a, PythonInfo b)
            {
                if (a.Usable != b.Usable) return a.Usable ? -1 : 1;
                int va = a.Major * 1000 + a.Minor, vb = b.Major * 1000 + b.Minor;
                return vb.CompareTo(va);
            });
            return found;
        }
    }
}
