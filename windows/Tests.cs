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
            Path = req.RequestUri.PathAndQuery;
            Body = req.Content == null ? "" : await req.Content.ReadAsStringAsync();
            string json = Path == "/v1/status"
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
            Reject(() => Bridge.Endpoint("file:///"));
            Reject(() => Bridge.Endpoint("http://user@example.org:8795/"));
            Reject(() => Bridge.Endpoint("https://host.invalid/v1/status"));
            Reject(() => Bridge.JobPath("../other"));
            var mock = new Fixture();
            using (var client = new Bridge("http://host.invalid:8795", "fixture-value-only", mock)) {
                var device = client.Status().Result.devices[0];
                Assert(device.Ready);
                Assert(!new Phone { name = "all", enabled = true, connected = true }.Ready);
                var job = client.Start(device, "buddy", true).Result.job;
                Assert(mock.Path == "/v1/jobs" && mock.Body.Contains("\"scope\":\"local\"") &&
                    mock.Body.Contains("\"--devices\",\"example\",\"--only\",\"buddy\",\"--no-sleep\",\"--plan\""));
                client.Start(device, "gifts", false).Wait();
                Assert(!mock.Body.Contains("--plan"));
                Reject(() => client.Start(device, "--other", true));
                device.busy = true;
                Reject(() => client.Start(device, "buddy", false));
                var part = client.Log(job.id, 8).Result;
                Assert(mock.Path == "/v1/jobs/abcdef123456/log?offset=8" && part.next_offset == 12);
                client.Stop(job.id).Wait();
                Assert(mock.Path == "/v1/jobs/abcdef123456/stop" && mock.Body.Contains("\"force\":false"));
            }
            Console.WriteLine("Offline bridge checks passed");
        }
    }
}
