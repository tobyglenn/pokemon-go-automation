using System;
using System.Drawing;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("PoGO Fleet Companion")]
[assembly: System.Reflection.AssemblyVersion("1.0.1.0")]
namespace PoGoFleet {
    sealed class Fleet : Form {
        readonly TextBox address = new TextBox { Width = 270 };
        readonly TextBox token = new TextBox { Width = 185, UseSystemPasswordChar = true };
        readonly Button connect = ActionButton("Connect");
        readonly Button plan = ActionButton("Plan");
        readonly Button run = ActionButton("Run...");
        readonly Button stop = ActionButton("Stop job...");
        readonly ComboBox workflow = new ComboBox { Width = 195, DropDownStyle = ComboBoxStyle.DropDownList };
        readonly Label status = new Label { AutoSize = true, ForeColor = Color.DarkSlateGray };
        readonly ListView phones = Table("Phone", "Platform", "State");
        readonly ListView jobs = Table("Job", "Status", "ID");
        readonly TextBox output = new TextBox {
            ReadOnly = true, Multiline = true, ScrollBars = ScrollBars.Both, WordWrap = false,
            BackColor = Color.FromArgb(18, 34, 50), ForeColor = Color.Honeydew,
            Font = new Font("Consolas", 10), Dock = DockStyle.Fill
        };
        readonly Timer timer = new Timer { Interval = 3000 };
        Bridge bridge;
        bool busy, online;
        string currentLog, machine;
        long offset;

        static Button ActionButton(string title) {
            return new Button { Text = title, AutoSize = true, FlatStyle = FlatStyle.System };
        }
        static ListView Table(string first, string second, string third) {
            var view = new ListView { View = View.Details, FullRowSelect = true, MultiSelect = false,
                HideSelection = false, Dock = DockStyle.Fill, HeaderStyle = ColumnHeaderStyle.Nonclickable };
            view.Columns.Add(first, 210);
            view.Columns.Add(second, 100);
            view.Columns.Add(third, 130);
            return view;
        }
        static FlowLayoutPanel Row(params Control[] controls) {
            var panel = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = true };
            panel.Controls.AddRange(controls);
            return panel;
        }
        static Label Caption(string text) {
            return new Label { AutoSize = true, Text = text, Padding = new Padding(0, 6, 0, 0) };
        }
        Fleet() {
            Text = "PoGO Fleet   /   Windows Companion";
            Font = new Font("Segoe UI", 10);
            BackColor = Color.FromArgb(242, 246, 251);
            ClientSize = new Size(1050, 700);
            MinimumSize = new Size(820, 570);
            Padding = new Padding(16);
            StartPosition = FormStartPosition.CenterScreen;
            var grid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 7 };
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 48));
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 52));
            for (int i = 0; i < 7; i++)
                grid.RowStyles.Add(i == 3 || i == 6 ? new RowStyle(SizeType.Percent, 50) : new RowStyle(SizeType.AutoSize));
            Controls.Add(grid);
            var header = Caption("PoGO Fleet    /    Remote control");
            header.Font = new Font("Segoe UI Semibold", 16);
            var rows = new Control[] { header, Row(Caption("Mac URL"), address, Caption("Fleet token"), token, connect),
                status, phones, Row(Caption("Selected phone"), workflow, plan, run, stop),
                Caption("Selected job   /   Live output"), output };
            for (int i = 0; i < rows.Length; i++) {
                grid.Controls.Add(rows[i], 0, i);
                if (i != 3) grid.SetColumnSpan(rows[i], 2);
            }
            grid.Controls.Add(jobs, 1, 3);
            workflow.Items.AddRange(new[] { "Buddy care", "Gifts", "GO Plus reconnect", "Training battle", "Gym feeding", "GO Battle League" });
            workflow.SelectedIndex = 0;
            connect.Click += async (s,e) => await Execute(Toggle);
            timer.Tick += async (s,e) => await Execute(Poll);
            plan.Click += async (s,e) => await Execute(() => Launch(true));
            run.Click += async (s,e) => await Execute(() => Launch(false));
            stop.Click += async (s,e) => await Execute(Stop);
            phones.SelectedIndexChanged += (s,e) => Buttons();
            jobs.SelectedIndexChanged += (s,e) => Buttons();
            FormClosed += (s,e) => { timer.Dispose(); if (bridge != null) bridge.Dispose(); };
            ResetView();
        }
        void ResetView() {
            phones.Items.Clear();
            jobs.Items.Clear();
            online = false;
            output.Clear();
            currentLog = null;
            status.Text = "Enter the Mac bridge URL including port 8795. Only use HTTP on a trusted network.";
            Buttons();
        }
        T Selected<T>(ListView view) where T : class {
            return view.SelectedItems.Count == 1 ? view.SelectedItems[0].Tag as T : null;
        }
        void Buttons() {
            var phone = Selected<Phone>(phones);
            var job = Selected<Job>(jobs);
            connect.Text = bridge == null ? "Connect" : "Disconnect";
            connect.Enabled = !busy;
            token.Enabled = address.Enabled = !busy && bridge == null;
            plan.Enabled = run.Enabled = !busy && online && phone != null && phone.Ready;
            stop.Enabled = !busy && online && job != null && job.status == "running";
        }
        async Task Execute(Func<Task> action) {
            if (busy) return;
            busy = true;
            Buttons();
            try { await action(); }
            catch (Exception ex) {
                if (IsDisposed) return;
                online = false;
                status.Text = ex is ArgumentException || ex is InvalidOperationException ?
                    ex.Message : "Request failed. Check the host and network.";
                if (action != (Func<Task>)Poll)
                    MessageBox.Show(this, status.Text + "\nCheck the job list before retrying.", "PoGO Fleet");
            }
            finally { busy = false; if (!IsDisposed) Buttons(); }
        }
        bool Confirm(string message) {
            return MessageBox.Show(this, message, Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }
        async Task Toggle() {
            if (bridge != null) {
                timer.Stop();
                bridge.Dispose();
                bridge = null;
                ResetView();
                return;
            }
            Uri target = Bridge.Endpoint(address.Text);
            if (target.Scheme == "http" && !Confirm("HTTP sends the token and logs unencrypted. Only connect on a trusted network.\n\nConnect to " + target + "?")) return;
            bridge = new Bridge(address.Text, token.Text);
            token.Clear();
            status.Text = "Connecting...";
            try { await Poll(); if (!IsDisposed) timer.Start(); }
            catch { bridge.Dispose(); bridge = null; throw; }
        }
        // Reuse rows when data is unchanged so polling preserves selection and scrolling.
        static void UpdateRow(ListView view, int index, string key, object value, params string[] fields) {
            if (view.Items.Count == index) view.Items.Add(new ListViewItem(fields));
            var item = view.Items[index];
            item.Name = key;
            item.Tag = value;
            for (int i = 0; i < fields.Length; i++)
                if (item.SubItems[i].Text != fields[i]) item.SubItems[i].Text = fields[i];
        }
        static void Finish(ListView view, int count, string select) {
            while (view.Items.Count > count) view.Items.RemoveAt(view.Items.Count - 1);
            foreach (ListViewItem item in view.Items) item.Selected = item.Name == select;
        }
        Task Poll() { return RefreshHost(null); }
        async Task RefreshHost(string newJob) {
            var data = await bridge.Status();
            if (IsDisposed) return;
            var phone = Selected<Phone>(phones);
            var job = Selected<Job>(jobs);
            int i = 0;
            foreach (var p in data.devices) UpdateRow(phones, i++, p.name, p, p.name, p.platform, p.State);
            Finish(phones, i, phone == null ? null : phone.name);
            i = 0;
            foreach (var j in data.jobs) UpdateRow(jobs, i++, j.id, j, j.title, j.status, j.id);
            Finish(jobs, i, newJob ?? (job == null ? null : job.id));
            machine = data.machine;
            online = true;
            status.Text = machine + "    /    " + data.devices.Count(p => p.connected) + " connected    /    " +
                data.jobs.Count(j => j.status == "running") + " running    /    " + DateTime.Now.ToLongTimeString() +
                (data.probe_errors != null && data.probe_errors.Length > 0 ? "    /    Check device errors on host" : "");
            job = Selected<Job>(jobs);
            if (currentLog != (job == null ? null : job.id)) {
                output.Clear();
                currentLog = job == null ? null : job.id;
                offset = job == null ? 0 : Math.Max(0, job.log_size - 65536);
            }
            if (job == null || offset == job.log_size) return;
            var part = await bridge.Log(job.id, offset);
            if (IsDisposed || Selected<Job>(jobs) != job) return;
            offset = part.next_offset;
            output.AppendText((part.text ?? "").Replace("\r\n", "\n").Replace("\n", "\r\n"));
            if (output.TextLength > 150000) {
                output.Select(0, output.TextLength - 100000);
                output.SelectedText = "";
                output.SelectionStart = output.TextLength;
                output.ScrollToCaret();
            }
        }
        async Task Launch(bool preview) {
            var phone = Selected<Phone>(phones);
            var step = Bridge.Steps[workflow.SelectedIndex];
            if (!preview && !Confirm("Run " + workflow.Text + " on " + phone.name + " via " + machine +
                "?\n\nThis acts in the game and can consume items. Check your plan and the phone first.")) return;
            var reply = await bridge.Start(phone, step, preview);
            if (!IsDisposed) await RefreshHost(reply.job.id);
        }
        async Task Stop() {
            var job = Selected<Job>(jobs);
            if (!Confirm("Stop this entire job on " + machine + "? It may involve multiple phones.\n\n" +
                job.title + " (" + job.id + ")")) return;
            await bridge.Stop(job.id);
            if (!IsDisposed) await Poll();
        }
        [STAThread] static int Main(string[] args) {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = new Fleet()) {
                if (args.Contains("--self-test")) {
                    window.CreateControl();
                    return window.run.Enabled || window.stop.Enabled || !window.connect.Enabled ? 1 : 0;
                }
                Application.Run(window);
            }
            return 0;
        }
    }
}
