// The wizard's locators on built folders: a stand-in Steam with two libraries, game folders, Godot zips, stand-in Pythons.
// Built and run by tools/setup/wizard/build.py --test. Reads nothing of the real game or Steam; the last test looks for the
// real Pythons of this PC only to see that the search itself holds.
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Text;

namespace Jc3Setup
{
    static class LocatorTests
    {
        static int checks, fails;
        static string root;

        static void Check(bool ok, string what)
        {
            checks++;
            if (!ok) fails++;
            Console.WriteLine((ok ? "  ok   " : "  FAIL ") + what);
        }

        static string Put(string path, byte[] data)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            File.WriteAllBytes(path, data);
            return path;
        }

        static string Put(string path, string text)
        {
            return Put(path, Encoding.UTF8.GetBytes(text));
        }

        // The smallest thing with a PE header: MZ, e_lfanew, "PE", machine, section count, link time.
        static byte[] FakeExe(uint timestamp)
        {
            var b = new byte[0x40 + 80];
            b[0] = (byte)'M';
            b[1] = (byte)'Z';
            b[0x3C] = 0x40;
            b[0x40] = (byte)'P';
            b[0x41] = (byte)'E';
            BitConverter.GetBytes((ushort)0x8664).CopyTo(b, 0x44);
            BitConverter.GetBytes(timestamp).CopyTo(b, 0x48);
            return b;
        }

        static Release Rel()
        {
            var r = new Release();
            r.Version = "test";
            r.AppId = "225540";
            r.ExeTimestamp = 1468490780;
            r.GodotFiles = new string[] { "Godot_v4.7.2-stable_win64.exe", "Godot_v4.7.2-stable_win64_console.exe" };
            r.MinPython = new int[] { 3, 13 };
            return r;
        }

        static string MakeGame(string path, uint timestamp)
        {
            Put(Path.Combine(path, "JustCause3.exe"), FakeExe(timestamp));
            Directory.CreateDirectory(Path.Combine(path, "archives_win64"));
            return path;
        }

        static void TestVdf()
        {
            Console.WriteLine("VDF");
            var d = Vdf.Parse("\"a\"\n{\n\t\"k\"\t\t\"v \\\"q\\\" c:\\\\x\"\n\t\"B\" { \"n\" \"1\" } // note\n \"k2\" \"2\"\n}\n");
            Check(Vdf.GetString(d, "A", "K") == "v \"q\" c:\\x", "escapes, and keys ignore case");
            Check(Vdf.GetString(d, "a", "b", "n") == "1", "nested");
            Check(Vdf.Get(d, "a", "k", "x") == null && Vdf.Get(d, "zz") == null, "a missing step is null");
            Check(Vdf.Get(Vdf.Parse("\"a\" { \"b\" {"), "a", "b") != null, "a cut-off file keeps what was read");
        }

        static void TestSteam()
        {
            Console.WriteLine("Steam libraries");
            string steam = Path.Combine(root, "Steam"), lib2 = Path.Combine(root, "Lib Two"), lib3 = Path.Combine(root, "Old");
            Put(Path.Combine(steam, "steamapps", "libraryfolders.vdf"),
                "\"libraryfolders\"\n{\n\t\"contentstatsid\" \"1\"\n\t\"0\"\n\t{\n\t\t\"path\"\t\"" + steam.Replace("\\", "\\\\") + "\"\n\t}\n\t\"1\"\n\t{\n\t\t\"path\"\t\""
                + lib2.Replace("\\", "\\\\") + "\"\n\t\t\"apps\" { \"225540\" \"1\" }\n\t}\n\t\"2\" \"" + lib3.Replace("\\", "\\\\") + "\"\n}\n");
            List<string> libs = Locators.SteamLibraries(steam);
            Check(libs.Count == 3 && libs[0] == steam && libs[1] == lib2 && libs[2] == lib3, "the Steam folder, a library of the current format, one of the old format");
            Check(Locators.FindGameInSteam(steam, "225540") == null, "no app manifest: not found");
            Put(Path.Combine(lib2, "steamapps", "appmanifest_225540.acf"), "\"AppState\"\n{\n\t\"appid\" \"225540\"\n\t\"installdir\" \"Just Cause 3\"\n}\n");
            Check(Locators.FindGameInSteam(steam, "225540") == null, "a manifest without the folder: not found");
            string game = MakeGame(Path.Combine(lib2, "steamapps", "common", "Just Cause 3"), 1468490780);
            Check(Locators.FindGameInSteam(steam, "225540") == game, "found in the second library by its manifest's installdir");
            Check(Locators.FindGameInSteam(null, "225540") == null, "no Steam: not found");
            Check(Locators.SteamLibraries(Path.Combine(root, "nosteam")).Count == 1, "no libraryfolders.vdf: only the folder itself");
        }

        static void TestGame()
        {
            Console.WriteLine("Game folder");
            Release rel = Rel();
            string game = MakeGame(Path.Combine(root, "g1", "Just Cause 3"), 1468490780);
            GameInfo g = Locators.CheckGame(game, rel, "browse");
            Check(g.Found && g.Supported && g.Writable && g.WorkspaceKind == "none" && g.Problem == "", "a good folder");
            Check(g.Workspace == Path.Combine(game, "workspace"), "the workspace is <game>\\workspace");
            Check(Locators.CheckGame(Path.Combine(game, "JustCause3.exe"), rel, "browse").Path == game, "pointing at the exe gives its folder");
            Directory.CreateDirectory(Path.Combine(game, "workspace"));
            Check(Locators.CheckGame(Path.Combine(game, "workspace"), rel, "browse").Path == game, "pointing at the workspace gives the game folder");
            Check(Locators.CheckGame(game, rel, "").WorkspaceKind == "none", "an empty workspace folder is a new install");
            Put(Path.Combine(game, "workspace", "notes.txt"), "x");
            Check(Locators.CheckGame(game, rel, "").WorkspaceKind == "other", "a workspace we did not make");
            Put(Path.Combine(game, "workspace", "install.json"), "{}");
            Check(Locators.CheckGame(game, rel, "").WorkspaceKind == "installed", "an install of ours");
            Directory.CreateDirectory(Path.Combine(game, "workspace", ".git"));
            g = Locators.CheckGame(game, rel, "");
            Check(g.WorkspaceKind == "git" && g.Problem != "", "a developer checkout is named as one");
            g = Locators.CheckGame(MakeGame(Path.Combine(root, "g2"), 1468490781), rel, "");
            Check(g.Found && !g.Supported && g.Problem != "", "another build of the exe");
            Put(Path.Combine(root, "g3", "JustCause3.exe"), FakeExe(1468490780));
            g = Locators.CheckGame(Path.Combine(root, "g3"), rel, "");
            Check(!g.Found && g.Problem != "", "an exe without archives_win64 is not the game folder");
            Check(!Locators.CheckGame(null, rel, "").Found, "nothing to check");
            Check(Locators.PeTimestamp(Put(Path.Combine(root, "x.bin"), "MZ")) == 0 && Locators.PeTimestamp(Path.Combine(root, "none")) == 0, "not a PE file: 0");
        }

        static void Zip(string zipPath, string folderInZip, string[] names)
        {
            if (File.Exists(zipPath)) File.Delete(zipPath);
            using (ZipArchive z = ZipFile.Open(zipPath, ZipArchiveMode.Create))
                foreach (string n in names)
                    using (var w = new StreamWriter(z.CreateEntry(folderInZip + n).Open())) w.Write("godot:" + n);
        }

        static void TestGodot()
        {
            Console.WriteLine("Godot");
            Release rel = Rel();
            string dir = Path.Combine(root, "godot_dl");
            Put(Path.Combine(dir, rel.GodotFiles[0]), "godot:" + rel.GodotFiles[0]);
            GodotInfo g = Locators.CheckGodotFolder(dir, rel);
            Check(!g.Found && g.Missing.Count == 1 && g.Missing[0] == rel.GodotFiles[1], "one file missing is named");
            Put(Path.Combine(dir, rel.GodotFiles[1]), "godot:" + rel.GodotFiles[1]);
            Check(Locators.CheckGodotFolder(dir, rel).Found, "both files: found");
            Check(Locators.AcceptGodot(Path.Combine(dir, rel.GodotFiles[0]), rel).Found, "pointing at one exe takes its folder");
            string zip = Path.Combine(root, "Godot_v4.7.2-stable_win64.exe.zip");
            Zip(zip, "", rel.GodotFiles);
            Check(Locators.AcceptGodot(zip, rel).Found, "the zip as it is downloaded");
            Zip(zip, "some folder/", rel.GodotFiles);
            g = Locators.AcceptGodot(zip, rel);
            Check(g.Found, "a zip with the files in a folder");
            string target = Path.Combine(root, "ws", "godot");
            Locators.InstallGodot(g, target, rel);
            Check(File.ReadAllText(Path.Combine(target, rel.GodotFiles[1])) == "godot:" + rel.GodotFiles[1] && Directory.GetFiles(target).Length == 2, "installed from the zip, nothing left over");
            Locators.InstallGodot(Locators.CheckGodotFolder(dir, rel), target, rel);
            Check(Locators.CheckGodotFolder(target, rel).Found, "installed from a folder, over the files that were there");
            Zip(zip, "", new string[] { "Godot_v4.3-stable_win64.exe" });
            g = Locators.AcceptGodot(zip, rel);
            Check(!g.Found && g.Problem.Contains("does not hold"), "another version's zip is refused with the reason");
            Check(!Locators.AcceptGodot(Put(Path.Combine(root, "bad.zip"), "not a zip"), rel).Found, "a broken zip is refused");
            Check(!Locators.AcceptGodot(Path.Combine(root, "nothing.zip"), rel).Found, "no such file");
            rel.GodotSha256[rel.GodotFiles[0]] = new string('0', 64);
            g = Locators.CheckGodotFolder(dir, rel);
            Check(g.Found && g.HashKnown && !g.HashOk && g.Problem != "", "pinned hash: other bytes are noticed");
            using (var s = File.OpenRead(Path.Combine(dir, rel.GodotFiles[0]))) rel.GodotSha256[rel.GodotFiles[0]] = Locators.Sha256(s);
            Check(Locators.CheckGodotFolder(dir, rel).HashOk, "pinned hash: the right bytes pass");
        }

        // A stand-in interpreter: a .cmd that answers the probe the way a Python of that kind would.
        static string FakePython(string name, string answer)
        {
            return Put(Path.Combine(root, "py", name + ".cmd"), "@echo off\r\necho JC3PROBE" + answer + "\r\n");
        }

        static void TestPython()
        {
            Console.WriteLine("Python");
            Release rel = Rel();
            PythonInfo p = Locators.ProbePython(FakePython("good", "{\"v\":[3,13,2],\"bits\":64,\"exe\":\"C:\\\\Py\\\\python.exe\",\"venv\":true}"), "browse", rel);
            Check(p.Runs && p.Usable && p.Exe == "C:\\Py\\python.exe" && p.VersionText == "3.13.2, 64-bit", "a good one; its own path is taken");
            p = Locators.ProbePython(FakePython("newer", "{\"v\":[4,0,0],\"bits\":64,\"exe\":\"x\",\"venv\":true}"), "", rel);
            Check(p.Usable, "a newer major version passes");
            p = Locators.ProbePython(FakePython("old", "{\"v\":[3,12,9],\"bits\":64,\"exe\":\"x\",\"venv\":true}"), "", rel);
            Check(p.Runs && !p.Usable && p.Problem.Contains("3.13"), "too old, with the version that is needed");
            p = Locators.ProbePython(FakePython("x86", "{\"v\":[3,13,2],\"bits\":32,\"exe\":\"x\",\"venv\":true}"), "", rel);
            Check(!p.Usable && p.Problem.Contains("32-bit"), "32-bit");
            p = Locators.ProbePython(FakePython("novenv", "{\"v\":[3,13,2],\"bits\":64,\"exe\":\"x\",\"venv\":false}"), "", rel);
            Check(!p.Usable && p.Problem.Contains("venv"), "no venv module");
            p = Locators.ProbePython(Put(Path.Combine(root, "py", "stub.cmd"), "@echo Python was not found; run without arguments to install from the Microsoft Store\r\n@exit /b 9009\r\n"), "", rel);
            Check(!p.Runs && !p.Usable, "the Store's empty alias is not a Python");
            p = Locators.ProbePython(Path.Combine(root, "py", "none.exe"), "", rel);
            Check(!p.Runs && p.VersionText == "does not run", "a file that is not there");
            List<PythonInfo> all = Locators.FindPythons(rel);
            bool sorted = true;
            for (int i = 1; i < all.Count; i++) if (all[i].Usable && !all[i - 1].Usable) sorted = false;
            Check(sorted, "the real search ran (" + all.Count + " found here), usable ones first");
        }

        static int Main()
        {
            root = Path.Combine(Path.GetTempPath(), "jc3_wizard_tests_" + Guid.NewGuid().ToString("N").Substring(0, 8));
            Directory.CreateDirectory(root);
            try
            {
                TestVdf();
                TestSteam();
                TestGame();
                TestGodot();
                TestPython();
            }
            catch (Exception e)
            {
                fails++;
                Console.WriteLine("  FAIL an exception stopped the run: " + e);
            }
            finally
            {
                try { Directory.Delete(root, true); } catch (Exception) { }
            }
            Console.WriteLine(checks + " checks, " + fails + " failed");
            return fails > 0 ? 1 : 0;
        }
    }
}
