using System;
using System.Net.Http;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace PoGoFleet {
    public sealed class Phone {
        public string name { get; set; }
        public string platform { get; set; }
        public bool connected { get; set; }
        public bool busy { get; set; }
        public bool enabled { get; set; }
        public bool mismatched { get; set; }
        public bool unregistered { get; set; }
        public string State {
            get {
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
        public string[] probe_errors { get; set; }
    }
    public sealed class Reply {
        public Job job { get; set; }
        public string text { get; set; }
        public long next_offset { get; set; }
    }
    internal sealed class Bridge : IDisposable {
        internal static readonly string[] Steps = { "buddy", "gifts", "goplus", "battle", "gym", "gbl" };
        private readonly HttpClient http;
        internal static Uri Endpoint(string address) {
            Uri uri;
            if (!Uri.TryCreate(address.Trim(), UriKind.Absolute, out uri) ||
                !(uri.Scheme == "https" || uri.Scheme == "http") || uri.AbsolutePath != "/" ||
                uri.Query != "" || uri.Fragment != "" || uri.UserInfo != "" || uri.Port < 1)
                throw new ArgumentException("Enter the bridge URL with scheme and port, without a path.");
            return uri;
        }
        internal Bridge(string address, string token, HttpMessageHandler handler = null) {
            Uri endpoint = Endpoint(address);
            if (!Regex.IsMatch(token, @"\A[!-~][ -~]{14,}[!-~]\z"))
                throw new ArgumentException("Paste the fleet token copied from the host.");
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
                    if (!response.IsSuccessStatusCode)
                        throw new InvalidOperationException("Host returned HTTP " + (int)response.StatusCode +
                            ". Check the address, token and host status.");
                    return json.Deserialize<T>(await response.Content.ReadAsStringAsync().ConfigureAwait(false));
                }
            }
        }
        internal Task<Snapshot> Status() { return Request<Snapshot>("v1/status"); }
        internal Task<Reply> Log(string id, long offset) {
            return Request<Reply>(JobPath(id) + "/log?offset=" + offset);
        }
        internal Task<Reply> Stop(string id) {
            return Request<Reply>(JobPath(id) + "/stop", new { force = false });
        }
        internal Task<Reply> Start(Phone phone, string step, bool plan) {
            if (phone == null || !phone.Ready || Array.IndexOf(Steps, step) < 0)
                throw new ArgumentException("Select an available registered phone and workflow.");
            var args = new System.Collections.Generic.List<string> { "--no-late-join", "--devices", phone.name, "--only", step, "--no-sleep" };
            if (plan) args.Add("--plan");
            return Request<Reply>("v1/jobs", new {
                script = "starter.py", args = args, scope = "local",
                target_devices = new[] { phone.name }, title = (plan ? "Plan " : "Run ") + step + " / " + phone.name
            });
        }
        public void Dispose() { http.Dispose(); }
    }
}
