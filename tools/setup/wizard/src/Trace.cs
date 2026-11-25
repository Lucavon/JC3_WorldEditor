// Timing marks for finding where the wizard waits (set JC3_SETUP_TRACE to a file; tools/setup/wizard/clickthrough.py does). Nothing
// is written without the variable.
using System;
using System.IO;

namespace Jc3Setup
{
    public static class Trace
    {
        static readonly string file = Environment.GetEnvironmentVariable("JC3_SETUP_TRACE");
        static readonly object gate = new object();

        public static void Line(string what)
        {
            if (string.IsNullOrEmpty(file)) return;
            lock (gate)
            {
                try { File.AppendAllText(file, DateTime.Now.ToString("HH:mm:ss.fff") + " " + what + "\r\n"); }
                catch (Exception) { }
            }
        }
    }
}
