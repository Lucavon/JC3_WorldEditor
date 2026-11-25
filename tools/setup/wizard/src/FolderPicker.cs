// The Windows Vista+ file and folder picker (IFileOpenDialog), reached by plain COM interop. .NET Framework's FolderBrowserDialog is the
// old tree dialog from the XP days; its OpenFileDialog is this dialog but runs it on the window's own thread.
//
// Why a thread of its own: in the first real-window walks the dialog's Show() returned 21 s AFTER its window had closed (trace of
// 2026-11-11: "picker: show" 33.692, window gone at once, "picker: closed" 55.144), on a PC whose picker lists network places:
// Windows lets go of what it enumerated inside Show(). On the window's thread that froze the wizard for those 21 s. So the dialog runs
// on its own STA thread; the chosen path is taken in OnFileOk (before the window closes), the wizard is answered as soon as the
// dialog's window is gone (Cancel included), and the thread finishes its teardown in the background, unseen.
using System;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

namespace Jc3Setup
{
    public static class FolderPicker
    {
        // The folder picker over `owner`; `done` gets the chosen folder, or null when the player cancelled, on the window's thread.
        public static void Pick(Control owner, string title, string start, Action<string> done)
        {
            new PickerJob(owner, title, start, true, null, null, done).Start();
        }

        // The file picker, for one file of the given pattern (e.g. "*.zip;*.exe").
        public static void PickFile(Control owner, string title, string filterName, string filterSpec, Action<string> done)
        {
            new PickerJob(owner, title, null, false, filterName, filterSpec, done).Start();
        }
    }

    [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")] class FileOpenDialogCo { }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct FilterSpec
    {
        [MarshalAs(UnmanagedType.LPWStr)] public string Name;
        [MarshalAs(UnmanagedType.LPWStr)] public string Spec;
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("42f85136-db7e-439c-85f1-e4075d135fc8")]
    interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr parent);
        void SetFileTypes(uint count, [MarshalAs(UnmanagedType.LPArray)] FilterSpec[] specs);
        void SetFileTypeIndex(uint index);
        void GetFileTypeIndex(out uint index);
        void Advise(IFileDialogEvents sink, out uint cookie);
        void Unadvise(uint cookie);
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder(IShellItem item);
        void SetFolder(IShellItem item);
        void GetFolder(out IShellItem item);
        void GetCurrentSelection(out IShellItem item);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string name);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetResult(out IShellItem item);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("973510DB-7D7F-452B-8975-74A85828D354")]
    interface IFileDialogEvents
    {
        [PreserveSig] int OnFileOk(IFileDialog pfd);
        [PreserveSig] int OnFolderChanging(IFileDialog pfd, IShellItem folder);
        [PreserveSig] int OnFolderChange(IFileDialog pfd);
        [PreserveSig] int OnSelectionChange(IFileDialog pfd);
        [PreserveSig] int OnShareViolation(IFileDialog pfd, IShellItem item, out int response);
        [PreserveSig] int OnTypeChange(IFileDialog pfd);
        [PreserveSig] int OnOverwrite(IFileDialog pfd, IShellItem item, out int response);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")]
    interface IShellItem
    {
        void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem item);
        void GetDisplayName(uint sigdn, [MarshalAs(UnmanagedType.LPWStr)] out string name);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("00000114-0000-0000-C000-000000000046")]
    interface IOleWindow
    {
        void GetWindow(out IntPtr hwnd);
        void ContextSensitiveHelp(bool enter);
    }

    [ComVisible(true)]
    class PickerJob : IFileDialogEvents
    {
        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = true)]
        static extern int SHCreateItemFromParsingName(string path, IntPtr pbc, ref Guid riid, out IShellItem item);
        [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
        [DllImport("user32.dll")] static extern bool EnableWindow(IntPtr h, bool enable);

        const uint FOS_PICKFOLDERS = 0x20, FOS_FORCEFILESYSTEM = 0x40, FOS_PATHMUSTEXIST = 0x800, FOS_FILEMUSTEXIST = 0x1000, SIGDN_FILESYSPATH = 0x80058000;

        readonly Control owner;
        readonly IntPtr ownerHandle;
        readonly string title, start, filterName, filterSpec;
        readonly bool folders;
        readonly Action<string> done;
        volatile string chosen;
        IntPtr dialogWindow;          // read by the window's thread, written once by the picker's
        int answered;
        System.Windows.Forms.Timer watch;

        public PickerJob(Control owner, string title, string start, bool folders, string filterName, string filterSpec, Action<string> done)
        {
            this.owner = owner;
            ownerHandle = owner.Handle;
            this.title = title;
            this.start = start;
            this.folders = folders;
            this.filterName = filterName;
            this.filterSpec = filterSpec;
            this.done = done;
        }

        public void Start()
        {
            var t = new Thread(Run);
            t.SetApartmentState(ApartmentState.STA);
            t.IsBackground = true;
            t.Start();
            // The answer for a closed window (Cancel, or OK after OnFileOk) comes from here: the dialog's window is a plain handle, and
            // asking whether it still exists is the only signal Windows gives before Show() returns.
            watch = new System.Windows.Forms.Timer();
            watch.Interval = 100;
            watch.Tick += delegate
            {
                IntPtr h = Interlocked.CompareExchange(ref dialogWindow, IntPtr.Zero, IntPtr.Zero);
                if (h != IntPtr.Zero && !IsWindow(h)) Answer("window gone");
            };
            watch.Start();
        }

        void Run()
        {
            IFileDialog d = null;
            uint cookie = 0;
            try
            {
                d = (IFileDialog)new FileOpenDialogCo();
                uint o;
                d.GetOptions(out o);
                d.SetOptions(o | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | (folders ? FOS_PICKFOLDERS : FOS_FILEMUSTEXIST));
                d.SetTitle(title);
                if (!folders && filterSpec != null)
                {
                    var f = new FilterSpec();
                    f.Name = filterName;
                    f.Spec = filterSpec;
                    d.SetFileTypes(1, new FilterSpec[] { f });
                    d.SetFileTypeIndex(1);
                }
                if (!string.IsNullOrEmpty(start))
                {
                    Guid iid = typeof(IShellItem).GUID;
                    IShellItem si;
                    if (SHCreateItemFromParsingName(start, IntPtr.Zero, ref iid, out si) == 0) d.SetFolder(si);
                }
                d.Advise(this, out cookie);
                Trace.Line("picker: show");
                int shown = d.Show(ownerHandle);
                Trace.Line("picker: Show returned (" + shown + ")");
                if (shown == 0 && chosen == null)
                {
                    IShellItem item;
                    d.GetResult(out item);
                    string path;
                    item.GetDisplayName(SIGDN_FILESYSPATH, out path);
                    chosen = path;
                }
            }
            catch (Exception e)
            {
                Trace.Line("picker: " + e.Message);
            }
            finally
            {
                Answer("Show returned");
                if (d != null)
                {
                    try { if (cookie != 0) d.Unadvise(cookie); } catch (Exception) { }
                    Marshal.ReleaseComObject(d);
                }
                Trace.Line("picker: released");
            }
        }

        // Once: the wizard goes on with the chosen path (null = cancelled), on its own thread.
        void Answer(string why)
        {
            if (Interlocked.Exchange(ref answered, 1) == 1) return;
            string path = chosen;
            try
            {
                owner.BeginInvoke(new MethodInvoker(delegate
                {
                    watch.Stop();
                    watch.Dispose();
                    EnableWindow(ownerHandle, true);          // the dialog disabled its owner; it may give it back only when Show() returns
                    Trace.Line("picker: answered (" + why + ")");
                    done(path);
                }));
            }
            catch (InvalidOperationException) { }             // the wizard has closed meanwhile
        }

        public int OnFileOk(IFileDialog pfd)
        {
            try
            {
                IShellItem item;
                pfd.GetResult(out item);
                string path;
                item.GetDisplayName(SIGDN_FILESYSPATH, out path);
                chosen = path;
            }
            catch (Exception) { }
            return 0;                                         // S_OK: the dialog may close
        }

        public int OnFolderChange(IFileDialog pfd)
        {
            if (Interlocked.CompareExchange(ref dialogWindow, IntPtr.Zero, IntPtr.Zero) == IntPtr.Zero)
            {
                try
                {
                    IntPtr h;
                    ((IOleWindow)pfd).GetWindow(out h);
                    Interlocked.Exchange(ref dialogWindow, h);
                }
                catch (Exception) { }
            }
            return 0;
        }

        public int OnFolderChanging(IFileDialog pfd, IShellItem folder) { return 0; }
        public int OnSelectionChange(IFileDialog pfd) { return 0; }
        public int OnShareViolation(IFileDialog pfd, IShellItem item, out int response) { response = 0; return 0; }
        public int OnTypeChange(IFileDialog pfd) { return 0; }
        public int OnOverwrite(IFileDialog pfd, IShellItem item, out int response) { response = 0; return 0; }
    }
}
