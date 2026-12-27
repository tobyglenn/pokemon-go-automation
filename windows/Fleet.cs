using System;
using System.Drawing;
using System.Linq;
using System.IO;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("PoGO Fleet Host")]
[assembly: System.Reflection.AssemblyVersion("1.0.2.0")]
namespace PoGoFleet {
    sealed class Fleet : Form {
        readonly CheckBox all = new CheckBox { Text = "All available phones", AutoSize = true, Padding = new Padding(0, 5, 0, 0) };
        readonly Button refresh = ActionButton("Refresh");
        readonly Button setup = ActionButton("USB setup");
        readonly Button plan = ActionButton("Plan");
        readonly Button run = ActionButton("Run...");
        readonly Button stop = ActionButton("Stop job...");
        readonly ComboBox workflow = new ComboBox { Width = 224, DropDownStyle = ComboBoxStyle.DropDownList };
        readonly Label status = new Label { AutoSize = true, ForeColor = Color.DarkSlateGray };
        readonly ListView phones = Table("Phone", "Platform", "State");
        readonly ListView jobs = Table("Job", "Status", "ID");
        readonly TextBox output = new TextBox {
            ReadOnly = true, Multiline = true, ScrollBars = ScrollBars.Both, WordWrap = false,
            BackColor = Color.FromArgb(18, 34, 50), ForeColor = Color.Honeydew,
            Font = new Font("Consolas", 10), Dock = DockStyle.Fill
        };
        readonly Timer timer = new Timer { Interval = 3000 };
        LocalHost host;
        Bridge bridge { get { return host.Client; } }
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
            Text = "PoGO Fleet   /   Windows Host";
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
            var header = Caption("PoGO Fleet    /    Android on this PC");
            header.Font = new Font("Segoe UI Semibold", 16);
            var rows = new Control[] { header, Row(refresh, setup, Caption("Connect unlocked Android phones via USB and allow debugging on each phone.")),
                status, phones, Row(all, workflow, plan, run, stop),
                Caption("Selected job   /   Live output"), output };
            for (int i = 0; i < rows.Length; i++) {
                grid.Controls.Add(rows[i], 0, i);
                if (i != 3) grid.SetColumnSpan(rows[i], 2);
            }
            grid.Controls.Add(jobs, 1, 3);
            workflow.Items.AddRange(new[] {
                "Starter (no trades)", "GO Plus reconnect", "Buddy care", "Training battle",
                "Mega Evolution", "Gym feeding", "Item bag cleanup", "Claim research rewards",
                "Gifts", "GO Battle League", "Second buddy round"
            });
            workflow.SelectedIndex = 0;
            setup.Click += async (s,e) => await Execute(() => SetupUsb(true));
            all.CheckedChanged += (s,e) => { phones.Enabled = !all.Checked; Buttons(); };
            refresh.Click += async (s,e) => await Execute(Connect);
            Shown += async (s,e) => await Execute(Connect);
            timer.Tick += async (s,e) => await Execute(Poll);
            plan.Click += async (s,e) => await Execute(() => Launch(true));
            run.Click += async (s,e) => await Execute(() => Launch(false));
            stop.Click += async (s,e) => await Execute(Stop);
            phones.SelectedIndexChanged += (s,e) => Buttons();
            jobs.SelectedIndexChanged += (s,e) => Buttons();
            FormClosing += (s,e) => {
                if (e.CloseReason != CloseReason.UserClosing) return;
                if (busy) {
                    e.Cancel = true;
                    status.Text = "Wait for the current request to finish before closing.";
                } else if (jobs.Items.Cast<ListViewItem>().Any(i => ((Job)i.Tag).status == "running")) {
                    e.Cancel = !Confirm("Jobs are running. Closing the local host may interrupt them. Close anyway?");
                }
            };
            FormClosed += (s,e) => { timer.Dispose(); if (host != null) host.Dispose(); };
            ResetView();
        }
        void ResetView() {
            phones.Items.Clear();
            jobs.Items.Clear();
            online = false;
            output.Clear();
            currentLog = null;
            status.Text = "Starting the local Android host...";
            Buttons();
        }
        T Selected<T>(ListView view) where T : class {
            return view.SelectedItems.Count == 1 ? view.SelectedItems[0].Tag as T : null;
        }
        Phone[] Targets() {
            if (all.Checked)
                return phones.Items.Cast<ListViewItem>().Select(i => (Phone)i.Tag).Where(p => p.Ready).ToArray();
            var phone = Selected<Phone>(phones);
            return phone != null && phone.Ready ? new[] { phone } : new Phone[0];
        }
        void Buttons() {
            var job = Selected<Job>(jobs);
            refresh.Enabled = setup.Enabled = !busy;
            plan.Enabled = run.Enabled = !busy && online && Targets().Length > 0;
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
                    ex.Message : "Local request failed. Check the installation and click Refresh.";
                if (action != (Func<Task>)Poll)
                    MessageBox.Show(this, status.Text + "\nCheck the job list before retrying.", "PoGO Fleet");
            }
            finally { busy = false; if (!IsDisposed) Buttons(); }
        }
        bool Confirm(string message) {
            return MessageBox.Show(this, message, Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }
        bool OfferDownload() {
            const string terms = "https://developer.android.com/studio/terms";
            using (var dialog = new Form { Text = "Set up Android USB", StartPosition = FormStartPosition.CenterParent,
                    AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, FormBorderStyle = FormBorderStyle.FixedDialog,
                    MaximizeBox = false, MinimizeBox = false, Font = Font, Padding = new Padding(14) }) {
                var body = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false };
                var license = new LinkLabel { AutoSize = true, Text = "Read the Android SDK License Agreement" };
                license.LinkClicked += (s,e) => {
                    try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(terms) { UseShellExecute = true }); }
                    catch { MessageBox.Show(dialog, "Open this address in a browser:\n" + terms); }
                };
                body.Controls.Add(Caption("PoGO Fleet needs ADB to find Android phones.\nDownload Google's Platform Tools for this Windows account?"));
                body.Controls.Add(license);
                body.Controls.Add(Caption("By choosing Accept and download, you agree to the Android SDK license.\nYou can install the tools manually or return to USB setup later."));
                var accept = ActionButton("Accept and download");
                var cancel = ActionButton("Not now");
                accept.DialogResult = DialogResult.OK;
                cancel.DialogResult = DialogResult.Cancel;
                dialog.CancelButton = cancel;
                dialog.AcceptButton = cancel;
                body.Controls.Add(Row(cancel, accept));
                dialog.Controls.Add(body);
                return dialog.ShowDialog(this) == DialogResult.OK;
            }
        }
        Task Connect() { return SetupUsb(false); }
        async Task SetupUsb(bool manual) {
            if (host == null || !host.Running || bridge == null) {
                timer.Stop();
                if (host != null) host.Dispose();
                ResetView();
                host = new LocalHost();
                try { await host.Connect(); }
                catch { host.Dispose(); host = null; throw; }
            }
            if (IsDisposed) return;
            timer.Start();
            var scan = await bridge.Rescan();
            var marker = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "PoGO Fleet", "usb-setup-shown");
            if (scan.adb_missing && (manual || !File.Exists(marker))) {
                bool consent = OfferDownload();
                File.WriteAllText(marker, "shown");
                if (consent) {
                    status.Text = "Downloading and verifying Android Platform Tools...";
                    await LocalHost.InstallTools();
                    await bridge.Rescan();
                }
            }
            await Poll();
            if (manual) MessageBox.Show(this,
                "Enable USB debugging in Developer options, connect a data cable and accept the prompt on the unlocked phone.\n\n" +
                "For manual setup, put platform-tools beside PoGOFleet.exe or add the folder containing adb.exe to PATH and restart the app.\n\n" +
                "Open the game on the map, select a phone and click Plan.",
                "USB setup");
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
        Task Poll() {
            if (host == null || !host.Running) {
                timer.Stop();
                throw new InvalidOperationException("The Android host stopped. Click Refresh to restart it.");
            }
            return RefreshHost(null);
        }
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
            status.Text = machine + "    /    " + data.devices.Count(p => p.Ready) + " available    /    " +
                data.jobs.Count(j => j.status == "running") + " running    /    " + DateTime.Now.ToLongTimeString() +
                (data.probe_errors != null && data.probe_errors.Length > 0 ? "    /    " + String.Join("  ", data.probe_errors) : "");
            if (data.devices.Length == 0 && (data.probe_errors == null || data.probe_errors.Length == 0))
                status.Text += "    /    No phones detected. See USB setup, then click Refresh.";
            status.ForeColor = data.devices.Length == 0 || (data.probe_errors != null && data.probe_errors.Length > 0)
                ? Color.DarkRed : Color.DarkSlateGray;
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
            var targets = Targets();
            string step = Bridge.Steps[workflow.SelectedIndex];
            string warning;
            switch (step) {
                case "starter":
                    warning = "Starter skips trades. It can discard items, claim rewards and transfer eligible Pokemon during battle storage cleanup.";
                    break;
                case "gbl":
                    warning = "This can transfer eligible Pokemon during storage cleanup before battles.";
                    break;
                case "bag":
                case "gifts":
                    warning = "This can permanently discard items to make space in the bag.";
                    break;
                case "research":
                    warning = "This claims available research rewards.";
                    break;
                default:
                    warning = "This acts in the game and may consume items.";
                    break;
            }
            if (!preview && !Confirm("Run " + workflow.Text + " on " + targets.Length + (targets.Length == 1 ? " phone?" : " phones?") + "\n\n" +
                String.Join(", ", targets.Select(p => p.name)) + "\n\n" + warning +
                " Check your plan and the phone screens before starting.")) return;
            var reply = await bridge.Start(targets, step, preview);
            if (!IsDisposed) await RefreshHost(reply.job.id);
        }
        async Task Stop() {
            var job = Selected<Job>(jobs);
            if (!Confirm("Force stop this entire job on " + machine + "? This immediately ends the worker and its child processes on all involved phones. Check each screen before restarting.\n\n" +
                job.title + " (" + job.id + ")")) return;
            await bridge.Stop(job.id);
            if (!IsDisposed) await Poll();
        }
        [STAThread] static int Main(string[] args) {
            if (args.Contains("--host-test")) {
                try {
                    using (var local = new LocalHost()) {
                        local.Connect().GetAwaiter().GetResult();
                        var data = local.Client.Status().GetAwaiter().GetResult();
                        if (data == null || data.jobs == null || data.devices == null) return 2;
                        return local.Shutdown() ? 0 : 3;
                    }
                } catch (Exception ex) {
                    Console.Error.WriteLine(ex.Message);
                    return 4;
                }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = new Fleet()) {
                if (args.Contains("--self-test")) {
                    window.CreateControl();
                    return window.run.Enabled || window.stop.Enabled || !window.refresh.Enabled ? 1 : 0;
                }
                Application.Run(window);
            }
            return 0;
        }
    }
}
