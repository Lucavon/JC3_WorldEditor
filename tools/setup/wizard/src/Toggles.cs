// Two more drawn controls in the look of docs/work-plans/installer-style.md: a card of on/off rows (the game settings overview, the
// install and uninstall choices) and a card with one line of fixed-width text (the Steam launch options).
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;

namespace Jc3Setup
{
    public class ToggleItem
    {
        public string Key = "", Title = "", Detail = "", Badge = "";
        public bool On, Initial, Enabled = true;
    }

    // Rows with a title, a line of explanation and a switch at the right, in a card. Click a row or press Space to flip it; Up and Down
    // move between rows. A disabled row shows its state and cannot be flipped (a section the editor owns).
    public class ToggleList : Control
    {
        public readonly List<ToggleItem> Items = new List<ToggleItem>();
        public event EventHandler Changed;
        int hover = -1, pressed = -1, focus = -1;
        const TextFormatFlags Wrap = TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Left | TextFormatFlags.Top;
        const TextFormatFlags Line = TextFormatFlags.Left | TextFormatFlags.Top | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding;

        public ToggleList()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.Selectable, true);
            TabStop = true;
            AccessibleRole = AccessibleRole.List;
        }

        public ToggleItem Add(string key, string title, string detail, string badge, bool on, bool enabled)
        {
            var t = new ToggleItem();
            t.Key = key;
            t.Title = title;
            t.Detail = detail ?? "";
            t.Badge = badge ?? "";
            t.On = t.Initial = on;
            t.Enabled = enabled;
            Items.Add(t);
            return t;
        }

        int SwitchW { get { return Ui.Even(40); } }
        int TextW(int width) { return Math.Max(Ui.S(80), width - 2 * Ui.S(16) - SwitchW - Ui.S(16)); }

        int RowH(ToggleItem o, int tw)
        {
            int th = TextRenderer.MeasureText(o.Title, Ui.Body, new Size(tw, int.MaxValue), Wrap).Height;
            string sub = Sub(o);
            int dh = sub.Length == 0 ? 0 : Ui.S(2) + TextRenderer.MeasureText(sub, Ui.Small, new Size(tw, int.MaxValue), Wrap).Height;
            return Math.Max(Ui.S(52), th + dh + 2 * Ui.S(10));
        }

        static string Sub(ToggleItem o)
        {
            if (o.Badge.Length == 0) return o.Detail;
            return o.Detail.Length == 0 ? o.Badge : o.Detail + "  ·  " + o.Badge;
        }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width, h = 2 * Ui.Hair + Math.Max(0, Items.Count - 1) * Ui.Hair;
            foreach (ToggleItem o in Items) h += RowH(o, TextW(w));
            return new Size(w, h);
        }

        Rectangle RowRect(int index)
        {
            int y = Ui.Hair, tw = TextW(Width);
            for (int i = 0; i < index; i++) y += RowH(Items[i], tw) + Ui.Hair;
            return new Rectangle(Ui.Hair, y, Width - 2 * Ui.Hair, RowH(Items[index], tw));
        }

        int RowAt(Point p)
        {
            for (int i = 0; i < Items.Count; i++) if (RowRect(i).Contains(p)) return i;
            return -1;
        }

        public void Flip(int i)
        {
            if (i < 0 || i >= Items.Count || !Items[i].Enabled) return;
            Items[i].On = !Items[i].On;
            focus = i;
            Announce();
            Invalidate();
            if (Changed != null) Changed(this, EventArgs.Empty);
        }

        void Announce()
        {
            if (focus < 0 || focus >= Items.Count) return;
            ToggleItem o = Items[focus];
            AccessibleName = o.Title + ", " + (o.On ? "on" : "off") + (o.Enabled ? "" : ", cannot be changed here") + ". " + Sub(o);
            AccessibilityNotifyClients(AccessibleEvents.NameChange, -1);
        }

        protected override bool IsInputKey(Keys k) { return k == Keys.Up || k == Keys.Down || base.IsInputKey(k); }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            int step = e.KeyCode == Keys.Up ? -1 : e.KeyCode == Keys.Down ? 1 : 0;
            if (step != 0 && Items.Count > 0)
            {
                focus = Math.Max(0, Math.Min(Items.Count - 1, (focus < 0 ? 0 : focus + step)));
                Announce();
                Invalidate();
                e.Handled = true;
            }
            else if (e.KeyCode == Keys.Space)
            {
                Flip(focus < 0 ? 0 : focus);
                e.Handled = true;
            }
            base.OnKeyDown(e);
        }

        protected override void OnGotFocus(EventArgs e) { if (focus < 0) focus = 0; base.OnGotFocus(e); Announce(); Invalidate(); }
        protected override void OnLostFocus(EventArgs e) { base.OnLostFocus(e); Invalidate(); }
        protected override void OnMouseMove(MouseEventArgs e) { int i = RowAt(e.Location); if (i != hover) { hover = i; Invalidate(); } base.OnMouseMove(e); }
        protected override void OnMouseLeave(EventArgs e) { hover = -1; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { Focus(); pressed = RowAt(e.Location); Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { int i = RowAt(e.Location); if (i == pressed) Flip(i); pressed = -1; Invalidate(); base.OnMouseUp(e); }
        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            g.Clear(Parent != null ? Parent.BackColor : t.Layer);
            var card = new Rectangle(0, 0, Width, Height);
            float rad = Ui.S(8);
            Draw.FillRound(g, t.Card, card, rad);
            int tw = TextW(Width);
            for (int i = 0; i < Items.Count; i++)
            {
                ToggleItem o = Items[i];
                Rectangle r = RowRect(i);
                Visual v = !o.Enabled ? Visual.Disabled : pressed == i ? Visual.Pressed : hover == i ? Visual.Hover : Visual.Rest;
                if (v == Visual.Hover || v == Visual.Pressed)
                    using (var b = new SolidBrush(v == Visual.Hover ? t.ControlHover : t.ControlPressed))
                        g.FillRectangle(b, r.X, r.Y + (i == 0 ? Ui.S(4) : 0), r.Width, r.Height - (i == 0 ? Ui.S(4) : 0) - (i == Items.Count - 1 ? Ui.S(4) : 0));
                bool hcHover = v == Visual.Hover && t.Mode == ThemeMode.HighContrast;
                Color title = v == Visual.Disabled ? t.TextDisabled : hcHover ? t.HoverText : t.Text;
                Color sub = v == Visual.Disabled ? t.TextDisabled : hcHover ? t.HoverText : t.TextSecondary;
                int th = TextRenderer.MeasureText(o.Title, Ui.Body, new Size(tw, int.MaxValue), Wrap).Height;
                string s = Sub(o);
                int sh = s.Length == 0 ? 0 : Ui.S(2) + TextRenderer.MeasureText(s, Ui.Small, new Size(tw, int.MaxValue), Wrap).Height;
                int top = r.Y + (r.Height - th - sh) / 2, x = r.X + Ui.S(16) - Ui.Hair;
                TextRenderer.DrawText(g, o.Title, Ui.Body, new Rectangle(x, top, tw, th), title, Wrap);
                if (s.Length > 0) TextRenderer.DrawText(g, s, Ui.Small, new Rectangle(x, top + th + Ui.S(2), tw, sh - Ui.S(2)), sub, Wrap);
                Switch(g, r.Right - Ui.S(16) - SwitchW, r.Y + r.Height / 2, o.On, v);
                if (i < Items.Count - 1)
                    using (var b = new SolidBrush(t.Divider)) g.FillRectangle(b, r.X, r.Bottom, r.Width, Ui.Hair);
            }
            Draw.StrokeRound(g, t.CardStroke, card, rad, Ui.Hair);
            if (Focused && ShowFocusCues && focus >= 0 && focus < Items.Count)
            {
                Rectangle f = RowRect(focus);
                f.Inflate(Ui.Hair, focus == 0 || focus == Items.Count - 1 ? Ui.Hair : 0);
                Draw.FocusRing(g, f, Items.Count == 1 ? rad : Ui.S(4));
            }
        }

        // The Windows 11 switch: a pill, outlined when off and filled with the accent when on, with a knob that sits at the end it points to.
        static void Switch(Graphics g, int x, int cy, bool on, Visual v)
        {
            Tokens t = Ui.T;
            int w = Ui.Even(40), h = Ui.Even(20), knob = v == Visual.Hover ? Ui.Even(14) : Ui.Even(12);
            var r = new Rectangle(x, cy - h / 2, w, h);
            Color ink;
            if (on)
            {
                Color fill = v == Visual.Disabled ? t.AccentDisabled : v == Visual.Hover ? t.AccentHover : v == Visual.Pressed ? t.AccentPressed : t.Accent;
                Draw.FillRound(g, fill, r, h / 2f);
                ink = v == Visual.Disabled ? t.OnAccentDisabled : t.OnAccent;
            }
            else
            {
                Color face = v == Visual.Hover ? t.ControlHover : v == Visual.Pressed ? t.ControlPressed : t.ControlFill;
                Draw.FillRound(g, face, r, h / 2f);
                Draw.StrokeRound(g, v == Visual.Disabled ? t.TextDisabled : t.Ring, r, h / 2f, Ui.Hair);
                ink = v == Visual.Disabled ? t.TextDisabled : t.TextSecondary;
            }
            int kx = on ? r.Right - h / 2 : r.X + h / 2;
            using (var b = new SolidBrush(ink)) g.FillEllipse(b, kx - knob / 2, cy - knob / 2, knob, knob);
        }
    }

    // One or more lines of fixed-width text in a card, e.g. a line to paste somewhere. Copy goes through a button beside it.
    public class CodeBlock : Control
    {
        const TextFormatFlags Wrap = TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Left | TextFormatFlags.Top;

        public CodeBlock(string text)
        {
            Text = text;
            AccessibleRole = AccessibleRole.StaticText;
            AccessibleName = text;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width;
            return new Size(w, TextRenderer.MeasureText(Text, Ui.Mono, new Size(Math.Max(10, w - 2 * Ui.S(16)), int.MaxValue), Wrap).Height + 2 * Ui.S(12));
        }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            g.Clear(Parent != null ? Parent.BackColor : t.Layer);
            var r = new Rectangle(0, 0, Width, Height);
            Draw.FillRound(g, t.Card, r, Ui.S(8));
            Draw.StrokeRound(g, t.CardStroke, r, Ui.S(8), Ui.Hair);
            TextRenderer.DrawText(g, Text, Ui.Mono, new Rectangle(Ui.S(16), Ui.S(12), Width - 2 * Ui.S(16), Height - 2 * Ui.S(12)), t.Text, Wrap);
        }
    }
}
