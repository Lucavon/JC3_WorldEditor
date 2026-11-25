// The wizard's controls: button, page stack, wrapping button row, status card, option list, the content layer, and the specimen sheet that
// shows every state in one picture (states a render of the real window cannot reach: hover, pressed, focus).
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace Jc3Setup
{
    // A real Button (default-button, Enter/Space, access for screen readers), painted by us.
    public class FluentButton : Button
    {
        public bool Primary;
        bool hover, down, space;

        public FluentButton(string text, bool primary)
        {
            Text = text;
            Primary = primary;
            Font = Ui.Body;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        public override Size GetPreferredSize(Size proposed)
        {
            Size t = TextRenderer.MeasureText(Text, Font, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
            return new Size(Math.Max(Ui.S(96), t.Width + 2 * Ui.S(12)), Math.Max(Ui.S(32), t.Height + 2 * Ui.S(6)));
        }

        protected override void OnMouseEnter(EventArgs e) { hover = true; base.OnMouseEnter(e); Invalidate(); }
        protected override void OnMouseLeave(EventArgs e) { hover = false; base.OnMouseLeave(e); Invalidate(); }
        protected override void OnMouseDown(MouseEventArgs e) { if (e.Button == MouseButtons.Left) down = true; base.OnMouseDown(e); Invalidate(); }
        protected override void OnMouseUp(MouseEventArgs e) { down = false; base.OnMouseUp(e); Invalidate(); }
        protected override void OnKeyDown(KeyEventArgs e) { if (e.KeyCode == Keys.Space) { space = true; Invalidate(); } base.OnKeyDown(e); }
        protected override void OnKeyUp(KeyEventArgs e) { if (e.KeyCode == Keys.Space) { space = false; Invalidate(); Trace.Line("button '" + Text + "': space up"); } base.OnKeyUp(e); }
        protected override void OnLostFocus(EventArgs e) { space = false; base.OnLostFocus(e); Invalidate(); }
        protected override void OnGotFocus(EventArgs e) { base.OnGotFocus(e); Invalidate(); }
        protected override void OnEnabledChanged(EventArgs e) { base.OnEnabledChanged(e); Invalidate(); }
        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            Visual v = !Enabled ? Visual.Disabled : down && hover || space ? Visual.Pressed : hover ? Visual.Hover : Visual.Rest;
            Color behind = Parent != null ? Parent.BackColor : Ui.T.Layer;
            Draw.Button(e.Graphics, ClientRectangle, Text, Font, Primary, v, Focused && ShowFocusCues, behind);
        }
    }

    // Children one below the other, each as wide as the stack (up to MaxContent) and as high as it asks to be at that width.
    public class VStack : Panel
    {
        public int MaxContent = int.MaxValue;

        int InnerWidth(int outer) { return Math.Max(Ui.S(120), Math.Min(MaxContent, outer - Padding.Horizontal)); }

        public override Size GetPreferredSize(Size proposed)
        {
            int outer = proposed.Width > 0 ? proposed.Width : Width, inner = InnerWidth(outer), y = Padding.Vertical;
            foreach (Control c in Controls)
                if (c.Visible || !IsHandleCreated) y += c.Margin.Vertical + c.GetPreferredSize(new Size(inner, 0)).Height;
            return new Size(outer, y);
        }

        protected override void OnLayout(LayoutEventArgs e)
        {
            int inner = InnerWidth(Width), y = Padding.Top;
            foreach (Control c in Controls)
            {
                y += c.Margin.Top;
                int h = c.GetPreferredSize(new Size(inner, 0)).Height;
                c.SetBounds(Padding.Left, y, inner, h);
                y += h + c.Margin.Bottom;
            }
        }
    }

    // Running text, as wide as the stack gives it. Not a Label: a Label keeps a few pixels of side padding that would put text out of line with the cards.
    public class TextBlock : Control
    {
        readonly bool secondary;
        const TextFormatFlags Wrap = TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Left | TextFormatFlags.Top;

        public TextBlock(string text, Font font, bool secondary)
        {
            Text = text;
            Font = font;
            this.secondary = secondary;
            AccessibleRole = AccessibleRole.StaticText;
            AccessibleName = text;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width;
            return new Size(w, TextRenderer.MeasureText(Text, Font, new Size(w, int.MaxValue), Wrap).Height);
        }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.Clear(Parent != null ? Parent.BackColor : Ui.T.Layer);
            TextRenderer.DrawText(e.Graphics, Text, Font, ClientRectangle, secondary ? Ui.T.TextSecondary : Ui.T.Text, Wrap);
        }
    }

    // Buttons side by side, wrapping when the width runs out.
    public class WrapRow : Panel
    {
        int Place(int width, bool apply)
        {
            int x = 0, y = 0, gap = Ui.S(8), rowH = 0;
            foreach (Control c in Controls)
            {
                Size s = c.GetPreferredSize(Size.Empty);
                if (x > 0 && x + s.Width > width) { x = 0; y += rowH + gap; rowH = 0; }
                if (apply) c.SetBounds(x, y, s.Width, s.Height);
                x += s.Width + gap;
                rowH = Math.Max(rowH, s.Height);
            }
            return y + rowH;
        }
        public override Size GetPreferredSize(Size proposed) { return new Size(proposed.Width, Place(proposed.Width > 0 ? proposed.Width : Width, false)); }
        protected override void OnLayout(LayoutEventArgs e) { Place(Width, true); }
    }

    // A rounded card of status rows. One control paints all of them: no child's square corner can sit over the card's round one.
    public class StatusCard : Control
    {
        class Row { public StepState S; public string Title, Detail; }
        readonly List<Row> rows = new List<Row>();
        public bool Framed = true;      // false: no round card of its own (inside a ScrollBox, which draws the frame)
        const TextFormatFlags Wrap = TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Left | TextFormatFlags.Top;

        public StatusCard()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            AccessibleRole = AccessibleRole.StaticText;
        }

        public void Add(StepState s, string title, string detail)
        {
            var r = new Row();
            r.S = s;
            r.Title = title;
            r.Detail = detail;
            rows.Add(r);
            var b = new StringBuilder(AccessibleName ?? "");
            b.Append(s == StepState.Ok ? "OK: " : s == StepState.Warn ? "Warning: " : s == StepState.Bad ? "Problem: " : "").Append(title);
            if (detail != null) b.Append(", ").Append(detail);
            b.Append(". ");
            AccessibleName = b.ToString();
        }

        int TextLeft { get { return Ui.S(16) + Ui.Even(16) + Ui.S(12); } }
        int TextW(int width) { return Math.Max(Ui.S(80), width - TextLeft - Ui.S(16)); }

        int HeightOf(Row r, int textW, out int titleH, out int detailH)
        {
            titleH = TextRenderer.MeasureText(r.Title, Ui.Body, new Size(textW, int.MaxValue), Wrap).Height;
            detailH = r.Detail == null ? 0 : TextRenderer.MeasureText(Draw.BreakPath(r.Detail, Ui.Small, textW), Ui.Small, new Size(textW, int.MaxValue), Wrap).Height;
            int content = titleH + (r.Detail == null ? 0 : Ui.S(2) + detailH);
            return Math.Max(Ui.S(44), content + 2 * Ui.S(11));
        }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width, h = 2 * Ui.Hair, a, b;
            foreach (Row r in rows) h += HeightOf(r, TextW(w), out a, out b);
            h += Math.Max(0, rows.Count - 1) * Ui.Hair;
            return new Size(w, h);
        }

        // Top and height of a row at the card's present width (ScrollBox keeps the running row in view).
        public Rectangle RowBounds(int index)
        {
            int y = Ui.Hair, a, b, tw = TextW(Width);
            for (int i = 0; i < rows.Count; i++)
            {
                int h = HeightOf(rows[i], tw, out a, out b);
                if (i == index) return new Rectangle(0, y, Width, h);
                y += h + Ui.Hair;
            }
            return Rectangle.Empty;
        }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            g.Clear(Parent != null ? Parent.BackColor : t.Layer);
            var r = new Rectangle(0, 0, Width, Height);
            float rad = Ui.S(8);
            if (Framed)
            {
                Draw.FillRound(g, t.Card, r, rad);
                Draw.StrokeRound(g, t.CardStroke, r, rad, Ui.Hair);
            }
            else using (var b = new SolidBrush(t.Card)) g.FillRectangle(b, r);
            int y = Ui.Hair, d = Ui.Even(16), tl = TextLeft, tw = TextW(Width);
            for (int i = 0; i < rows.Count; i++)
            {
                Row row = rows[i];
                int th, dh, h = HeightOf(row, tw, out th, out dh);
                int content = th + (row.Detail == null ? 0 : Ui.S(2) + dh);
                int top = y + (h - content) / 2;
                int lineH = Ui.Body.Height;
                Draw.StatusDisc(g, Ui.S(16) + d / 2, top + lineH / 2, d, row.S);
                TextRenderer.DrawText(g, row.Title, Ui.Body, new Rectangle(tl, top, tw, th), t.Text, Wrap);
                if (row.Detail != null) TextRenderer.DrawText(g, Draw.BreakPath(row.Detail, Ui.Small, tw), Ui.Small, new Rectangle(tl, top + th + Ui.S(2), tw, dh), t.TextSecondary, Wrap);
                y += h;
                if (i < rows.Count - 1)
                {
                    using (var b = new SolidBrush(t.Divider)) g.FillRectangle(b, Ui.Hair, y, Width - 2 * Ui.Hair, Ui.Hair);
                    y += Ui.Hair;
                }
            }
        }
    }

    // A group's title on the left and one small button on the right (the settings page's "Switch all on").
    public class HeaderRow : Panel
    {
        readonly TextBlock title;
        public readonly FluentButton Button;

        public HeaderRow(string text, string button)
        {
            BackColor = Ui.T.Layer;
            title = new TextBlock(text, Ui.BodySemibold, false);
            Button = new FluentButton(button, false);
            Controls.Add(title);
            Controls.Add(Button);
        }

        int TitleW(int w) { return Math.Max(Ui.S(40), w - Button.GetPreferredSize(Size.Empty).Width - Ui.S(12)); }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width;
            return new Size(w, Math.Max(Button.GetPreferredSize(Size.Empty).Height, title.GetPreferredSize(new Size(TitleW(w), 0)).Height));
        }

        protected override void OnLayout(LayoutEventArgs e)
        {
            Size b = Button.GetPreferredSize(Size.Empty);
            int tw = TitleW(Width), th = title.GetPreferredSize(new Size(tw, 0)).Height;
            title.SetBounds(0, (Height - th) / 2, tw, th);
            Button.SetBounds(Width - b.Width, (Height - b.Height) / 2, b.Width, b.Height);
        }
    }

    // Status rows in a box of its own height that scrolls by itself, apart from the page (the game data page's list of parts). It draws its
    // own thin bar (wheel, drag, click on the track), as Windows 11's: a native bar of a nested panel follows neither the theme nor the
    // page's drawing into a picture. The wheel over the box scrolls the box, not the page, until the box is at its end.
    public class ScrollBox : Control
    {
        public readonly StatusCard Card = new StatusCard();
        readonly Panel view = new Panel();          // clips the card inside the frame
        readonly int maxHeight;
        int offset, contentH, dragY = -1, dragOffset;

        public ScrollBox(int maxHeight)
        {
            this.maxHeight = maxHeight;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            Card.Framed = false;
            view.BackColor = Ui.T.Card;
            view.Controls.Add(Card);
            Controls.Add(view);
            MouseEventHandler wheel = delegate(object s, MouseEventArgs e) { Wheel(e); };
            MouseWheel += wheel;
            view.MouseWheel += wheel;
            Card.MouseWheel += wheel;
        }

        int Gutter { get { return Ui.S(12); } }
        int ViewH { get { return Math.Max(0, Height - 2 * Ui.Hair); } }
        bool Overflows { get { return contentH > ViewH; } }
        int MaxOffset { get { return Math.Max(0, contentH - ViewH); } }

        int CardH(int w) { return Card.GetPreferredSize(new Size(w, 0)).Height; }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width, full = w - 2 * Ui.Hair, h = CardH(full);
            if (h + 2 * Ui.Hair > maxHeight) return new Size(w, maxHeight);
            return new Size(w, h + 2 * Ui.Hair);
        }

        protected override void OnLayout(LayoutEventArgs e)
        {
            int full = Width - 2 * Ui.Hair;
            contentH = CardH(full);
            int inner = full;
            if (contentH > ViewH)
            {
                inner = full - Gutter;
                contentH = CardH(inner);
            }
            offset = Math.Max(0, Math.Min(offset, MaxOffset));
            view.SetBounds(Ui.Hair, Ui.Hair, inner, ViewH);
            Card.SetBounds(0, -offset, inner, contentH);
            Invalidate();
        }

        void ScrollTo(int y)
        {
            int o = Math.Max(0, Math.Min(y, MaxOffset));
            if (o == offset) return;
            offset = o;
            Card.Top = -offset;
            Invalidate();
        }

        void Wheel(MouseEventArgs e)
        {
            if (!Overflows) return;
            int before = offset;
            ScrollTo(offset - e.Delta / 120 * Ui.S(48));
            var h = e as HandledMouseEventArgs;
            if (h != null && offset != before) h.Handled = true;          // the page stays put while the box moves
        }

        // Scrolls so that the row is in view, a little below the top.
        public void Show(int index)
        {
            PerformLayout();
            Rectangle r = Card.RowBounds(index);
            if (r.Height == 0) return;
            if (r.Y < offset || r.Bottom > offset + ViewH) ScrollTo(r.Y - Ui.S(8));
        }

        Rectangle Track { get { return new Rectangle(Width - Ui.Hair - Gutter + Ui.S(4), Ui.Hair + Ui.S(4), Gutter - Ui.S(8), ViewH - Ui.S(8)); } }

        Rectangle Thumb
        {
            get
            {
                Rectangle t = Track;
                int th = Math.Max(Ui.S(24), (int)((long)t.Height * ViewH / Math.Max(1, contentH)));
                int y = t.Y + (MaxOffset == 0 ? 0 : (int)((long)(t.Height - th) * offset / MaxOffset));
                return new Rectangle(t.X, y, t.Width, th);
            }
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (!Overflows || e.Button != MouseButtons.Left || e.X < Width - Ui.Hair - Gutter) return;
            Rectangle th = Thumb;
            if (th.Contains(e.Location)) { dragY = e.Y; dragOffset = offset; Capture = true; }
            else ScrollTo(offset + (e.Y < th.Y ? -ViewH : ViewH));                  // a click on the track: one page
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (dragY < 0) return;
            Rectangle t = Track, th = Thumb;
            int room = Math.Max(1, t.Height - th.Height);
            ScrollTo(dragOffset + (int)((long)(e.Y - dragY) * MaxOffset / room));
        }

        protected override void OnMouseUp(MouseEventArgs e) { base.OnMouseUp(e); dragY = -1; Capture = false; }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            using (var b = new SolidBrush(t.Card)) g.FillRectangle(b, ClientRectangle);
            using (var p = new Pen(t.CardStroke, Ui.Hair)) g.DrawRectangle(p, 0, 0, Width - 1, Height - 1);
            if (Overflows)
            {
                Rectangle th = Thumb;
                Draw.FillRound(g, dragY >= 0 ? t.TextSecondary : t.TextTertiary, new RectangleF(th.X, th.Y, th.Width, th.Height), th.Width / 2f);
            }
        }
    }

    // The job that runs now: what it does ("Part 3 of 18: ..."), a bar over all parts, and a turning ring beside the latest line the tool
    // printed. The ring turns as long as the window lives, so a long part with no output still shows that the setup is not stuck.
    // SetLine may be called from any thread; the timer shows the newest line, so thousands of lines a second cost nothing.
    public class ProgressPanel : Control
    {
        public string Title = "";
        public float Fraction;
        string line = "";
        readonly object gate = new object();
        readonly Timer timer = new Timer();         // only turns the ring and repaints; the paint reads the newest line
        float angle;
        const TextFormatFlags One = TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis
                                  | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding;

        public ProgressPanel()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            AccessibleRole = AccessibleRole.ProgressBar;
            timer.Interval = 33;
            timer.Tick += delegate
            {
                angle = (angle + 9f) % 360f;
                Invalidate();
            };
            timer.Start();
        }

        public void SetLine(string text) { lock (gate) line = text ?? ""; }

        protected override void Dispose(bool disposing)
        {
            if (disposing) timer.Dispose();
            base.Dispose(disposing);
        }

        int Pad { get { return Ui.S(16); } }
        int BarH { get { return Ui.S(4); } }
        int Ring { get { return Ui.Even(16); } }
        int LineH { get { return Math.Max(Ring, Ui.Small.Height); } }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width;
            return new Size(w, Pad + Ui.Body.Height + Ui.S(10) + BarH + Ui.S(12) + LineH + Pad - Ui.S(2));
        }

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
            Draw.StrokeRound(g, t.CardStroke, card, rad, Ui.Hair);
            int x = Pad, w = Width - 2 * Pad, y = Pad;
            string pct = Math.Round(Math.Max(0f, Math.Min(1f, Fraction)) * 100) + " %";
            int pw = TextRenderer.MeasureText(pct, Ui.Body, new Size(int.MaxValue, int.MaxValue), One).Width;
            TextRenderer.DrawText(g, Title, Ui.Body, new Rectangle(x, y, w - pw - Ui.S(12), Ui.Body.Height), t.Text, One);
            TextRenderer.DrawText(g, pct, Ui.Body, new Rectangle(x + w - pw, y, pw, Ui.Body.Height), t.TextSecondary, One);
            y += Ui.Body.Height + Ui.S(10);
            Draw.FillRound(g, t.Divider, new RectangleF(x, y, w, BarH), BarH / 2f);
            float fw = w * Math.Max(0f, Math.Min(1f, Fraction));
            if (fw >= BarH) Draw.FillRound(g, t.Accent, new RectangleF(x, y, fw, BarH), BarH / 2f);
            y += BarH + Ui.S(12);
            int d = Ring, cy = y + LineH / 2;
            using (var p = new Pen(t.Accent, Math.Max(1.5f, Ui.S(2))))
            {
                p.StartCap = p.EndCap = LineCap.Round;
                float sweep = 100f + 60f * (float)Math.Sin(angle * Math.PI / 90.0);       // the arc breathes as it turns
                g.DrawArc(p, x + Ui.S(1), cy - d / 2f + Ui.S(1), d - Ui.S(2), d - Ui.S(2), angle * 2f, sweep);
            }
            string now;
            lock (gate) now = line;
            AccessibleName = Title + ", " + pct;
            TextRenderer.DrawText(g, now, Ui.Small, new Rectangle(x + d + Ui.S(10), y, w - d - Ui.S(10), LineH), t.TextSecondary, One);
        }
    }

    public class OptionItem
    {
        public string Title = "", Badge = "", Detail = "";
        public bool Enabled = true;
        public object Tag;
    }

    // Pick one of a few, with a line of explanation each: rows with radio dots in a card. Replaces a ListView whose columns cut the paths off.
    public class OptionList : Control
    {
        public readonly List<OptionItem> Items = new List<OptionItem>();
        public int Selected = -1;
        public event EventHandler SelectedChanged;
        int hover = -1, pressed = -1, focus = -1;
        const TextFormatFlags Wrap = TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Left | TextFormatFlags.Top;

        public OptionList()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.Selectable, true);
            TabStop = true;
            AccessibleRole = AccessibleRole.List;
        }

        int TextLeft { get { return Ui.S(16) + Ui.Even(20) + Ui.S(8); } }
        int TextW(int width) { return Math.Max(Ui.S(80), width - TextLeft - Ui.S(16)); }

        int RowH(OptionItem o, int tw)
        {
            int dh = TextRenderer.MeasureText(Draw.BreakPath(o.Detail, Ui.Small, tw), Ui.Small, new Size(tw, int.MaxValue), Wrap).Height;
            return Ui.Body.Height + Ui.S(2) + dh + 2 * Ui.S(10);
        }

        public override Size GetPreferredSize(Size proposed)
        {
            int w = proposed.Width > 0 ? proposed.Width : Width, h = 2 * Ui.Hair + Math.Max(0, Items.Count - 1) * Ui.Hair;
            foreach (OptionItem o in Items) h += RowH(o, TextW(w));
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

        void Choose(int i)
        {
            if (i < 0 || i >= Items.Count || !Items[i].Enabled) return;
            bool changed = i != Selected;
            Selected = focus = i;
            Announce();
            Invalidate();
            if (changed && SelectedChanged != null) SelectedChanged(this, EventArgs.Empty);
        }

        void Announce()
        {
            if (focus >= 0 && focus < Items.Count)
            {
                OptionItem o = Items[focus];
                AccessibleName = o.Title + ", " + o.Badge + ", " + o.Detail + (focus == Selected ? ", selected" : "");
                AccessibilityNotifyClients(AccessibleEvents.NameChange, -1);
            }
        }

        protected override bool IsInputKey(Keys k) { return k == Keys.Up || k == Keys.Down || base.IsInputKey(k); }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            int step = e.KeyCode == Keys.Up ? -1 : e.KeyCode == Keys.Down ? 1 : 0;
            if (step != 0)
            {
                int i = focus < 0 ? Math.Max(Selected, 0) : focus + step;
                while (i >= 0 && i < Items.Count && !Items[i].Enabled) i += step;
                if (i >= 0 && i < Items.Count) Choose(i);
                e.Handled = true;
            }
            base.OnKeyDown(e);
        }

        protected override void OnGotFocus(EventArgs e) { if (focus < 0) focus = Math.Max(Selected, 0); base.OnGotFocus(e); Announce(); Invalidate(); }
        protected override void OnLostFocus(EventArgs e) { base.OnLostFocus(e); Invalidate(); }
        protected override void OnMouseMove(MouseEventArgs e) { int i = RowAt(e.Location); if (i != hover) { hover = i; Invalidate(); } base.OnMouseMove(e); }
        protected override void OnMouseLeave(EventArgs e) { hover = -1; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { Focus(); pressed = RowAt(e.Location); Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { int i = RowAt(e.Location); if (i == pressed) Choose(i); pressed = -1; Invalidate(); base.OnMouseUp(e); }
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
            int d = Ui.Even(20), tl = TextLeft, tw = TextW(Width);
            for (int i = 0; i < Items.Count; i++)
            {
                OptionItem o = Items[i];
                Rectangle r = RowRect(i);
                Visual v = !o.Enabled ? Visual.Disabled : pressed == i ? Visual.Pressed : hover == i ? Visual.Hover : Visual.Rest;
                if (v == Visual.Hover || v == Visual.Pressed)
                {
                    Color fill = v == Visual.Hover ? t.ControlHover : t.ControlPressed;
                    float rTop = i == 0 ? rad - Ui.Hair : 0, rBot = i == Items.Count - 1 ? rad - Ui.Hair : 0;
                    using (GraphicsPath p = RoundEnds(r, rTop, rBot))
                    using (var b = new SolidBrush(fill)) g.FillPath(b, p);
                }
                Color title = v == Visual.Disabled ? t.TextDisabled : v == Visual.Hover && t.Mode == ThemeMode.HighContrast ? t.HoverText : t.Text;
                Color sub = v == Visual.Disabled ? t.TextDisabled : v == Visual.Hover && t.Mode == ThemeMode.HighContrast ? t.HoverText : t.TextSecondary;
                Draw.Radio(g, r.X + Ui.S(16) - Ui.Hair + d / 2, r.Y + Ui.S(10) + Ui.Body.Height / 2, d, i == Selected, v);
                int ty = r.Y + Ui.S(10), badgeW = TextRenderer.MeasureText(o.Badge, Ui.Small, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding).Width;
                TextRenderer.DrawText(g, o.Title, Ui.Body, new Rectangle(tl, ty, Math.Max(10, tw - badgeW - Ui.S(12)), Ui.Body.Height), title,
                    TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
                TextRenderer.DrawText(g, o.Badge, Ui.Small, new Rectangle(tl + tw - badgeW, ty, badgeW, Ui.Body.Height), sub,
                    TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
                int detailH = RowH(o, tw) - Ui.Body.Height - Ui.S(2) - 2 * Ui.S(10);
                TextRenderer.DrawText(g, Draw.BreakPath(o.Detail, Ui.Small, tw), Ui.Small, new Rectangle(tl, ty + Ui.Body.Height + Ui.S(2), tw, detailH), sub, Wrap);
                if (i < Items.Count - 1)
                    using (var b = new SolidBrush(t.Divider)) g.FillRectangle(b, r.X, r.Bottom, r.Width, Ui.Hair);
            }
            Draw.StrokeRound(g, t.CardStroke, card, rad, Ui.Hair);
            if (Focused && ShowFocusCues && focus >= 0 && focus < Items.Count)
            {
                Rectangle f = RowRect(focus);
                if (focus == 0) { f.Y -= Ui.Hair; f.Height += Ui.Hair; }
                if (focus == Items.Count - 1) f.Height += Ui.Hair;
                f.X -= Ui.Hair;
                f.Width += 2 * Ui.Hair;
                Draw.FocusRing(g, f, Items.Count == 1 ? rad : Ui.S(4));
            }
        }

        static GraphicsPath RoundEnds(Rectangle r, float top, float bottom)
        {
            var p = new GraphicsPath();
            if (top > 0)
            {
                p.AddArc(r.X, r.Y, 2 * top, 2 * top, 180, 90);
                p.AddArc(r.Right - 2 * top, r.Y, 2 * top, 2 * top, 270, 90);
            }
            else p.AddLine(r.X, r.Y, r.Right, r.Y);
            if (bottom > 0)
            {
                p.AddArc(r.Right - 2 * bottom, r.Bottom - 2 * bottom, 2 * bottom, 2 * bottom, 0, 90);
                p.AddArc(r.X, r.Bottom - 2 * bottom, 2 * bottom, 2 * bottom, 90, 90);
            }
            else p.AddLine(r.Right, r.Bottom, r.X, r.Bottom);
            p.CloseFigure();
            return p;
        }
    }

    // The right side of the window: a lighter layer whose top-left corner is rounded, on the window's base colour.
    public class LayerPanel : Panel
    {
        public LayerPanel() { DoubleBuffered = true; ResizeRedraw = true; }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            float rad = Ui.S(8), big = 4 * rad;
            var r = new RectangleF(0, 0, Width + big, Height + big);       // the far corners lie outside the panel
            Draw.FillRound(g, t.Layer, r, rad);
            Draw.StrokeRound(g, t.LayerStroke, r, rad, Ui.Hair);
        }
    }

    // Every state of every drawn part in one picture, and beside it (FILE.json) where each disc is, for measuring.
    public static class Sheet
    {
        public static void Render(string file)
        {
            Tokens t = Ui.T;
            int w = Ui.S(960), h = Ui.S(600);
            var json = new StringBuilder("[");
            using (var bmp = new Bitmap(w, h, System.Drawing.Imaging.PixelFormat.Format24bppRgb))
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.Clear(t.Layer);
                Draw.Prepare(g);
                int x0 = Ui.S(24), y = Ui.S(16);
                Caption(g, "Step discs (24 px): pending 1-8, current, ok, warning, bad", x0, ref y);
                int d = Ui.Even(24), step = Ui.Even(36), cy = y + d / 2;
                using (var b = new SolidBrush(t.Base)) g.FillRectangle(b, 0, y - Ui.S(6), w, d + Ui.S(12));
                string sep = "";
                for (int i = 1; i <= 8; i++)
                {
                    int cx = x0 + d / 2 + (i - 1) * step;
                    Draw.StepDisc(g, cx, cy, d, StepState.Pending, false, i);
                    json.AppendFormat("{0}{{\"kind\":\"pending{1}\",\"cx\":{2},\"cy\":{3},\"d\":{4}}}", sep, i, cx, cy, d);
                    sep = ",";
                }
                for (int i = 1; i <= 8; i++)
                {
                    int cx = x0 + d / 2 + (i + 7) * step;
                    Draw.StepDisc(g, cx, cy, d, StepState.Pending, true, i);
                    json.AppendFormat("{0}{{\"kind\":\"current{1}\",\"cx\":{2},\"cy\":{3},\"d\":{4}}}", sep, i, cx, cy, d);
                }
                StepState[] marks = { StepState.Ok, StepState.Warn, StepState.Bad };
                for (int i = 0; i < 3; i++)
                {
                    int cx = x0 + d / 2 + (i + 16) * step;
                    Draw.StepDisc(g, cx, cy, d, marks[i], false, 1);
                    json.AppendFormat("{0}{{\"kind\":\"{1}\",\"cx\":{2},\"cy\":{3},\"d\":{4}}}", sep, marks[i], cx, cy, d);
                }
                y += d + Ui.S(16);
                Caption(g, "Status marks (16 px): ok, warning, bad, pending", x0, ref y);
                int sd = Ui.Even(16), sy = y + sd / 2;
                StepState[] st = { StepState.Ok, StepState.Warn, StepState.Bad, StepState.Pending };
                for (int i = 0; i < 4; i++)
                {
                    int cx = x0 + sd / 2 + i * Ui.Even(28);
                    Draw.StatusDisc(g, cx, sy, sd, st[i]);
                    if (st[i] != StepState.Pending)
                        json.AppendFormat("{0}{{\"kind\":\"status{1}\",\"cx\":{2},\"cy\":{3},\"d\":{4}}}", sep, st[i], cx, sy, sd);
                }
                y += sd + Ui.S(16);
                Caption(g, "Buttons: rest, hover, pressed, focused, disabled", x0, ref y);
                Visual[] vs = { Visual.Rest, Visual.Hover, Visual.Pressed, Visual.Rest, Visual.Disabled };
                string[] names = { "Rest", "Hover", "Pressed", "Focused", "Disabled" };
                for (int p = 0; p < 2; p++)
                {
                    for (int i = 0; i < 5; i++)
                    {
                        var r = new Rectangle(x0 + i * Ui.S(112), y, Ui.S(100), Ui.S(32));
                        Draw.Button(g, r, names[i], Ui.Body, p == 0, vs[i], i == 3, t.Layer);
                    }
                    y += Ui.S(40);
                }
                y += Ui.S(8);
                Caption(g, "Radio: off, off hover, on, on hover, disabled", x0, ref y);
                int rd = Ui.Even(20), ry = y + rd / 2;
                for (int i = 0; i < 5; i++)
                {
                    int cx = x0 + rd / 2 + i * Ui.Even(36);
                    Draw.Radio(g, cx, ry, rd, i == 2 || i == 3, i == 1 || i == 3 ? Visual.Hover : i == 4 ? Visual.Disabled : Visual.Rest);
                }
                y += rd + Ui.S(16);
                Caption(g, "Type: heading 21, body 10.5, small 9 pt", x0, ref y);
                TextRenderer.DrawText(g, "Just Cause 3", Ui.Heading, new Point(x0, y), t.Text);
                y += Ui.Heading.Height + Ui.S(4);
                TextRenderer.DrawText(g, "The editor lives inside the game's own folder.", Ui.Body, new Point(x0, y), t.Text);
                y += Ui.Body.Height + Ui.S(2);
                TextRenderer.DrawText(g, "E:\\SteamLibrary\\steamapps\\common\\Just Cause 3", Ui.Small, new Point(x0, y), t.TextSecondary);
                bmp.Save(file, System.Drawing.Imaging.ImageFormat.Png);
            }
            json.Append("]");
            File.WriteAllText(file + ".json", json.ToString());
        }

        static void Caption(Graphics g, string s, int x, ref int y)
        {
            TextRenderer.DrawText(g, s, Ui.SmallSemibold, new Point(x, y), Ui.T.TextSecondary);
            y += Ui.SmallSemibold.Height + Ui.S(10);
        }
    }
}
