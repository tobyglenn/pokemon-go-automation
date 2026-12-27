using System;
using System.Net;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;

namespace PoGoFleet {
    sealed class Fixture : HttpMessageHandler {
        internal string Body, Path;
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage req, CancellationToken ct) {
            if (req.Headers.Authorization.ToString() != "Bearer fixture-value-only") throw new Exception("Auth header");
            if (req.RequestUri.Host != "127.0.0.1") throw new Exception("Only local access allowed");
            Path = req.RequestUri.PathAndQuery;
            Body = req.Content == null ? "" : await req.Content.ReadAsStringAsync();
            string json = Path == "/v1/refresh" ? "{\"adb_missing\":true}" : Path == "/v1/status"
                ? "{\"machine\":\"host\",\"devices\":[{\"name\":\"example\",\"enabled\":true,\"connected\":true}],\"jobs\":[]}"
                : "{\"job\":{\"id\":\"abcdef123456\"},\"text\":\"done\",\"next_offset\":12}";
            return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent(json) };
        }
    }
    static class Tests {
        static void Assert(bool value) { if (!value) throw new Exception("Bridge contract failed"); }
        static void Reject(Action action) {
            try { action(); }
            catch (ArgumentException) { return; }
            throw new Exception("Unsafe request accepted");
        }
        static void Main() {
            Reject(() => new Bridge(0, "fixture-value-only"));
            Reject(() => new Bridge(8795, "short"));
            Reject(() => Bridge.JobPath("../other"));
            var mock = new Fixture();
            using (var client = new Bridge(8795, "fixture-value-only", mock)) {
                Assert(client.Rescan().Result.adb_missing && mock.Path == "/v1/refresh");
                var device = client.Status().Result.devices[0];
                Assert(device.Ready);
                Assert(!new Phone { name = "all", enabled = true, connected = true }.Ready);
                var job = client.Start(new[] { device }, "buddy", true).Result.job;
                Assert(mock.Path == "/v1/jobs" && mock.Body.Contains("\"scope\":\"local\"") &&
                    mock.Body.Contains("\"--devices\",\"example\",\"--only\",\"buddy\",\"--no-sleep\",\"--plan\""));
                client.Start(new[] { device }, "gifts", false).Wait();
                Assert(!mock.Body.Contains("--plan"));
                Reject(() => client.Start(new[] { device }, "--other", true));
                var second = new Phone { name = "second", enabled = true, connected = true };
                client.Start(new[] { device, second }, "starter", true).Wait();
                Assert(mock.Body.Contains("\"--devices\",\"example\",\"second\"") && !mock.Body.Contains("--only") &&
                    mock.Body.Contains("--plan") && mock.Body.Contains("--no-late-join"));
                Assert(mock.Body.Contains("\"--skip\",\"special\"") && !mock.Body.Contains("\"--trade\""));
                foreach (string step in Bridge.Steps) {
                    if (step == "starter") continue;
                    client.Start(new[] { device }, step, true).Wait();
                    Assert(mock.Body.Contains("\"--only\",\"" + step + "\"") && mock.Body.Contains("\"--plan\""));
                }
                Reject(() => client.Start(new[] { device, second }, "trade", false));
                Reject(() => client.Start(new[] { device, second }, "special", false));
                Reject(() => client.Start(new Phone[0], "starter", false));
                Reject(() => client.Start(new[] { device, device }, "starter", false));
                device.busy = true;
                Reject(() => client.Start(new[] { device }, "buddy", false));
                var part = client.Log(job.id, 8).Result;
                Assert(mock.Path == "/v1/jobs/abcdef123456/log?offset=8" && part.next_offset == 12);
                client.Stop(job.id).Wait();
                Assert(mock.Path == "/v1/jobs/abcdef123456/stop" && mock.Body.Contains("\"force\":false"));
            }
            Console.WriteLine("Offline bridge checks passed");
        }
    }
}
