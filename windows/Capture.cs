// Compiled only by capture.ps1. All names, jobs and example output are fictional.
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace PoGoFleet {
    sealed partial class Fleet {
        internal static Fleet Example() {
            var window = new Fleet();
            window.ShowInTaskbar = false;
            window.Show();
            window.online = true;
            window.status.Text = "Demo PC    /    3 available    /    0 running    /    8:15:00 AM";
            string[] devices = { "Pixel-9a-a1b2", "Galaxy-S24-c3d4", "OnePlus-12-e5f6" };
            for (int i = 0; i < devices.Length; i++) {
                var p = new Phone { name = devices[i], platform = "android", enabled = true, connected = true };
                UpdateRow(window.phones, i, p.name, p, p.name, p.platform, p.State);
            }
            string[] tasks = { "Plan starter", "Plan gifts", "Plan buddy" };
            for (int i = 0; i < tasks.Length; i++) {
                var j = new Job { title = tasks[i] + " / " + devices[i], id = "abc00000000" + i, status = "succeeded" };
                UpdateRow(window.jobs, i, j.id, j, j.title, j.status, j.id);
            }
            window.phones.Items[0].Selected = true;
            window.jobs.Items[0].Selected = true;
            window.phones.Focus();
            window.Buttons();
            window.output.Lines = new[] {
                "Starting the day on 1 phone(s): Pixel-9a-a1b2",
                "",
                "[Pixel-9a-a1b2] would run:",
                "  goplus -> buddy -> battle -> mega -> gym -> bag -> research -> gifts -> gbl -> buddy-again",
                "",
                "[Pixel-9a-a1b2]   then gift.py --local --all --gifts-only --devices Pixel-9a-a1b2",
                "[Pixel-9a-a1b2]   then gbl_day.py --local --devices Pixel-9a-a1b2"
            };
            window.PerformLayout();
            window.Refresh();
            Application.DoEvents();
            return window;
        }
    }

    static class Capture {
        [DllImport("user32.dll")]
        static extern bool PrintWindow(IntPtr handle, IntPtr hdc, uint flags);
        [STAThread] static void Main() {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = Fleet.Example())
            using (var image = new Bitmap(window.ClientSize.Width, window.ClientSize.Height, PixelFormat.Format24bppRgb)) {
                bool printed;
                using (var graphics = Graphics.FromImage(image)) {
                    var dc = graphics.GetHdc();
                    try { printed = PrintWindow(window.Handle, dc, 1); } // PW_CLIENTONLY
                    finally { graphics.ReleaseHdc(dc); }
                }
                if (!printed || image.GetPixel(60, image.Height - 75).B > 100) {
                    var grid = window.Controls[0];
                    grid.DrawToBitmap(image, grid.Bounds);
                }
                image.Save(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Windows.png"), ImageFormat.Png);
            }
        }
    }
}
