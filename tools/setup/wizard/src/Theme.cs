// The wizard's look: colour tokens for light, dark and high contrast, the DPI helpers, the fonts, the window-manager calls, and every
// shape that must sit exactly (docs/work-plans/installer-style.md). Nothing here knows about pages.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Win32;

namespace Jc3Setup
{
    public enum ThemeMode { Light, Dark, HighContrast }
    public enum Visual { Rest, Hover, Pressed, Disabled }

    public class Tokens
    {
        public ThemeMode Mode;
        public Color Base, Layer, Card, LayerStroke, CardStroke, Divider;
        public Color Text, TextSecondary, TextTertiary, TextDisabled;
        public Color ControlFill, ControlHover, ControlPressed, ControlDisabled, ControlStroke, ControlEdge, ControlDisabledStroke;
        public Color HoverText, PressedText;
        public Color Ring, TileFill, TileStroke, NavSelected, NavSelectedText;
        public Color Accent, AccentHover, AccentPressed, AccentEdge, AccentDisabled, OnAccent, OnAccentPressed, OnAccentDisabled;
        public Color Ok, OkOn, Warn, WarnOn, Bad, BadOn;
        public Color FocusOuter, FocusInner;
    }

    public static class Ui
    {
        public static Tokens T;
        public static float Scale = 1f;
        public static float TextScale = 1f;
        public static Font Body, BodySemibold, Small, SmallSemibold, Heading, Mono;
        public static string ForcedTheme;       // --theme, only with the render flags
        public static float ForcedScale;        // --scale, only with the render flags

        public static int S(float px) { return (int)Math.Round(px * Scale, MidpointRounding.AwayFromZero); }

        // An even number of device pixels: a disc with an even diameter has its centre on a pixel edge, so a centred mark is centred exactly.
        public static int Even(float px) { return Math.Max(2, 2 * (int)Math.Round(px * Scale / 2f, MidpointRounding.AwayFromZero)); }

        // A hairline: 1 px at 100 and 150 %, 2 px at 200 %.
        public static int Hair { get { return Math.Max(1, (int)Math.Floor(Scale)); } }

        public static void Load()
        {
            float dpi = 96f;
            using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) dpi = g.DpiX;
            Scale = ForcedScale > 0 ? ForcedScale : dpi / 96f;
            TextScale = Math.Max(1f, Math.Min(2.25f, SystemFonts.MessageBoxFont.SizeInPoints / 9f));
            Fonts();
            T = Theme.Build(Theme.CurrentMode());
        }

        static readonly HashSet<string> families = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        static string Pick(params string[] names)
        {
            if (families.Count == 0)
                using (var c = new InstalledFontCollection())
                    foreach (FontFamily f in c.Families) families.Add(f.Name);
            foreach (string n in names) if (families.Contains(n)) return n;
            return SystemFonts.MessageBoxFont.FontFamily.Name;
        }

        static Font Make(string family, float points)
        {
            return new Font(family, points * 96f / 72f * Scale * TextScale, FontStyle.Regular, GraphicsUnit.Pixel);
        }

        static void Fonts()
        {
            string text = Pick("Segoe UI Variable Text", "Segoe UI");
            string semi = Pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold", "Segoe UI");
            string disp = Pick("Segoe UI Variable Display Semib", "Segoe UI Semibold", "Segoe UI");
            Body = Make(text, 10.5f);
            BodySemibold = Make(semi, 10.5f);
            Small = Make(text, 9f);
            SmallSemibold = Make(semi, 9f);
            Heading = Make(disp, 21f);
            Mono = Make(Pick("Consolas", "Courier New"), 9.5f);
        }

        public static Color Mix(Color a, Color b, float t)
        {
            return Color.FromArgb((int)Math.Round(a.R + (b.R - a.R) * t), (int)Math.Round(a.G + (b.G - a.G) * t), (int)Math.Round(a.B + (b.B - a.B) * t));
        }

        static float Lin(int c) { float s = c / 255f; return s <= 0.03928f ? s / 12.92f : (float)Math.Pow((s + 0.055f) / 1.055f, 2.4f); }
        public static float Lum(Color c) { return 0.2126f * Lin(c.R) + 0.7152f * Lin(c.G) + 0.0722f * Lin(c.B); }
        public static float Contrast(Color a, Color b)
        {
            float x = Lum(a) + 0.05f, y = Lum(b) + 0.05f;
            return x > y ? x / y : y / x;
        }
    }

    public static class Theme
    {
        static Color Hex(int rgb) { return Color.FromArgb((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255); }

        public static ThemeMode CurrentMode()
        {
            if (Ui.ForcedTheme == "light") return ThemeMode.Light;
            if (Ui.ForcedTheme == "dark") return ThemeMode.Dark;
            if (Ui.ForcedTheme == "hc") return ThemeMode.HighContrast;
            if (SystemInformation.HighContrast) return ThemeMode.HighContrast;
            try
            {
                object v = Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "AppsUseLightTheme", 1);
                return v is int && (int)v == 0 ? ThemeMode.Dark : ThemeMode.Light;
            }
            catch (Exception) { return ThemeMode.Light; }
        }

        // The system's own accent ramp: 8 RGBA entries, Light3, Light2, Light1, Base, Dark1, Dark2, Dark3, unused. Null when it is missing.
        static Color[] Palette()
        {
            try
            {
                var b = Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Explorer\Accent", "AccentPalette", null) as byte[];
                if (b == null || b.Length < 32) return null;
                var c = new Color[8];
                for (int i = 0; i < 8; i++) c[i] = Color.FromArgb(b[i * 4], b[i * 4 + 1], b[i * 4 + 2]);
                return c;
            }
            catch (Exception) { return null; }
        }

        public static Tokens Build(ThemeMode mode)
        {
            if (mode == ThemeMode.HighContrast) return HighContrast();
            bool dark = mode == ThemeMode.Dark;
            var t = new Tokens();
            t.Mode = mode;
            t.Base = Hex(dark ? 0x202020 : 0xF3F3F3);
            t.Layer = Hex(dark ? 0x282828 : 0xF9F9F9);
            t.Card = Hex(dark ? 0x323232 : 0xFFFFFF);
            t.LayerStroke = Hex(dark ? 0x1A1A1A : 0xE5E5E5);
            t.CardStroke = Hex(dark ? 0x1D1D1D : 0xE5E5E5);
            t.Divider = Hex(dark ? 0x3F3F3F : 0xEDEDED);
            t.Text = Hex(dark ? 0xFFFFFF : 0x1A1A1A);
            t.TextSecondary = Hex(dark ? 0xCECECE : 0x5D5D5D);
            t.TextTertiary = Hex(dark ? 0x9D9D9D : 0x6B6B6B);
            t.TextDisabled = Hex(dark ? 0x767676 : 0x9F9F9F);
            t.ControlFill = Hex(dark ? 0x353535 : 0xFEFEFE);
            t.ControlHover = Hex(dark ? 0x3C3C3C : 0xF6F6F6);
            t.ControlPressed = Hex(dark ? 0x2F2F2F : 0xF1F1F1);
            t.ControlDisabled = Hex(dark ? 0x2F2F2F : 0xF5F5F5);
            t.ControlStroke = Hex(dark ? 0x424242 : 0xE3E3E3);
            t.ControlEdge = Hex(dark ? 0x3A3A3A : 0xC9C9C9);
            t.ControlDisabledStroke = Hex(dark ? 0x383838 : 0xE8E8E8);
            t.HoverText = t.Text;
            t.PressedText = t.TextSecondary;
            t.Ring = Hex(dark ? 0x9D9D9D : 0x8A8A8A);
            t.TileFill = Hex(dark ? 0x343434 : 0xFFFFFF);
            t.TileStroke = Hex(dark ? 0x1D1D1D : 0xE5E5E5);
            t.NavSelected = Hex(dark ? 0x323232 : 0xE9E9E9);
            t.NavSelectedText = t.Text;
            t.Ok = Hex(dark ? 0x6CCB5F : 0x0F7B0F);
            t.Warn = Hex(dark ? 0xFCE100 : 0x9D5D00);
            t.Bad = Hex(dark ? 0xFF99A4 : 0xC42B1C);
            t.OkOn = t.WarnOn = t.BadOn = dark ? Color.Black : Color.White;
            t.FocusOuter = dark ? Color.White : Hex(0x1A1A1A);
            t.FocusInner = dark ? Color.Black : Color.White;
            // Accent: the system's, unless it would not be readable here; then the Windows default blue.
            Color[] p = Palette();
            Color accent = p != null ? (dark ? p[1] : p[4]) : Hex(dark ? 0x4CC2FF : 0x0067C0);
            if (Ui.Contrast(accent, t.Base) < 3f) accent = Hex(dark ? 0x4CC2FF : 0x0067C0);
            t.Accent = accent;
            t.OnAccent = Ui.Contrast(Color.White, accent) >= Ui.Contrast(Color.Black, accent) ? Color.White : Color.Black;
            t.AccentHover = Ui.Mix(accent, t.Layer, 0.10f);
            t.AccentPressed = Ui.Mix(accent, t.Layer, 0.20f);
            t.AccentEdge = Ui.Mix(accent, Color.Black, dark ? 0.25f : 0.22f);
            t.OnAccentPressed = Ui.Mix(t.OnAccent, accent, 0.25f);
            t.AccentDisabled = Hex(dark ? 0x4A4A4A : 0xC5C5C5);
            t.OnAccentDisabled = Hex(dark ? 0xA8A8A8 : 0xFFFFFF);
            return t;
        }

        // In high contrast every token is a system colour. For a render (--theme hc on a PC that is not in high contrast) the values of
        // the "High Contrast Black" theme stand in, so the render shows what a player in that theme sees.
        static Color Sys(Color system, int forced) { return Ui.ForcedTheme == "hc" ? Hex(forced) : system; }

        static Tokens HighContrast()
        {
            Color window = Sys(SystemColors.Window, 0x000000), text = Sys(SystemColors.WindowText, 0xFFFFFF), gray = Sys(SystemColors.GrayText, 0x3FF23F);
            Color high = Sys(SystemColors.Highlight, 0x1AEBFF), highText = Sys(SystemColors.HighlightText, 0x000000);
            Color face = Sys(SystemColors.Control, 0x000000), faceText = Sys(SystemColors.ControlText, 0xFFFFFF);
            var t = new Tokens();
            t.Mode = ThemeMode.HighContrast;
            t.Base = t.Layer = t.Card = t.TileFill = window;
            t.LayerStroke = t.CardStroke = t.Divider = t.TileStroke = t.Ring = text;
            t.Text = t.TextSecondary = t.TextTertiary = text;
            t.TextDisabled = gray;
            t.ControlFill = t.ControlDisabled = face;
            t.ControlHover = t.ControlPressed = high;
            t.ControlStroke = t.ControlEdge = faceText;
            t.ControlDisabledStroke = gray;
            t.HoverText = t.PressedText = highText;
            t.NavSelected = high;
            t.NavSelectedText = highText;
            t.Accent = t.AccentHover = t.AccentPressed = t.AccentEdge = high;
            t.OnAccent = t.OnAccentPressed = highText;
            t.AccentDisabled = face;
            t.OnAccentDisabled = gray;
            t.Ok = t.Warn = t.Bad = text;       // the three states differ by their mark's shape, as they must here
            t.OkOn = t.WarnOn = t.BadOn = window;
            t.FocusOuter = text;
            t.FocusInner = window;
            return t;
        }

        // ---- the window manager -------------------------------------------------------------------------------------------------
        const int DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19, DWMWA_USE_IMMERSIVE_DARK_MODE = 20, DWMWA_CAPTION_COLOR = 35;

        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        [DllImport("uxtheme.dll", CharSet = CharSet.Unicode)] static extern int SetWindowTheme(IntPtr hwnd, string app, string idList);

        // Call from OnHandleCreated, and again after a theme change. Failures are harmless (an older Windows ignores the attribute).
        public static void ApplyToWindow(IntPtr hwnd, Tokens t)
        {
            int build = Environment.OSVersion.Version.Build;
            int dark = t.Mode == ThemeMode.Dark ? 1 : 0;
            if (t.Mode != ThemeMode.HighContrast && build >= 17763)
                DwmSetWindowAttribute(hwnd, build >= 18985 ? DWMWA_USE_IMMERSIVE_DARK_MODE : DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, ref dark, 4);
            if (build >= 22000)
            {
                // COLORREF is 0x00BBGGRR; 0xFFFFFFFF (DWMWA_COLOR_DEFAULT) gives the caption back to the system
                int color = t.Mode == ThemeMode.HighContrast ? -1 : t.Base.R | (t.Base.G << 8) | (t.Base.B << 16);
                DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref color, 4);
            }
        }

        // Scroll bars and the native controls' borders: dark in dark mode; the modern list look in light mode.
        public static void ApplyToNative(Control c, Tokens t)
        {
            if (!c.IsHandleCreated) return;
            if (t.Mode == ThemeMode.HighContrast) SetWindowTheme(c.Handle, null, null);
            else SetWindowTheme(c.Handle, t.Mode == ThemeMode.Dark ? "DarkMode_Explorer" : "Explorer", null);
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        static extern int SHDefExtractIconW(string file, int index, uint flags, out IntPtr large, out IntPtr small, uint sizes);
        [DllImport("user32.dll")] static extern bool DestroyIcon(IntPtr h);

        // The icon of a program at exactly the size asked for (Icon.ExtractAssociatedIcon gives 32 px, stretched to anything else).
        public static Image ExeIcon(string exe, int size)
        {
            try
            {
                IntPtr big, small;
                if (SHDefExtractIconW(exe, 0, 0, out big, out small, (uint)size | ((uint)16 << 16)) == 0 && big != IntPtr.Zero)
                {
                    Image r;
                    using (Icon i = Icon.FromHandle(big)) r = i.ToBitmap();
                    DestroyIcon(big);
                    if (small != IntPtr.Zero) DestroyIcon(small);
                    return r;
                }
                using (Icon i = Icon.ExtractAssociatedIcon(exe)) return i == null ? null : i.ToBitmap();
            }
            catch (Exception) { return null; }
        }

        // The window's own icon, drawn: an arrow into a tray on an accent square. Replaces the WinForms default icon; no image file.
        public static Icon MakeAppIcon(int size)
        {
            using (var b = new Bitmap(size, size))
            using (Graphics g = Graphics.FromImage(b))
            {
                Draw.Prepare(g);
                float u = size / 16f;
                using (GraphicsPath p = Draw.Round(new RectangleF(0, 0, size, size), 3f * u))
                using (var f = new SolidBrush(Hex(0x0067C0))) g.FillPath(f, p);
                using (var pen = new Pen(Color.White, 1.5f * u))
                {
                    pen.StartCap = pen.EndCap = LineCap.Round;
                    pen.LineJoin = LineJoin.Round;
                    g.DrawLine(pen, 8 * u, 3.5f * u, 8 * u, 9.5f * u);
                    g.DrawLines(pen, new PointF[] { new PointF(5.25f * u, 7f * u), new PointF(8 * u, 9.75f * u), new PointF(10.75f * u, 7f * u) });
                    g.DrawLine(pen, 4 * u, 12.5f * u, 12 * u, 12.5f * u);
                }
                return Icon.FromHandle(b.GetHicon());
            }
        }
    }

    // Shapes. All drawing goes through Prepare, so that whole coordinates are pixel edges.
    public static class Draw
    {
        public static void Prepare(Graphics g)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.PixelOffsetMode = PixelOffsetMode.Half;          // the default puts whole coordinates on pixel centres: every shape 0.5 px off
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        }

        public static GraphicsPath Round(RectangleF r, float radius)
        {
            var p = new GraphicsPath();
            if (radius <= 0) { p.AddRectangle(r); return p; }
            float d = radius * 2f;
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        public static void FillRound(Graphics g, Color c, RectangleF r, float radius)
        {
            using (GraphicsPath p = Round(r, radius))
            using (var b = new SolidBrush(c)) g.FillPath(b, p);
        }

        // A border inside r: the pen runs half its width inside the edge, so a 1 px line covers exactly one row of pixels.
        public static void StrokeRound(Graphics g, Color c, RectangleF r, float radius, float width)
        {
            var i = new RectangleF(r.X + width / 2, r.Y + width / 2, r.Width - width, r.Height - width);
            using (GraphicsPath p = Round(i, Math.Max(0, radius - width / 2)))
            using (var pen = new Pen(c, width)) g.DrawPath(pen, p);
        }

        public static void FocusRing(Graphics g, RectangleF r, float radius)
        {
            float outer = Math.Max(2, Ui.S(2)), inner = Ui.Hair;
            StrokeRound(g, Ui.T.FocusOuter, r, radius, outer);
            StrokeRound(g, Ui.T.FocusInner, new RectangleF(r.X + outer, r.Y + outer, r.Width - 2 * outer, r.Height - 2 * outer), Math.Max(0, radius - outer), inner);
        }

        static void Center(GraphicsPath p, float cx, float cy)
        {
            RectangleF b = p.GetBounds();
            using (var m = new Matrix())
            {
                m.Translate(cx - (b.Left + b.Width / 2f), cy - (b.Top + b.Height / 2f));
                p.Transform(m);
            }
        }

        // The mark as one filled outline, on a 16-unit grid scaled to `size` px. Its INK box is what gets centred.
        public static GraphicsPath Mark(StepState s, float size)
        {
            float u = size / 16f;
            var line = new GraphicsPath(FillMode.Winding);
            if (s == StepState.Ok)
                line.AddLines(new PointF[] { new PointF(3.25f * u, 8.5f * u), new PointF(6.5f * u, 11.75f * u), new PointF(12.75f * u, 4.75f * u) });
            else if (s == StepState.Bad)
            {
                line.AddLine(4.5f * u, 4.5f * u, 11.5f * u, 11.5f * u);
                line.StartFigure();
                line.AddLine(11.5f * u, 4.5f * u, 4.5f * u, 11.5f * u);
            }
            else if (s == StepState.Warn)
                line.AddLine(8f * u, 3.5f * u, 8f * u, 9f * u);
            float w = (s == StepState.Warn ? 2.1f : 1.9f) * u;
            using (var pen = new Pen(Color.Black, w))
            {
                pen.StartCap = pen.EndCap = LineCap.Round;
                pen.LineJoin = LineJoin.Round;
                line.Widen(pen, null, 0.02f);
            }
            line.FillMode = FillMode.Winding;
            if (s == StepState.Warn) line.AddEllipse(8f * u - 1.25f * u, 12.5f * u - 1.25f * u, 2.5f * u, 2.5f * u);
            return line;
        }

        static FontFamily digitFamily;

        static GraphicsPath Digits(string text, float em)
        {
            int style = (int)FontStyle.Regular;
            if (digitFamily == null)
            {
                try { digitFamily = new FontFamily("Segoe UI Semibold"); }
                catch (ArgumentException) { digitFamily = SystemFonts.MessageBoxFont.FontFamily; }
            }
            if (digitFamily.Name != "Segoe UI Semibold") style = (int)FontStyle.Bold;
            var p = new GraphicsPath(FillMode.Winding);
            p.AddString(text, digitFamily, style, em, PointF.Empty, StringFormat.GenericTypographic);
            return p;
        }

        // A long path breaks after a backslash, not in the middle of a folder's name.
        public static string BreakPath(string s, Font f, int width)
        {
            const TextFormatFlags One = TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding;
            Size inf = new Size(int.MaxValue, int.MaxValue);
            if (s.IndexOf('\\') < 0 || TextRenderer.MeasureText(s, f, inf, One).Width <= width) return s;
            var b = new System.Text.StringBuilder();
            string line = "";
            for (int start = 0; start < s.Length; )
            {
                int end = s.IndexOf('\\', start);
                string part = end < 0 ? s.Substring(start) : s.Substring(start, end - start + 1);
                if (line.Length > 0 && TextRenderer.MeasureText(line + part, f, inf, One).Width > width)
                {
                    b.Append(line).Append("\r\n");
                    line = "";
                }
                line += part;
                start += part.Length;
            }
            return b.Append(line).ToString();
        }

        public static void StepDigit(Graphics g, int cx, int cy, float em, int number, Color ink)
        {
            using (GraphicsPath p = Digits(number.ToString(), em))
            using (var b = new SolidBrush(ink)) { Center(p, cx, cy); g.FillPath(b, p); }
        }

        // One step's circle with its number or mark, centred on the pixel edge (cx, cy). d must be even (Ui.Even).
        public static void StepDisc(Graphics g, int cx, int cy, int d, StepState s, bool current, int number)
        {
            Tokens t = Ui.T;
            var box = new RectangleF(cx - d / 2, cy - d / 2, d, d);
            if (t.Mode == ThemeMode.HighContrast && current)
            {
                using (var b = new SolidBrush(t.NavSelectedText)) g.FillEllipse(b, box);
                using (GraphicsPath p = s == StepState.Pending ? Digits(number.ToString(), d * 0.5f) : Mark(s, d * 0.72f))
                using (var b = new SolidBrush(t.NavSelected)) { Center(p, cx, cy); g.FillPath(b, p); }
                return;
            }
            if (s == StepState.Pending && !current)
            {
                float w = Ui.Hair;
                using (var pen = new Pen(t.Ring, w))
                    g.DrawEllipse(pen, box.X + w / 2f, box.Y + w / 2f, box.Width - w, box.Height - w);
                using (GraphicsPath p = Digits(number.ToString(), d * 0.5f))
                using (var b = new SolidBrush(t.TextSecondary)) { Center(p, cx, cy); g.FillPath(b, p); }
                return;
            }
            Color fill = s == StepState.Ok ? t.Ok : s == StepState.Warn ? t.Warn : s == StepState.Bad ? t.Bad : t.Accent;
            Color ink = s == StepState.Ok ? t.OkOn : s == StepState.Warn ? t.WarnOn : s == StepState.Bad ? t.BadOn : t.OnAccent;
            using (var b = new SolidBrush(fill)) g.FillEllipse(b, box);
            using (GraphicsPath p = s == StepState.Pending ? Digits(number.ToString(), d * 0.5f) : Mark(s, d * 0.72f))
            using (var b = new SolidBrush(ink)) { Center(p, cx, cy); g.FillPath(b, p); }
        }

        // The small mark of a status row.
        public static void StatusDisc(Graphics g, int cx, int cy, int d, StepState s)
        {
            Tokens t = Ui.T;
            var box = new RectangleF(cx - d / 2, cy - d / 2, d, d);
            if (s == StepState.Pending)
            {
                float w = Ui.Hair;
                using (var pen = new Pen(t.Ring, w))
                    g.DrawEllipse(pen, box.X + w / 2f, box.Y + w / 2f, box.Width - w, box.Height - w);
                return;
            }
            Color fill = s == StepState.Ok ? t.Ok : s == StepState.Warn ? t.Warn : t.Bad;
            Color ink = s == StepState.Ok ? t.OkOn : s == StepState.Warn ? t.WarnOn : t.BadOn;
            using (var b = new SolidBrush(fill)) g.FillEllipse(b, box);
            using (GraphicsPath p = Mark(s, d * 0.78f))
            using (var b = new SolidBrush(ink)) { Center(p, cx, cy); g.FillPath(b, p); }
        }

        public static void Radio(Graphics g, int cx, int cy, int d, bool selected, Visual v)
        {
            Tokens t = Ui.T;
            var box = new RectangleF(cx - d / 2, cy - d / 2, d, d);
            if (selected)
            {
                Color fill = v == Visual.Disabled ? t.AccentDisabled : v == Visual.Hover ? t.AccentHover : v == Visual.Pressed ? t.AccentPressed : t.Accent;
                using (var b = new SolidBrush(fill)) g.FillEllipse(b, box);
                int dot = Ui.Even(d / Ui.Scale * 0.5f);
                using (var b = new SolidBrush(t.OnAccent)) g.FillEllipse(b, cx - dot / 2, cy - dot / 2, dot, dot);
                return;
            }
            float w = Ui.Hair;
            Color ring = v == Visual.Disabled ? t.TextDisabled : t.Ring;
            Color face = v == Visual.Hover ? t.ControlHover : v == Visual.Pressed ? t.ControlPressed : t.ControlFill;
            using (var b = new SolidBrush(face)) g.FillEllipse(b, box);
            using (var pen = new Pen(ring, w)) g.DrawEllipse(pen, box.X + w / 2f, box.Y + w / 2f, box.Width - w, box.Height - w);
        }

        public static void Button(Graphics g, Rectangle r, string text, Font font, bool primary, Visual v, bool focused, Color behind)
        {
            Prepare(g);
            Tokens t = Ui.T;
            using (var b = new SolidBrush(behind)) g.FillRectangle(b, r);
            float rad = Ui.S(4), hair = Ui.Hair;
            Color fill, stroke, edge, ink;
            if (primary)
            {
                fill = v == Visual.Hover ? t.AccentHover : v == Visual.Pressed ? t.AccentPressed : v == Visual.Disabled ? t.AccentDisabled : t.Accent;
                stroke = fill;
                edge = v == Visual.Rest || v == Visual.Hover ? t.AccentEdge : fill;
                ink = v == Visual.Pressed ? t.OnAccentPressed : v == Visual.Disabled ? t.OnAccentDisabled : t.OnAccent;
                if (t.Mode == ThemeMode.HighContrast && v == Visual.Disabled) stroke = edge = t.ControlDisabledStroke;
            }
            else
            {
                fill = v == Visual.Hover ? t.ControlHover : v == Visual.Pressed ? t.ControlPressed : v == Visual.Disabled ? t.ControlDisabled : t.ControlFill;
                stroke = v == Visual.Disabled ? t.ControlDisabledStroke : t.ControlStroke;
                edge = v == Visual.Rest || v == Visual.Hover ? t.ControlEdge : stroke;
                ink = v == Visual.Hover ? t.HoverText : v == Visual.Pressed ? t.PressedText : v == Visual.Disabled ? t.TextDisabled : t.Text;
            }
            FillRound(g, fill, r, rad);
            StrokeRound(g, stroke, r, rad, hair);
            if (edge != stroke)
            {
                // the Fluent "elevation": only the bottom row of the border is darker
                GraphicsState st = g.Save();
                g.SetClip(new RectangleF(r.X, r.Bottom - hair, r.Width, hair));
                StrokeRound(g, edge, r, rad, hair);
                g.Restore(st);
            }
            if (focused) FocusRing(g, r, rad);
            TextRenderer.DrawText(g, text, font, r, ink,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
        }
    }
}
