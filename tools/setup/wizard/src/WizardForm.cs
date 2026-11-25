// The wizard's window (prototype of docs/work-plans/installer-style.md): the step rail on the window's base colour, the page on a lighter
// layer with a rounded top-left corner, the buttons below the page.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;
using Microsoft.Win32;

namespace Jc3Setup
{
    public enum StepState { Pending, Ok, Warn, Bad }

    // What the steps learn and the later steps need.
    public class Session
    {
        public Release Release;
        public GameInfo Game;
        public GodotInfo Godot;
        public PythonInfo Python;
        public string GameArg;
        public Func<Dictionary<string, object>> Choices;     // the game settings page's choices, asked at the install
        public string InstalledPython, Packages;            // after the install: the private environment's python.exe, numpy and Pillow's versions
    }

    public class WizardForm : Form
    {
        public readonly Session Session = new Session();
        readonly List<StepPage> pages = new List<StepPage>();
        readonly RailPanel rail;
        readonly LayerPanel layer;
        readonly Panel host, footer;
        readonly FluentButton back, next, cancel;
        int current = -1;

        public WizardForm(Release rel, string gameArg)
        {
            Session.Release = rel;
            Session.GameArg = gameArg;
            Text = "JC3 Map Editor setup" + (rel.Version == "dev" ? " (development build)" : " " + rel.Version);
            AutoScaleMode = AutoScaleMode.None;
            Font = Ui.Body;
            ClientSize = new Size(Ui.S(960), Ui.S(640));
            MinimumSize = SizeFromClientSize(new Size(Ui.S(820), Ui.S(540)));
            StartPosition = FormStartPosition.CenterScreen;
            Icon = Theme.MakeAppIcon(Ui.S(32));

            rail = new RailPanel(pages);
            rail.Dock = DockStyle.Left;
            rail.Width = Ui.S(232);

            layer = new LayerPanel();
            layer.Dock = DockStyle.Fill;

            host = new Panel();
            // vertical scrolling only: the page always takes the host's width, so a horizontal bar would only ever show by rounding. The order
            // matters: WinForms ignores these while AutoScroll is on.
            host.AutoScroll = false;
            host.HorizontalScroll.Enabled = false;
            host.HorizontalScroll.Visible = false;
            host.HorizontalScroll.Maximum = 0;
            host.AutoScroll = true;
            host.HandleCreated += delegate { Theme.ApplyToNative(host, Ui.T); };
            host.Resize += delegate { Reflow(); };

            footer = new Panel();
            footer.Paint += delegate(object s, PaintEventArgs e)
            {
                using (var b = new SolidBrush(Ui.T.CardStroke)) e.Graphics.FillRectangle(b, 0, 0, footer.Width, Ui.Hair);
            };
            cancel = new FluentButton("Cancel", false);
            next = new FluentButton("Next", true);
            back = new FluentButton("Back", false);
            footer.Controls.Add(back);
            footer.Controls.Add(next);
            footer.Controls.Add(cancel);
            footer.Resize += delegate { LayoutButtons(); };
            back.Click += delegate { GoTo(current - 1); };
            next.Click += delegate { if (current == pages.Count - 1) Close(); else GoTo(current + 1); };
            cancel.Click += delegate { Close(); };
            AcceptButton = next;
            CancelButton = cancel;

            layer.Controls.Add(host);
            layer.Controls.Add(footer);
            layer.Layout += delegate { LayoutLayer(); };
            Controls.Add(layer);
            Controls.Add(rail);
            ApplyColors();

            Add(new GamePage());
            Add(new GodotPage());
            Add(new PythonPage());
            Add(new SteamPage());
            Add(new SettingsPage());
            Add(new InstallPage());
            Add(new DataPage());
            Add(new DonePage());
            SystemEvents.UserPreferenceChanged += OnPreferenceChanged;
            PerformLayout();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) SystemEvents.UserPreferenceChanged -= OnPreferenceChanged;      // a static event: it would keep the form alive
            base.Dispose(disposing);
        }

        bool busy;

        // True while the install or the game data runs: Back and Cancel wait, and closing the window asks first.
        public bool Busy
        {
            get { return busy; }
            set { busy = value; Refresh2(); }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (busy && e.CloseReason == CloseReason.UserClosing)
            {
                if (MessageBox.Show(this, "The setup is still working. Close it anyway? What is done so far is kept; running the setup again continues.",
                    "JC3 Map Editor setup", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                {
                    e.Cancel = true;
                    return;
                }
            }
            base.OnFormClosing(e);
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            Engine.Cleanup();
        }

        // The player switched light/dark, the accent, or high contrast while the wizard is open.
        void OnPreferenceChanged(object sender, UserPreferenceChangedEventArgs e)
        {
            if (e.Category != UserPreferenceCategory.General && e.Category != UserPreferenceCategory.Color
                && e.Category != UserPreferenceCategory.VisualStyle && e.Category != UserPreferenceCategory.Accessibility) return;
            if (InvokeRequired) { BeginInvoke(new MethodInvoker(Retheme)); return; }
            Retheme();
        }

        void Retheme()
        {
            Ui.T = Theme.Build(Theme.CurrentMode());
            ApplyColors();
            if (IsHandleCreated) Theme.ApplyToWindow(Handle, Ui.T);
            Theme.ApplyToNative(host, Ui.T);
            if (current >= 0) pages[current].Open();
            Invalidate(true);
        }

        void ApplyColors()
        {
            Tokens t = Ui.T;
            BackColor = t.Base;
            ForeColor = t.Text;
            rail.BackColor = t.Base;
            layer.BackColor = t.Base;
            host.BackColor = t.Layer;
            footer.BackColor = t.Layer;
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            Theme.ApplyToWindow(Handle, Ui.T);
        }

        void Add(StepPage p)
        {
            p.Wizard = this;
            p.Index = pages.Count;
            pages.Add(p);
        }

        void LayoutLayer()
        {
            int inset = Ui.S(8), h = Ui.S(64);
            footer.SetBounds(Ui.Hair, layer.Height - h, Math.Max(0, layer.Width - Ui.Hair), h);
            host.SetBounds(inset, inset, Math.Max(0, layer.Width - inset), Math.Max(0, layer.Height - h - inset));
        }

        void LayoutButtons()
        {
            int x = footer.Width - Ui.S(24);
            foreach (FluentButton b in new FluentButton[] { cancel, next, back })
            {
                Size s = b.GetPreferredSize(Size.Empty);
                x -= s.Width;
                b.SetBounds(x, (footer.Height - s.Height) / 2, s.Width, s.Height);
                x -= b == cancel ? Ui.S(16) : Ui.S(8);
            }
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            if (current < 0) GoTo(0);
        }

        public int StepCount { get { return pages.Count; } }

        public void GoTo(int index)
        {
            if (index < 0 || index >= pages.Count) return;
            Trace.Line("goto " + (index + 1) + ": start");
            current = index;
            StepPage p = pages[index];
            host.Controls.Clear();
            host.AutoScrollPosition = Point.Empty;
            host.Controls.Add(p);
            p.Open();
            Refresh2();
            Trace.Line("goto " + (index + 1) + ": shown");
        }

        // The page's height follows its content at the current width; the host scrolls when it is taller than the window.
        public void Reflow()
        {
            if (current < 0) return;
            StepPage p = pages[current];
            int w = host.ClientSize.Width;
            int h = p.GetPreferredSize(new Size(w, 0)).Height;
            host.AutoScrollMinSize = new Size(0, h);
            if (host.ClientSize.Width != w)
            {
                // the vertical scroll bar came or went with that height: lay out again at the width that is left, so the page never
                // reaches under the scroll bar (which would add a horizontal one)
                w = host.ClientSize.Width;
                h = p.GetPreferredSize(new Size(w, 0)).Height;
                host.AutoScrollMinSize = new Size(0, h);
            }
            p.SetBounds(0, host.AutoScrollPosition.Y, w, h);
            p.PerformLayout();
        }

        public void Refresh2()
        {
            if (current < 0) return;
            StepPage p = pages[current];
            rail.Current = current;
            rail.Invalidate();
            back.Enabled = current > 0 && !busy;
            next.Enabled = p.CanGoOn && !busy;
            cancel.Enabled = !busy;
            next.Text = current == pages.Count - 1 ? "Close" : "Next";
            LayoutButtons();
        }
    }

    // The steps, each with its number or its mark.
    class RailPanel : Panel
    {
        readonly List<StepPage> pages;
        public int Current;

        public RailPanel(List<StepPage> pages)
        {
            this.pages = pages;
            DoubleBuffered = true;
            ResizeRedraw = true;
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            // A row is 40 high, or what the text needs when the player's "Text size" setting makes it taller; always even, so the
            // disc's centre stays on a pixel edge.
            int need = Ui.Body.Height + Ui.S(8);
            int rowH = Math.Max(Ui.Even(40), need + (need & 1)), gap = Ui.S(4), inset = Ui.S(8), d = Ui.Even(24), y = Ui.S(8);
            int cx = inset + Ui.S(12) + d / 2, textLeft = cx + d / 2 + Ui.S(12);
            for (int i = 0; i < pages.Count; i++)
            {
                StepPage p = pages[i];
                bool cur = i == Current;
                var row = new Rectangle(inset, y, Width - 2 * inset, rowH);
                if (cur)
                {
                    Draw.FillRound(g, t.NavSelected, row, Ui.S(4));
                    int ih = Ui.Even(16), iw = Math.Max(3, Ui.S(3));
                    Draw.FillRound(g, t.Mode == ThemeMode.HighContrast ? t.NavSelectedText : t.Accent, new Rectangle(row.X, row.Y + (row.Height - ih) / 2, iw, ih), iw / 2f);
                }
                Draw.StepDisc(g, cx, row.Y + row.Height / 2, d, p.State, cur, i + 1);
                Color ink = cur ? t.NavSelectedText : p.State == StepState.Pending ? t.TextSecondary : t.Text;
                TextRenderer.DrawText(g, p.RailTitle, cur ? Ui.BodySemibold : Ui.Body, new Rectangle(textLeft, y, Width - inset - textLeft - Ui.S(8), rowH), ink,
                    TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
                y += rowH + gap;
            }
        }
    }

    // One step. A page fills itself in Open(): header, a few lines of plain text, status lines, buttons.
    public abstract class StepPage : VStack
    {
        public WizardForm Wizard;
        public int Index;
        public string RailTitle = "";
        public string Heading = "";
        public StepState State = StepState.Pending;
        protected Image icon;
        protected int IconSize { get { return Ui.S(40); } }
        StatusCard card;
        WrapRow actions;
        int pendingGap, focusIndex;

        protected StepPage()
        {
            Padding = new Padding(Ui.S(24), Ui.S(16), Ui.S(32), Ui.S(16));
            MaxContent = Ui.S(720);
            Margin = Padding.Empty;              // (a margin would reach past the host's width and add a scroll bar)
        }

        public virtual bool CanGoOn { get { return true; } }

        public abstract void Open();

        static void Focusables(Control c, List<Control> into)
        {
            foreach (Control x in c.Controls)
            {
                if (x.TabStop && x.CanSelect) into.Add(x);
                Focusables(x, into);
            }
        }

        protected void Begin()
        {
            // a page is rebuilt after every action: the keyboard must stay where it was
            var old = new List<Control>();
            Focusables(this, old);
            focusIndex = -1;
            for (int i = 0; i < old.Count; i++) if (old[i].Focused) focusIndex = i;
            BackColor = Ui.T.Layer;
            SuspendLayout();
            while (Controls.Count > 0) { Control c = Controls[0]; Controls.RemoveAt(0); c.Dispose(); }
            card = null;
            actions = null;
            pendingGap = 0;
            var head = new HeaderPanel(icon, "Step " + (Index + 1) + " of " + Wizard.StepCount, Heading, Index + 1);
            Block(head, 0, Ui.S(16));
        }

        protected void End()
        {
            ResumeLayout(false);
            Wizard.Reflow();
            Wizard.Refresh2();
            if (focusIndex >= 0)
            {
                var now = new List<Control>();
                Focusables(this, now);
                if (now.Count > 0) now[Math.Min(focusIndex, now.Count - 1)].Focus();
            }
        }

        void Block(Control c, int top, int bottom)
        {
            c.Margin = new Padding(0, top + pendingGap, 0, bottom);
            pendingGap = 0;
            Controls.Add(c);
        }

        protected void AddBlock(Control c, int top, int bottom)
        {
            card = null;
            actions = null;
            Block(c, top, bottom);
        }

        protected void Para(string text) { AddBlock(new TextBlock(text, Ui.Body, false), 0, Ui.S(12)); }

        protected void Note(string text) { AddBlock(new TextBlock(text, Ui.Small, true), 0, Ui.S(8)); }

        protected void Status(StepState s, string text) { Status(s, text, null); }

        protected void Status(StepState s, string text, string detail)
        {
            if (card == null)
            {
                card = new StatusCard();
                actions = null;
                Block(card, Ui.S(4), Ui.S(12));
            }
            card.Add(s, text, detail);
        }

        protected Button Action(string text, EventHandler click)
        {
            if (actions == null)
            {
                actions = new WrapRow();
                actions.BackColor = Ui.T.Layer;
                card = null;
                Block(actions, Ui.S(4), Ui.S(8));
            }
            var b = new FluentButton(text, false);
            b.Click += click;
            actions.Controls.Add(b);
            return b;
        }

        protected void Gap(int height) { pendingGap += Ui.S(height); card = null; actions = null; }

        protected Image IconOf(string exe) { return Theme.ExeIcon(exe, IconSize); }
    }

    // The top of a page: the tool's icon (or a neutral tile with the step's number until the tool is found), "Step n of m", the step's name.
    class HeaderPanel : Control
    {
        readonly Image icon;
        readonly string small, big;
        readonly int number;

        public HeaderPanel(Image icon, string small, string big, int number)
        {
            this.icon = icon;
            this.small = small;
            this.big = big;
            this.number = number;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            AccessibleRole = AccessibleRole.StaticText;
            AccessibleName = small + ": " + big;
        }

        int TextHeight { get { return Ui.Small.Height + Ui.Heading.Height - Ui.S(2); } }

        public override Size GetPreferredSize(Size proposed) { return new Size(proposed.Width, Math.Max(Ui.S(48), TextHeight)); }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            Draw.Prepare(g);
            Tokens t = Ui.T;
            g.Clear(Parent != null ? Parent.BackColor : t.Layer);
            int size = Ui.Even(40), cy = Height / 2;
            var box = new Rectangle(0, cy - size / 2, size, size);
            if (icon != null) g.DrawImage(icon, box);
            else
            {
                Draw.FillRound(g, t.TileFill, box, Ui.S(8));
                Draw.StrokeRound(g, t.TileStroke, box, Ui.S(8), Ui.Hair);
                Draw.StepDigit(g, box.X + size / 2, box.Y + size / 2, size * 0.46f, number, t.TextTertiary);
            }
            int x = size + Ui.S(16), top = (Height - TextHeight) / 2;
            TextRenderer.DrawText(g, small, Ui.Small, new Point(x, top), t.TextSecondary, TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
            TextRenderer.DrawText(g, big, Ui.Heading, new Point(x, top + Ui.Small.Height - Ui.S(2)), t.Text, TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
        }
    }
}
