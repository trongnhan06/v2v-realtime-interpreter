using System.Net.Http;
using System.Text;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Options;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Options;
using V2VInterpreter.Web.Services;
using Xunit;

namespace V2VInterpreter.Tests;

/// <summary>
/// Live contract round-trip between the .NET 8 cockpit clients and the running Python AI
/// Engine Sidecar. Every test returns immediately when <c>V2V_LIVE_SIDECAR_URL</c> is unset,
/// so the normal offline <c>dotnet test</c> run stays deterministic; when the variable points
/// at a live Sidecar (<c>http://127.0.0.1:8001</c>) the real REST endpoints and the real
/// <c>/ws/events</c> stream are exercised end to end.
/// </summary>
public sealed class SidecarLiveRoundTripTests
{
    private static string? LiveBaseUrl => Environment.GetEnvironmentVariable("V2V_LIVE_SIDECAR_URL");

    [Fact]
    public async Task Live_GetHealth_Devices_Processes_And_SessionStatus()
    {
        if (LiveBaseUrl is not { } baseUrl)
        {
            return;
        }

        using HttpClient http = CreateHttpClient(baseUrl);
        SidecarApiClient api = new(http);

        HealthResponse health = await api.GetHealthAsync();
        AudioDevicesResponse devices = await api.GetAudioDevicesAsync();
        AudioProcessesResponse processes = await api.GetAudioProcessesAsync();
        SessionStatusResponse status = await api.GetSessionStatusAsync();

        Assert.Equal("ok", health.Status);
        Assert.True(health.LlamaServerReady);
        Assert.Equal(4800d, health.Telemetry.VramBudgetMb);
        Assert.False(string.IsNullOrWhiteSpace(health.LoadedModels.Asr));
        Assert.False(string.IsNullOrWhiteSpace(health.LoadedModels.Mt));
        Assert.True(devices.Outputs.Count > 0);
        Assert.NotNull(processes.Processes);
        Assert.NotEqual(LanguageCode.Auto, status.Config.TargetLang);
        Assert.NotEqual(0, status.StartedAt.Year);
    }

    [Fact]
    public async Task Live_Glossary_Put_And_Get_RoundTrip()
    {
        if (LiveBaseUrl is not { } baseUrl)
        {
            return;
        }

        using HttpClient http = CreateHttpClient(baseUrl);
        SidecarApiClient api = new(http);
        GlossaryDrawerController controller = new(api, NullLogger<GlossaryDrawerController>.Instance);

        await controller.InitializeAsync();
        IReadOnlyList<GlossaryEntryDto> original = [.. controller.Entries];

        try
        {
            await controller.AddEntryAsync(
                "Kubernetes",
                "Kubernetes",
                LanguageCode.En,
                LanguageCode.Vi,
                notes: null);

            GlossaryPayload fetched = await api.GetGlossaryAsync();

            Assert.Contains(
                fetched.Entries,
                entry => entry.SourceTerm == "Kubernetes"
                    && entry.TargetTerm == "Kubernetes"
                    && entry.SourceLang == LanguageCode.En
                    && entry.TargetLang == LanguageCode.Vi);
            Assert.Contains(controller.Entries, entry => entry.SourceTerm == "Kubernetes");
        }
        finally
        {
            await api.UpdateGlossaryAsync(new GlossaryPayload { Entries = original });
        }
    }

    [Fact]
    public async Task Live_TranscriptExport_AllThreeFormats()
    {
        if (LiveBaseUrl is not { } baseUrl)
        {
            return;
        }

        using HttpClient http = CreateHttpClient(baseUrl);
        SidecarApiClient api = new(http);
        (TranscriptExportFormat Format, string Extension)[] expectations =
        [
            (TranscriptExportFormat.Txt, ".txt"),
            (TranscriptExportFormat.Md, ".md"),
            (TranscriptExportFormat.Srt, ".srt"),
        ];

        foreach ((TranscriptExportFormat format, string extension) in expectations)
        {
            TranscriptExportFile file = await api.ExportTranscriptAsync(format);
            string text = Encoding.UTF8.GetString(file.Content);

            Assert.True(file.Content.Length > 0);
            Assert.EndsWith(extension, file.FileName, StringComparison.OrdinalIgnoreCase);
            Assert.False(string.IsNullOrWhiteSpace(text));

            if (format == TranscriptExportFormat.Srt)
            {
                Assert.Contains("-->", text, StringComparison.Ordinal);
            }
        }
    }

    [Fact]
    public async Task Live_EventStream_ReceivesRealTelemetryFrame()
    {
        if (LiveBaseUrl is not { } baseUrl)
        {
            return;
        }

        SidecarOptions options = new() { BaseUrl = baseUrl };
        await using SidecarEventStreamClient client = new(
            Options.Create(options),
            NullLogger<SidecarEventStreamClient>.Instance);
        TaskCompletionSource<SidecarEventDto> telemetry =
            new(TaskCreationOptions.RunContinuationsAsynchronously);

        client.EventReceived += sidecarEvent =>
        {
            if (sidecarEvent.EventType == SidecarEventType.Telemetry)
            {
                telemetry.TrySetResult(sidecarEvent);
            }
        };

        await client.StartAsync();
        SidecarEventDto received = await telemetry.Task.WaitAsync(TimeSpan.FromSeconds(5));

        LiveSubtitleFeedController feed = new(NullLogger<LiveSubtitleFeedController>.Instance);
        feed.ApplyEvent(received);

        Assert.NotNull(feed.LatestTelemetry);
        Assert.Contains("RTX 3050", feed.LatestTelemetry!.GpuName, StringComparison.Ordinal);
        Assert.Equal(SidecarEventType.Telemetry, client.LastEvent?.EventType);
    }

    [Fact]
    public async Task Live_RepeatedCircuitConnectAndDispose_ZeroLeaks()
    {
        if (LiveBaseUrl is not { } baseUrl)
        {
            return;
        }

        SidecarOptions options = new() { BaseUrl = baseUrl };

        for (int iteration = 0; iteration < 10; iteration++)
        {
            SidecarEventStreamClient client = new(
                Options.Create(options),
                NullLogger<SidecarEventStreamClient>.Instance);
            TaskCompletionSource<SidecarEventDto> telemetry =
                new(TaskCreationOptions.RunContinuationsAsynchronously);

            client.EventReceived += sidecarEvent =>
            {
                if (sidecarEvent.EventType == SidecarEventType.Telemetry)
                {
                    telemetry.TrySetResult(sidecarEvent);
                }
            };

            await client.StartAsync();
            SidecarEventDto received = await telemetry.Task.WaitAsync(TimeSpan.FromSeconds(5));
            Assert.Equal(SidecarEventType.Telemetry, received.EventType);

            await client.DisposeAsync();
            Assert.Equal(SidecarConnectionState.Disposed, client.State);
        }
    }

    private static HttpClient CreateHttpClient(string baseUrl)
        => new()
        {
            BaseAddress = new Uri(baseUrl.TrimEnd('/') + "/"),
            Timeout = TimeSpan.FromSeconds(60),
        };
}
