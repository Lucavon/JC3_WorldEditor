// The licence texts this installer carries, and the window that shows them (prototype of docs/work-plans/installer-style.md).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Jc3Setup
{
    public class LicenseEntry
    {
        public string Title = "", Group = "", File = "";
    }

    public static class LicenseIndex
    {
        public const string IndexFile = "licenses/index.json";

        public static List<LicenseEntry> Load()
        {
            var have = new HashSet<string>(Payload.List(), StringComparer.OrdinalIgnoreCase);
            var rows = new List<LicenseEntry>();
            string json = Payload.ReadText(IndexFile);
            if (json != null)
            {
                try
                {
                    foreach (object o in (IEnumerable)new JavaScriptSerializer().DeserializeObject(json))
                    {
                        var d = o as Dictionary<string, object>;
                        if (d == null || !d.ContainsKey("file")) continue;
                        var e = new LicenseEntry();
                        e.File = Convert.ToString(d["file"]);
                        e.Title = d.ContainsKey("title") ? Convert.ToString(d["title"]) : e.File;
                        e.Group = d.ContainsKey("group") ? Convert.ToString(d["group"]) : "";
                        rows.Add(e);
                    }
                }
                catch (Exception) { rows.Clear(); }
            }
            if (rows.Count == 0)
                foreach (string[] c in new string[][] { new string[] { "JC3 Map Editor", "LICENSE" }, new string[] { "Third-party parts: overview", "THIRD-PARTY.md" } })
                {
                    var e = new LicenseEntry();
                    e.Title = c[0];
                    e.Group = "This program";
                    e.File = c[1];
                    rows.Add(e);
                }
            rows.RemoveAll(delegate(LicenseEntry e) { return !have.Contains(e.File); });
            return rows;
        }

        public static string Text(LicenseEntry e)
        {
            string t = Payload.ReadText(e.File) ?? "";
            return t.Replace("\r\n", "\n").Replace("\n", "\r\n");
        }
    }

    // A ListBox that draws group headers and rows: native scrolling and keys, none of the ListView's fixed blue group look.
    class LicenseList : ListBox
    {
        public class Row { public string Text; public LicenseEntry Entry; public bool IsHeader { get { return Entry == null; } } }
        int last;

        public LicenseList()
        {
            DrawMode = DrawMode.OwnerDrawVariable;
            BorderStyle = BorderStyle.None;
            IntegralHeight = false;
            Font = Ui.Body;
        }

        protected override void OnMeasureItem(MeasureItemEventArgs e)
        {
            var r = (Row)Items[e.Index];
            e.ItemHeight = r.IsHeader ? Ui.S(e.Index == 0 ? 28 : 36) : Ui.S(30);
        }

        protected override void OnDrawItem(DrawItemEventArgs e)
        {
            if (e.Index < 0 || e.Index >= Items.Count) return;
            Tokens t = Ui.T;
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Rectangle b = e.Bounds;
            using (var br = new SolidBrush(t.Base)) g.FillRectangle(br, b);
            var r = (Row)Items[e.Index];
            if (r.IsHeader)
            {
                TextRenderer.DrawText(g, r.Text, Ui.SmallSemibold, new Rectangle(b.X + Ui.S(12), b.Y, b.Width - Ui.S(16), b.Height - Ui.S(4)), t.TextSecondary,
                    TextFormatFlags.Left | TextFormatFlags.Bottom | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
                return;
            }
            bool sel = (e.State & DrawItemState.Selected) != 0;
            var pill = new Rectangle(b.X, b.Y + Ui.S(1), b.Width, b.Height - 2 * Ui.S(1));
            if (sel)
            {
                Draw.FillRound(g, t.NavSelected, pill, Ui.S(4));
                int ih = Ui.Even(16), iw = Math.Max(3, Ui.S(3));
                Draw.FillRound(g, t.Mode == ThemeMode.HighContrast ? t.NavSelectedText : t.Accent, new Rectangle(pill.X, pill.Y + (pill.Height - ih) / 2, iw, ih), iw / 2f);
            }
            TextRenderer.DrawText(g, r.Text, sel ? Ui.BodySemibold : Ui.Body, new Rectangle(b.X + Ui.S(12), b.Y, b.Width - Ui.S(16), b.Height), sel ? t.NavSelectedText : t.Text,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
            if ((e.State & DrawItemState.Focus) != 0 && (e.State & DrawItemState.NoFocusRect) == 0)
                Draw.FocusRing(g, pill, Ui.S(4));
        }

        // A header row cannot be selected: the selection moves on in the direction it came from.
        protected override void OnSelectedIndexChanged(EventArgs e)
        {
            int i = SelectedIndex;
            if (i >= 0 && ((Row)Items[i]).IsHeader)
            {
                int dir = i >= last ? 1 : -1, j = i + dir;
                if (j < 0 || j >= Items.Count) { j = i - dir; dir = -dir; }
                SelectedIndex = j;
                return;
            }
            last = i;
            base.OnSelectedIndexChanged(e);
        }
    }

    public class LicensesDialog : Form
    {
        readonly LicenseList list = new LicenseList();
        readonly TextBox text = new TextBox();
        readonly LayerPanel layer = new LayerPanel();
        readonly Panel footer = new Panel();
        readonly Panel left = new Panel();
        readonly FluentButton close = new FluentButton("Close", true);

        public LicensesDialog()
        {
            Text = "Licences";
            AutoScaleMode = AutoScaleMode.None;
            Font = Ui.Body;
            ClientSize = new Size(Ui.S(980), Ui.S(600));
            MinimumSize = SizeFromClientSize(new Size(Ui.S(640), Ui.S(420)));
            StartPosition = FormStartPosition.CenterParent;
            ShowInTaskbar = false;
            MinimizeBox = false;
            ShowIcon = false;
            Tokens t = Ui.T;
            BackColor = t.Base;
            ForeColor = t.Text;

            left.Dock = DockStyle.Left;
            left.Width = Ui.S(340);
            left.Padding = new Padding(Ui.S(8), Ui.S(8), Ui.S(4), Ui.S(8));
            left.BackColor = t.Base;
            list.Dock = DockStyle.Fill;
            list.BackColor = t.Base;
            list.ForeColor = t.Text;
            list.HandleCreated += delegate { Theme.ApplyToNative(list, Ui.T); };
            list.SelectedIndexChanged += delegate
            {
                var r = list.SelectedItem as LicenseList.Row;
                if (r != null && !r.IsHeader) text.Text = LicenseIndex.Text(r.Entry);
            };
            left.Controls.Add(list);

            layer.Dock = DockStyle.Fill;
            layer.BackColor = t.Base;
            text.Multiline = true;
            text.ReadOnly = true;
            text.ScrollBars = ScrollBars.Vertical;
            text.WordWrap = true;
            text.BorderStyle = BorderStyle.None;
            text.BackColor = t.Layer;
            text.ForeColor = t.Text;
            text.Font = Ui.Mono;
            text.HandleCreated += delegate { Theme.ApplyToNative(text, Ui.T); };

            footer.BackColor = t.Layer;
            footer.Paint += delegate(object s, PaintEventArgs e)
            {
                using (var b = new SolidBrush(Ui.T.CardStroke)) e.Graphics.FillRectangle(b, 0, 0, footer.Width, Ui.Hair);
            };
            close.DialogResult = DialogResult.OK;
            footer.Controls.Add(close);
            AcceptButton = close;
            CancelButton = close;

            layer.Controls.Add(text);
            layer.Controls.Add(footer);
            layer.Layout += delegate { LayoutLayer(); };
            Controls.Add(layer);
            Controls.Add(left);
            PerformLayout();
            Fill();
            Microsoft.Win32.SystemEvents.UserPreferenceChanged += OnPreferenceChanged;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) Microsoft.Win32.SystemEvents.UserPreferenceChanged -= OnPreferenceChanged;      // a static event: it would keep the window alive
            base.Dispose(disposing);
        }

        // The player switched light / dark, the accent or high contrast while this window is open. The wizard's own handler builds
        // the tokens too; building them here as well makes the order of the two handlers irrelevant.
        void OnPreferenceChanged(object sender, Microsoft.Win32.UserPreferenceChangedEventArgs e)
        {
            if (e.Category != Microsoft.Win32.UserPreferenceCategory.General && e.Category != Microsoft.Win32.UserPreferenceCategory.Color
                && e.Category != Microsoft.Win32.UserPreferenceCategory.VisualStyle && e.Category != Microsoft.Win32.UserPreferenceCategory.Accessibility) return;
            if (InvokeRequired) { BeginInvoke(new MethodInvoker(Retheme)); return; }
            Retheme();
        }

        void Retheme()
        {
            Ui.T = Theme.Build(Theme.CurrentMode());
            Tokens t = Ui.T;
            BackColor = t.Base;
            ForeColor = t.Text;
            left.BackColor = t.Base;
            list.BackColor = t.Base;
            list.ForeColor = t.Text;
            layer.BackColor = t.Base;
            text.BackColor = t.Layer;
            text.ForeColor = t.Text;
            footer.BackColor = t.Layer;
            if (IsHandleCreated) Theme.ApplyToWindow(Handle, t);
            Theme.ApplyToNative(list, t);
            Theme.ApplyToNative(text, t);
            Invalidate(true);
        }

        void LayoutLayer()
        {
            int pad = Ui.S(20), h = Ui.S(64);
            footer.SetBounds(Ui.Hair, layer.Height - h, Math.Max(0, layer.Width - Ui.Hair), h);
            Size s = close.GetPreferredSize(Size.Empty);
            close.SetBounds(footer.Width - Ui.S(24) - s.Width, (h - s.Height) / 2, s.Width, s.Height);
            text.SetBounds(pad, pad, Math.Max(0, layer.Width - pad), Math.Max(0, layer.Height - h - pad));
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            Theme.ApplyToWindow(Handle, Ui.T);
        }

        void Fill()
        {
            List<LicenseEntry> rows = LicenseIndex.Load();
            string group = null;
            int first = -1;
            foreach (LicenseEntry e in rows)
            {
                if (e.Group != group)
                {
                    group = e.Group;
                    var h = new LicenseList.Row();
                    h.Text = group;
                    list.Items.Add(h);
                }
                var r = new LicenseList.Row();
                r.Text = e.Title;
                r.Entry = e;
                int at = list.Items.Add(r);
                if (first < 0) first = at;
            }
            if (first < 0)
                text.Text = "This build of the installer carries no licence texts (a development build).";
            else
            {
                list.SelectedIndex = first;
                text.Text = LicenseIndex.Text(rows[0]);
            }
            text.Select(0, 0);
        }
    }
}
