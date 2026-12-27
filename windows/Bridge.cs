using System;
using System.Net.Http;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace PoGoFleet {
    public sealed class Phone {
        public string name { get; set; }
        public string platform { get; set; }
        public string connection_state { get; set; }
        public bool connected { get; set; }
        public bool busy { get; set; }
        public bool enabled { get; set; }
        public bool mismatched { get; set; }
        public bool unregistered { get; set; }
        public string State {
            get {
                if (connection_state == "unauthorized") return "Allow USB debugging";
                if (!connected) return "Offline";
                if (unregistered) return "Unregistered";
                if (!enabled) return "Disabled";
                if (mismatched) return "Wrong host";
                if (busy) return "Busy";
                return "Available";
            }
        }
        public bool Ready {
            get { return State == "Available" && !String.IsNullOrWhiteSpace(name) && name != "all" && !name.StartsWith("-"); }
        }
    }
    public sealed class Job {
        public string id { get; set; }
        public string title { get; set; }
        public string status { get; set; }
        public long log_size { get; set; }
    }
    public sealed class Snapshot {
        public string machine { get; set; }
        public Phone[] devices { get; set; }
        public Job[] jobs { get; set; }
        public bool adb_missing { get; set; }
        public string[] probe_errors { get; set; }
    }
    public sealed class Reply {
        public string error { get; set; }
        public Job job { get; set; }
        public string text { get; set; }
        public long next_offset { get; set; }
    }
    internal sealed class Bridge : IDisposable {
        internal static readonly string[] Steps = {
            "starter", "goplus", "buddy", "battle", "mega", "gym", "bag", "research", "gifts", "gbl", "buddy-again"
        };
        private readonly HttpClient http;
        internal Bridge(int port, string token, HttpMessageHandler handler = null) {
            if (port < 1 || port > 65535 || !Regex.IsMatch(token ?? "", @"\A[!-~]{16,}\z"))
                throw new ArgumentException("The local host returned invalid startup information.");
            Uri endpoint = new Uri("http://127.0.0.1:" + port + "/");
            http = new HttpClient(handler ?? new HttpClientHandler {
                AllowAutoRedirect = false, UseCookies = false, UseProxy = false
            }) {
                BaseAddress = endpoint, Timeout = TimeSpan.FromSeconds(12),
                MaxResponseContentBufferSize = 16 * 1024 * 1024
            };
            http.DefaultRequestHeaders.Add("Authorization", "Bearer " + token);
        }
        internal static string JobPath(string id) {
            if (!Regex.IsMatch(id ?? "", @"\A[0-9a-f]{12}\z"))
                throw new ArgumentException("Invalid job ID.");
            return "v1/jobs/" + id;
        }
        async Task<T> Request<T>(string path, object payload = null) {
            var json = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024 };
            using (var request = new HttpRequestMessage(payload == null ? HttpMethod.Get : HttpMethod.Post, path)) {
                if (payload != null) request.Content = new StringContent(json.Serialize(payload), Encoding.UTF8, "application/json");
                using (var response = await http.SendAsync(request).ConfigureAwait(false)) {
                    string body = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
                    if (!response.IsSuccessStatusCode) {
                        var reply = json.Deserialize<Reply>(body);
                        throw new InvalidOperationException(reply.error ?? ("Local host returned HTTP " + (int)response.StatusCode));
                    }
                    return json.Deserialize<T>(body);
                }
            }
        }
        internal Task<Snapshot> Rescan() { return Request<Snapshot>("v1/refresh", new { sync = true }); }
        internal Task<Snapshot> Status() { return Request<Snapshot>("v1/status"); }
        internal Task<Reply> Log(string id, long offset) {
            return Request<Reply>(JobPath(id) + "/log?offset=" + offset);
        }
        internal Task<Reply> Stop(string id) {
            return Request<Reply>(JobPath(id) + "/stop", new { force = false });
        }
        internal Task<Reply> Start(Phone[] phones, string step, bool plan) {
            if (phones == null || phones.Length == 0 || phones.Any(p => p == null || !p.Ready) ||
                Array.IndexOf(Steps, step) < 0)
                throw new ArgumentException("Select available phones and a workflow.");
            string[] names = phones.Select(p => p.name).ToArray();
            if (names.Distinct().Count() != names.Length)
                throw new ArgumentException("Device names must be unique.");
            var args = new System.Collections.Generic.List<string> { "--no-late-join", "--devices" };
            args.AddRange(names);
            // Starter normally includes the paired special trade. The desktop host
            // can auto-register USB phones without configuring trading partners.
            if (step == "starter") args.AddRange(new [] { "--skip", "special" });
            else args.AddRange(new [] { "--only", step });
            args.Add("--no-sleep");
            if (plan) args.Add("--plan");
            return Request<Reply>("v1/jobs", new {
                script = "starter.py", args = args, scope = "local",
                target_devices = names, title = (plan ? "Plan " : "Run ") + step + " / " + String.Join(", ", names)
            });
        }
        public void Dispose() { http.Dispose(); }
    }

    public sealed class Startup {
        public int port { get; set; }
        public string token { get; set; }
    }

    // The host monitors stdin. Its lifetime belongs to this instance only.
    internal sealed class LocalHost : IDisposable {
        Process process;
        public Bridge Client { get; private set; }
        public bool Running { get { return process != null && !process.HasExited; } }
        internal static async Task InstallTools() {
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            var info = new ProcessStartInfo(Path.Combine(dir, "runtime", "python.exe"),
                "-B -c \"import host; host.configure(); from sources.platform_tools import ensure_adb; ensure_adb()\"") {
                WorkingDirectory = dir, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardError = true
            };
            using (var tool = Process.Start(info)) {
                var errors = tool.StandardError.ReadToEndAsync();
                if (!await Task.Run(() => tool.WaitForExit(120000))) {
                    tool.Kill();
                    throw new InvalidOperationException("Download timed out. Retry in USB setup.");
                }
                if (tool.ExitCode != 0) {
                    var lines = (await errors).Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                    throw new InvalidOperationException("Platform Tools setup failed. Retry in USB setup. " + lines.LastOrDefault());
                }
            }
        }
        public async Task Connect() {
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            string python = Path.Combine(dir, "runtime", "python.exe");
            if (!File.Exists(python) || !File.Exists(Path.Combine(dir, "host.py")))
                throw new InvalidOperationException("Extract the complete PoGO Fleet package before launching. runtime and host.py must be beside the app.");
            var info = new ProcessStartInfo(python, "-B host.py") {
                WorkingDirectory = dir, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
            };
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            process = Process.Start(info);
            string error = null;
            process.ErrorDataReceived += (s, e) => {
                if (!String.IsNullOrWhiteSpace(e.Data)) error = e.Data;
            };
            process.BeginErrorReadLine();
            var line = process.StandardOutput.ReadLineAsync();
            if (await Task.WhenAny(line, Task.Delay(30000)).ConfigureAwait(false) != line)
                throw new InvalidOperationException("Local host startup timed out. Check your installation and retry.");
            var json = await line.ConfigureAwait(false);
            if (String.IsNullOrWhiteSpace(json))
                throw new InvalidOperationException("Local host stopped during startup. " + (error ?? "Check the installation."));
            var ready = new JavaScriptSerializer().Deserialize<Startup>(json);
            Client = new Bridge(ready.port, ready.token);
        }
        public bool Shutdown() {
            if (Client != null) { Client.Dispose(); Client = null; }
            if (process == null) return true;
            using (var child = process) {
                process = null;
                try { child.StandardInput.Close(); } catch (IOException) { }
                if (!child.WaitForExit(12000)) return false;
                return child.ExitCode == 0;
            }
        }
        public void Dispose() { Shutdown(); }
    }
}
