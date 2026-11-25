// Valve's KeyValues text (libraryfolders.vdf, appmanifest_*.acf) as nested dictionaries. Keys ignore case; a key seen twice: the last wins.
// The Python tools have the same reader (tools/setup/doctor.py vdf_parse); this one exists because the wizard must find the game before
// any Python is known. C# 5 only: the wizard is built with the compiler that is part of Windows (tools/setup/wizard/build.py).
using System;
using System.Collections.Generic;
using System.Text;

namespace Jc3Setup
{
    public static class Vdf
    {
        public static Dictionary<string, object> Parse(string text)
        {
            var root = new Dictionary<string, object>(StringComparer.OrdinalIgnoreCase);
            var stack = new Stack<Dictionary<string, object>>();
            stack.Push(root);
            string key = null;
            int i = 0, n = text.Length;
            while (i < n)
            {
                char c = text[i];
                if (c == '/' && i + 1 < n && text[i + 1] == '/')
                {
                    while (i < n && text[i] != '\n') i++;
                }
                else if (c == '{')
                {
                    var d = new Dictionary<string, object>(StringComparer.OrdinalIgnoreCase);
                    if (key != null) stack.Peek()[key] = d;
                    stack.Push(d);
                    key = null;
                    i++;
                }
                else if (c == '}')
                {
                    if (stack.Count > 1) stack.Pop();
                    key = null;
                    i++;
                }
                else if (c == '"')
                {
                    var sb = new StringBuilder();
                    i++;
                    while (i < n && text[i] != '"')
                    {
                        if (text[i] == '\\' && i + 1 < n)
                        {
                            char e = text[i + 1];
                            sb.Append(e == 'n' ? '\n' : e == 't' ? '\t' : e);
                            i += 2;
                        }
                        else
                        {
                            sb.Append(text[i]);
                            i++;
                        }
                    }
                    i++;
                    if (key == null) key = sb.ToString();
                    else
                    {
                        stack.Peek()[key] = sb.ToString();
                        key = null;
                    }
                }
                else
                {
                    i++;
                }
            }
            return root;
        }

        // A nested value by key names; null when a step is missing.
        public static object Get(object d, params string[] path)
        {
            foreach (string name in path)
            {
                var dict = d as Dictionary<string, object>;
                if (dict == null || !dict.TryGetValue(name, out d)) return null;
            }
            return d;
        }

        public static string GetString(object d, params string[] path)
        {
            return Get(d, path) as string;
        }
    }
}
