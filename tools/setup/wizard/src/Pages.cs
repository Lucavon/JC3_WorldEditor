// The wizard's steps (docs/work-plans/installer.md section 5). The three here are the ones that run before any Python tool can:
// find the game, find Godot, find Python. A check that fails says what is wrong and what to do; it blocks only where going on
// is impossible (no game folder, no Python to run the rest with).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

namespace Jc3Setup
{
    // Step 1: the player's Just Cause 3 folder. The editor always goes into <that folder>\workspace.
    class GamePage : StepPage
    {
        public GamePage()
        {
            RailTitle = "Just Cause 3";
            Heading = "Just Cause 3";
        }

        public override bool CanGoOn
        {
            get { GameInfo g = Wizard.Session.Game; return g != null && g.Found && g.Writable && g.WorkspaceKind != "git"; }
        }

        public override void Open()
        {
            Session s = Wizard.Session;
            if (s.Game == null)
                s.Game = s.GameArg != null ? Locators.CheckGame(s.GameArg, s.Release, "browse") : Locators.FindGame(s.Release);
            Fill();
        }

        void Fill()
        {
            GameInfo g = Wizard.Session.Game;
            icon = g.Found ? IconOf(Path.Combine(g.Path, "JustCause3.exe")) : null;
            Begin();
            Para("The editor lives inside the game's own folder, in a folder named workspace. Nothing of the game itself is changed: "
                + "the game's exe and its archives are only read.");
            if (!g.Found)
            {
                State = StepState.Bad;
                Status(StepState.Bad, g.Problem, g.Path == "" ? null : g.Path);
            }
            else
            {
                Status(StepState.Ok, g.Source == "steam" ? "Found through Steam" : "Found", g.Path);
                Status(g.Supported ? StepState.Ok : StepState.Warn, g.Supported ? "The Steam build the mod supports."
                    : "JustCause3.exe is another build than the one the mod supports: its DLL would switch itself off. Update the game through Steam.");
                Status(g.Writable ? StepState.Ok : StepState.Bad, g.Writable ? "Your account can write here." : "Your account cannot write into this folder.");
                switch (g.WorkspaceKind)
                {
                    case "none": Status(StepState.Ok, "A new install. The editor goes into the folder below", g.Workspace); break;
                    case "installed": Status(StepState.Ok, "The editor is installed here already: this run updates or repairs it. Your projects and settings stay."); break;
                    case "git": Status(StepState.Bad, "The workspace folder here is a developer checkout (git). The installer never writes into one."); break;
                    default: Status(StepState.Warn, "There is a workspace folder here that this installer did not make. Its files with the same names would be replaced."); break;
                }
                State = !g.Writable || g.WorkspaceKind == "git" ? StepState.Bad : !g.Supported || g.WorkspaceKind == "other" ? StepState.Warn : StepState.Ok;
            }
            Gap(8);
            Action(g.Found ? "Use another folder\u2026" : "Point to the Just Cause 3 folder\u2026", delegate
            {
                FolderPicker.Pick(Wizard, "The folder that holds JustCause3.exe", g.Path, delegate(string picked)
                {
                    if (picked == null) return;
                    Wizard.Session.Game = Locators.CheckGame(picked, Wizard.Session.Release, "browse");
                    Wizard.Session.Godot = null;
                    Fill();
                });
            });
            Action("Look in Steam again", delegate
            {
                Wizard.Session.Game = Locators.FindGame(Wizard.Session.Release);
                Wizard.Session.Godot = null;
                Fill();
            });
            End();
        }
    }

    // Step 2: Godot, which has no installer of its own: one zip with two exe files. They belong in workspace\godot.
    class GodotPage : StepPage
    {
        public GodotPage()
        {
            RailTitle = "Godot";
            Heading = "Godot";
        }

        string Target { get { return Path.Combine(Wizard.Session.Game.Workspace, "godot"); } }

        public override void Open()
        {
            Session s = Wizard.Session;
            if (s.Godot == null || !s.Godot.Found) s.Godot = Locators.CheckGodotFolder(Target, s.Release);
            Fill(null);
        }

        void Fill(string refused)
        {
            Session s = Wizard.Session;
            GodotInfo g = s.Godot;
            string first = s.Release.GodotFiles.Length > 0 ? s.Release.GodotFiles[0] : "";
            icon = g.Found && Directory.Exists(g.Source) ? IconOf(Path.Combine(g.Source, first)) : null;
            Begin();
            Para("The editor runs on Godot, a free game engine. Godot has no installer: it is one zip with two files, and the editor "
                + "needs exactly this version of it.");
            if (g.Found && string.Equals(g.Source, Target, StringComparison.OrdinalIgnoreCase))
            {
                State = g.HashOk ? StepState.Ok : StepState.Warn;
                Status(State, g.HashOk ? (g.HashKnown ? "Godot is installed (the official files)" : "Godot is installed") : "The files differ from the official download", Target);
            }
            else if (g.Found)
            {
                State = g.HashOk ? StepState.Ok : StepState.Warn;
                Status(State, "Found" + (g.HashOk ? "" : ", but the files differ from the official download") + ". The install copies them", g.Source + " \u2192 " + Target);
            }
            else
            {
                State = StepState.Bad;
                Status(StepState.Bad, "Not found", Target);
                Status(StepState.Pending, "Needed: " + string.Join(" and ", s.Release.GodotFiles));
            }
            if (refused != null) Status(StepState.Bad, refused);
            Gap(8);
            Action("Open Godot's download page", delegate { OpenUrl("https://godotengine.org/download/archive/"); });
            Action("I have it: point to the zip\u2026", delegate
            {
                FolderPicker.PickFile(Wizard, "The Godot download (zip) or one of its exe files", "Godot download (*.zip;*.exe)", "*.zip;*.exe",
                    delegate(string picked) { if (picked != null) Take(picked); });
            });
            Action("\u2026or to the folder it is in", delegate
            {
                FolderPicker.Pick(Wizard, "The folder that holds " + first, null, delegate(string picked) { if (picked != null) Take(picked); });
            });
            Action("Check again", delegate
            {
                s.Godot = Locators.CheckGodotFolder(Target, s.Release);
                Fill(null);
            });
            if (!g.Found)
            {
                Gap(10);
                Para("You can go on without it: everything else installs, but the editor cannot start until Godot is there.");
            }
            End();
        }

        void Take(string path)
        {
            GodotInfo g = Locators.AcceptGodot(path, Wizard.Session.Release);
            if (g.Found)
            {
                Wizard.Session.Godot = g;
                Fill(null);
            }
            else
            {
                Fill(path + ": " + g.Problem);
            }
        }

        static void OpenUrl(string url)
        {
            try { Process.Start(url); } catch (Exception) { }
        }
    }

    // Step 3: Python. Every other check and the whole build run on it, so this step cannot be skipped.
    class PythonPage : StepPage
    {
        List<PythonInfo> found;
        OptionList list;

        public PythonPage()
        {
            RailTitle = "Python";
            Heading = "Python";
        }

        public override bool CanGoOn { get { PythonInfo p = Wizard.Session.Python; return p != null && p.Usable; } }

        public override void Open()
        {
            if (found == null) Search();
            Fill(null);
        }

        void Search()
        {
            Cursor old = Wizard.Cursor;
            Wizard.Cursor = Cursors.WaitCursor;
            try
            {
                found = Locators.FindPythons(Wizard.Session.Release);
                PythonInfo keep = Wizard.Session.Python;
                if (keep != null && keep.From == "browse") found.Insert(0, keep);
                else Wizard.Session.Python = found.Count > 0 && found[0].Usable ? found[0] : null;
            }
            finally { Wizard.Cursor = old; }
        }

        void Fill(string refused)
        {
            Session s = Wizard.Session;
            icon = s.Python != null ? IconOf(s.Python.Exe) : null;
            Begin();
            Para("The editor's tools are written in Python. They need Python " + s.Release.MinPythonText + " or newer, 64-bit. "
                + "The installer makes its own private copy of the packages it needs; the Python you choose is not changed.");
            if (s.Python != null && s.Python.Usable)
            {
                State = StepState.Ok;           // the selected row of the list below says which one; no second row with the same path
            }
            else
            {
                State = StepState.Bad;
                Status(StepState.Bad, found.Count == 0 ? "No Python was found on this PC." : "None of the Pythons found here can be used.");
            }
            if (refused != null) Status(StepState.Bad, refused);
            if (found.Count > 0)
            {
                list = new OptionList();
                foreach (PythonInfo p in found)
                {
                    var o = new OptionItem();
                    o.Title = "Python " + p.VersionText;
                    o.Badge = p.Usable ? "found by " + p.From : p.Problem;
                    o.Detail = p.Exe;
                    o.Enabled = p.Usable;
                    o.Tag = p;
                    list.Items.Add(o);
                    if (p == s.Python) list.Selected = list.Items.Count - 1;
                }
                list.SelectedChanged += delegate
                {
                    s.Python = (PythonInfo)list.Items[list.Selected].Tag;
                    Fill(null);
                };
                AddBlock(list, Ui.S(4), Ui.S(12));
            }
            Gap(4);
            Action("Point to python.exe\u2026", delegate
            {
                FolderPicker.PickFile(Wizard, "python.exe", "Python (python.exe)", "python.exe", delegate(string picked)
                {
                    if (picked == null) return;
                    PythonInfo p = Locators.ProbePython(picked, "browse", s.Release);
                    if (!p.Usable)
                    {
                        Fill(picked + ": " + p.Problem);
                        return;
                    }
                    found.RemoveAll(delegate(PythonInfo x) { return string.Equals(x.Exe, p.Exe, StringComparison.OrdinalIgnoreCase); });
                    found.Insert(0, p);
                    s.Python = p;
                    Fill(null);
                });
            });
            Action("Open python.org's download page", delegate { try { Process.Start("https://www.python.org/downloads/windows/"); } catch (Exception) { } });
            Action("Look again", delegate
            {
                Search();
                Fill(null);
            });
            End();
        }
    }
}
