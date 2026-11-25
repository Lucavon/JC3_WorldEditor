// The files this installer carries: one zip, embedded in the exe as a .NET resource (so a code signature added later covers it and
// does not move it, which data appended behind the exe would not survive).
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;

namespace Jc3Setup
{
    public static class Payload
    {
        public const string ResourceName = "payload.zip";

        public static Stream Open()
        {
            return Assembly.GetExecutingAssembly().GetManifestResourceStream(ResourceName);
        }

        public static bool Present { get { using (Stream s = Open()) return s != null; } }

        public static List<string> List()
        {
            var names = new List<string>();
            using (Stream s = Open())
            {
                if (s == null) return names;
                using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
                    foreach (ZipArchiveEntry e in zip.Entries) names.Add(e.FullName);
            }
            return names;
        }

        // One file of the payload as text; null when it is not there.
        public static string ReadText(string entryName)
        {
            using (Stream s = Open())
            {
                if (s == null) return null;
                using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
                {
                    ZipArchiveEntry e = zip.GetEntry(entryName);
                    if (e == null) return null;
                    using (var r = new StreamReader(e.Open(), Encoding.UTF8)) return r.ReadToEnd();
                }
            }
        }

        // Unpacks everything below `dest`. An entry that would land outside it (".." or an absolute path) stops the run:
        // our own payload never has one, so one that does is not ours.
        public static int ExtractAll(string dest, Action<int, int, string> progress)
        {
            string root = Path.GetFullPath(dest).TrimEnd('\\') + "\\";
            int done = 0;
            using (Stream s = Open())
            {
                if (s == null) throw new InvalidOperationException("This installer was built without its files.");
                using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
                {
                    int total = zip.Entries.Count;
                    foreach (ZipArchiveEntry e in zip.Entries)
                    {
                        string target = Path.GetFullPath(Path.Combine(root, e.FullName.Replace('/', '\\')));
                        if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("The installer's files are damaged (" + e.FullName + ").");
                        if (e.FullName.EndsWith("/"))
                        {
                            Directory.CreateDirectory(target);
                        }
                        else
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(target));
                            e.ExtractToFile(target, true);
                        }
                        done++;
                        if (progress != null) progress(done, total, e.FullName);
                    }
                }
            }
            return done;
        }

        // Unpacks the entries `keep` says yes to below `dest`, with the same safety rule as ExtractAll. Returns how many.
        public static int ExtractWhere(string dest, Func<string, bool> keep)
        {
            string root = Path.GetFullPath(dest).TrimEnd('\\') + "\\";
            int n = 0;
            using (Stream s = Open())
            {
                if (s == null) return 0;
                using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
                    foreach (ZipArchiveEntry e in zip.Entries)
                    {
                        if (!keep(e.FullName) || e.FullName.EndsWith("/")) continue;
                        string target = Path.GetFullPath(Path.Combine(root, e.FullName.Replace('/', '\\')));
                        if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("The installer's files are damaged (" + e.FullName + ").");
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        e.ExtractToFile(target, true);
                        n++;
                    }
            }
            return n;
        }

        public static Release LoadRelease()
        {
            string json = ReadText("tools/release/version.json");
            if (json == null) throw new InvalidOperationException("This installer was built without its files (no version.json).");
            return Release.FromJson(json);
        }
    }
}
