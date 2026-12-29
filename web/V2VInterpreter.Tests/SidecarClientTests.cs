using System.Collections.Concurrent;
using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Options;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Options;
using V2VInterpreter.Web.Services;
using Xunit;

namespace V2VInterpreter.Tests;

/// <summary>
/// Deterministic tests for the .NET 8 companion shell sidecar clients: option URI derivation,
/// the 11 frozen REST endpoints and the self-healing <c>/ws/events</c> stream. No real sidecar
/// process, socket or network call is involved.
/// </summary>
public sealed class SidecarClientTests
{
    // ------------------------------------------------------------------ options

    [Fact]
    public void GetBaseUri_NormalisesTrailingSlash()
    {
        Assert.Equal(
            "http://127.0.0.1:8001/",
            new SidecarOptions { BaseUrl = "http://127.0.0.1:8001" }.GetBaseUri().ToString());
        Assert.Equal(
            "https://sidecar.local/nested/",
            new SidecarOptions { BaseUrl = "https://sidecar.local/nested" }.GetBaseUri().ToString());
    }

    [Theory]
    [InlineData("")]
    [InlineData("127.0.0.1:8001")]
    [InlineData("ftp://127.0.0.1:8001")]
    public void GetBaseUri_RejectsInvalidConfiguration(string baseUrl)
    {
        SidecarOptions options = new() { BaseUrl = baseUrl };

        Assert.Throws<InvalidOperationException>(() => options.GetBaseUri());
    }

    [Fact]
    public void GetWebSocketUris_DeriveWsAndWssFromBaseUrl()
    {
        SidecarOptions insecure = new() { BaseUrl = "http://127.0.0.1:8001" };
        Assert.Equal(new Uri("ws://127.0.0.1:8001/ws/events"), insecure.GetEventsWebSocketUri());
        Assert.Equal(new Uri("ws://127.0.0.1:8001/ws/audio-in"), insecure.GetAudioInWebSocketUri());

        SidecarOptions secure = new() { BaseUrl = "https://sidecar.local:8443/base" };
        Uri secureEvents = secure.GetEventsWebSocketUri();
        Assert.Equal("wss", secureEvents.Scheme);
        Assert.Equal("/base/ws/events", secureEvents.AbsolutePath);
        Assert.Equal(8443, secureEvents.Port);
    }

    // ------------------------------------------------------------------ REST client

    [Fact]
    public async Task ApiClient_GetEndpoints_UseFrozenPathsAndReadCamelCase()
    {
        RecordingHandler handler = new(request =>
            request.RequestUri!.AbsolutePath.EndsWith("/health", StringComparison.Ordinal)
                ? JsonResponse(SampleHealth())
                : JsonResponse(SampleSessionStatus()));
        SidecarApiClient client = CreateApiClient(handler);

        HealthResponse health = await client.GetHealthAsync();
        SessionStatusResponse status = await client.GetSessionStatusAsync();

        Assert.Equal("http://127.0.0.1:8001/api/health", handler.Calls[0].Uri);
        Assert.Equal("http://127.0.0.1:8001/api/session/status", handler.Calls[1].Uri);
        Assert.All(handler.Calls, call => Assert.Equal(HttpMethod.Get, call.Method));
        Assert.Equal("ok", health.Status);
        Assert.True(health.LlamaServerReady);
        Assert.Equal(SessionState.Idle, health.SessionState);
        Assert.Equal(4800, health.Telemetry.VramBudgetMb);
        Assert.Equal("large-v3-turbo", health.LoadedModels.Asr);
        Assert.Equal(SessionState.Running, status.State);
        Assert.Equal("sess-2026", status.SessionId);
        Assert.Equal(LanguageCode.En, status.Config.SourceLang);
    }

    [Fact]
    public async Task ApiClient_AudioEndpoints_UseFrozenPaths()
    {
        RecordingHandler handler = new(request =>
            request.RequestUri!.AbsolutePath.EndsWith("/devices", StringComparison.Ordinal)
                ? JsonResponse(new AudioDevicesResponse
                {
                    Inputs =
                    [
                        new AudioDeviceDto
                        {
                            Id = 3,
                            Name = "Micro (Realtek)",
                            HostApi = "Windows WASAPI",
                            Channels = 2,
                            DefaultSampleRate = 48000,
                            IsDefault = true,
                        },
                    ],
                    Outputs = [],
                })
                : JsonResponse(new AudioProcessesResponse
                {
                    Processes =
                    [
                        new AudioProcessDto
                        {
                            Pid = 4242,
                            Name = "Zoom.exe",
                            DisplayName = "Zoom Meeting",
                            IsAudioActive = true,
                        },
                    ],
                }));
        SidecarApiClient client = CreateApiClient(handler);

        AudioDevicesResponse devices = await client.GetAudioDevicesAsync();
        AudioProcessesResponse processes = await client.GetAudioProcessesAsync();

        Assert.Equal("http://127.0.0.1:8001/api/audio/devices", handler.Calls[0].Uri);
        Assert.Equal("http://127.0.0.1:8001/api/audio/processes", handler.Calls[1].Uri);
        Assert.Equal("Micro (Realtek)", Assert.Single(devices.Inputs).Name);
        Assert.Equal(4242, Assert.Single(processes.Processes).Pid);
    }

    [Fact]
    public async Task ApiClient_SessionLifecycle_PostsInvariantCamelCaseJson()
    {
        RecordingHandler handler = new(_ => JsonResponse(SampleSessionStatus()));
        SidecarApiClient client = CreateApiClient(handler);

        await client.StartSessionAsync(SampleConfig());
        await client.UpdateSessionConfigAsync(SampleConfig());
        await client.StopSessionAsync();
        await client.CancelCurrentUtteranceAsync();

        Assert.Equal(4, handler.Calls.Count);
        Assert.Equal(HttpMethod.Post, handler.Calls[0].Method);
        Assert.Equal("http://127.0.0.1:8001/api/session/start", handler.Calls[0].Uri);
        Assert.Equal(HttpMethod.Patch, handler.Calls[1].Method);
        Assert.Equal("http://127.0.0.1:8001/api/session/config", handler.Calls[1].Uri);
        Assert.Equal("http://127.0.0.1:8001/api/session/stop", handler.Calls[2].Uri);
        Assert.Equal("http://127.0.0.1:8001/api/session/cancel", handler.Calls[3].Uri);
        Assert.Null(handler.Calls[2].Body);
        Assert.Null(handler.Calls[3].Body);

        Assert.Contains("\"sourceMode\":\"processLoopback\"", handler.Calls[0].Body, StringComparison.Ordinal);
        Assert.Contains("\"sourceLang\":\"en\"", handler.Calls[0].Body, StringComparison.Ordinal);
        Assert.Contains("\"duckingLevel\":0.3", handler.Calls[0].Body, StringComparison.Ordinal);
        Assert.DoesNotContain("0,3", handler.Calls[0].Body, StringComparison.Ordinal);
        Assert.Contains("\"adaptiveSpeedEnabled\":true", handler.Calls[1].Body, StringComparison.Ordinal);
        Assert.Contains("\"ttsVoiceId\":null", handler.Calls[1].Body, StringComparison.Ordinal);

        RecordingHandler voiceHandler = new(_ => JsonResponse(SampleSessionStatus()));
        SidecarApiClient voiceClient = CreateApiClient(voiceHandler);
        await voiceClient.UpdateSessionConfigAsync(SampleConfig() with { TtsVoiceId = "vi_vieneu_xuantien" });
        Assert.Contains("\"ttsVoiceId\":\"vi_vieneu_xuantien\"", voiceHandler.Calls[0].Body, StringComparison.Ordinal);
    }

    [Fact]
    public async Task ApiClient_StartSession_RejectsInvalidConfig_BeforeAnyHttpCall()
    {
        RecordingHandler handler = new(_ => JsonResponse(SampleSessionStatus()));
        SidecarApiClient client = CreateApiClient(handler);
        SessionConfigDto invalid = SampleConfig() with { TargetLang = LanguageCode.En };

        ArgumentException error = await Assert.ThrowsAsync<ArgumentException>(() => client.StartSessionAsync(invalid));

        Assert.Contains("targetLang", error.Message, StringComparison.Ordinal);
        Assert.Empty(handler.Calls);
    }

    [Fact]
    public async Task ApiClient_GetTtsVoices_UsesFrozenPathAndReadsCamelCase()
    {
        TtsVoicesResponse payload = new()
        {
            Voices =
            [
                new TtsVoiceDto
                {
                    Id = "vi_piper_fast",
                    Language = LanguageCode.Vi,
                    DisplayName = "Vais1000 · Nữ chuẩn (Siêu nhanh)",
                    Engine = "sherpa_piper",
                    Style = "fast",
                    IsDefault = true,
                    Available = true,
                },
                new TtsVoiceDto
                {
                    Id = "en_kokoro_heart",
                    Language = LanguageCode.En,
                    DisplayName = "Heart · Nữ Mỹ ấm áp (Studio)",
                    Engine = "sherpa_kokoro",
                    Style = "studio",
                    IsDefault = false,
                    Available = true,
                },
            ],
        };
        RecordingHandler handler = new(_ => JsonResponse(payload));
        SidecarApiClient client = CreateApiClient(handler);

        TtsVoicesResponse response = await client.GetTtsVoicesAsync();

        HttpCall call = Assert.Single(handler.Calls);
        Assert.Equal(HttpMethod.Get, call.Method);
        Assert.Equal("http://127.0.0.1:8001/api/tts/voices", call.Uri);
        Assert.Equal(2, response.Voices.Count);
        Assert.Equal("vi_piper_fast", response.Voices[0].Id);
        Assert.True(response.Voices[0].IsDefault);
        Assert.Equal("en_kokoro_heart", response.Voices[1].Id);
        Assert.Equal("studio", response.Voices[1].Style);
    }

    [Fact]
    public async Task ApiClient_Glossary_RoundTripsPayload()
    {
        GlossaryPayload payload = new()
        {
            Entries =
            [
                new GlossaryEntryDto
                {
                    SourceTerm = "latency",
                    TargetTerm = "độ trễ",
                    SourceLang = LanguageCode.En,
                    TargetLang = LanguageCode.Vi,
                },
            ],
        };
        RecordingHandler handler = new(_ => JsonResponse(payload));
        SidecarApiClient client = CreateApiClient(handler);

        await client.GetGlossaryAsync();
        GlossaryPayload updated = await client.UpdateGlossaryAsync(payload);

        Assert.Equal(HttpMethod.Get, handler.Calls[0].Method);
        Assert.Equal(HttpMethod.Put, handler.Calls[1].Method);
        Assert.Equal("http://127.0.0.1:8001/api/glossary", handler.Calls[1].Uri);
        Assert.Contains("\"sourceTerm\":\"latency\"", handler.Calls[1].Body, StringComparison.Ordinal);
        Assert.Equal("độ trễ", Assert.Single(updated.Entries).TargetTerm);
    }

    [Fact]
    public async Task ApiClient_GlossaryTopics_ListAndLoad_UseV13Paths()
    {
        GlossaryTopicDto topic = new()
        {
            Id = "cybersecurity",
            Name = "An ninh mạng (Cybersecurity)",
            Description = "Thuật ngữ an toàn thông tin.",
            TermCount = 12,
            Keywords = ["cybersecurity"],
        };
        GlossaryTopicsResponse topicsPayload = new() { Topics = [topic] };
        LoadGlossaryTopicResponse loadPayload = new()
        {
            Topic = topic,
            Entries =
            [
                new GlossaryEntryDto
                {
                    SourceTerm = "Zero Trust",
                    TargetTerm = "Kiến trúc Không tin cậy (Zero Trust)",
                    SourceLang = LanguageCode.En,
                    TargetLang = LanguageCode.Vi,
                    Notes = "Xác thực mọi truy cập.",
                },
            ],
            AddedCount = 1,
        };

        RecordingHandler handler = new(request =>
            request.RequestUri!.AbsolutePath.EndsWith("/topics/load", StringComparison.Ordinal)
                ? JsonResponse(loadPayload)
                : JsonResponse(topicsPayload));
        SidecarApiClient client = CreateApiClient(handler);

        GlossaryTopicsResponse topics = await client.GetGlossaryTopicsAsync();
        LoadGlossaryTopicResponse loaded = await client.LoadGlossaryTopicAsync(
            new LoadGlossaryTopicRequest { Topic = "cybersecurity", Merge = true });

        Assert.Equal(HttpMethod.Get, handler.Calls[0].Method);
        Assert.Equal("http://127.0.0.1:8001/api/glossary/topics", handler.Calls[0].Uri);
        Assert.Equal("cybersecurity", Assert.Single(topics.Topics).Id);

        Assert.Equal(HttpMethod.Post, handler.Calls[1].Method);
        Assert.Equal("http://127.0.0.1:8001/api/glossary/topics/load", handler.Calls[1].Uri);
        Assert.Contains("\"topic\":\"cybersecurity\"", handler.Calls[1].Body, StringComparison.Ordinal);
        Assert.Contains("\"merge\":true", handler.Calls[1].Body, StringComparison.Ordinal);
        Assert.Equal(1, loaded.AddedCount);
    }

    [Fact]
    public async Task ApiClient_ExportTranscript_MapsFormatQueryAndFileName()
    {
        RecordingHandler handler = new(request =>
        {
            if (request.RequestUri!.PathAndQuery.EndsWith("format=txt", StringComparison.Ordinal))
            {
                HttpResponseMessage text = new(HttpStatusCode.OK)
                {
                    Content = new ByteArrayContent(Encoding.UTF8.GetBytes("[00:00:01] Xin chào")),
                };
                text.Content.Headers.TryAddWithoutValidation("Content-Type", "text/plain; charset=utf-8");
                text.Content.Headers.TryAddWithoutValidation(
                    "Content-Disposition",
                    "attachment; filename=\"phien-dich-2026.txt\"");
                return text;
            }

            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new ByteArrayContent([1, 2, 3]),
            };
        });
        SidecarApiClient client = CreateApiClient(handler);

        TranscriptExportFile txt = await client.ExportTranscriptAsync(TranscriptExportFormat.Txt);
        TranscriptExportFile md = await client.ExportTranscriptAsync(TranscriptExportFormat.Md);
        TranscriptExportFile srt = await client.ExportTranscriptAsync(TranscriptExportFormat.Srt);

        Assert.EndsWith("api/transcript/export?format=txt", handler.Calls[0].Uri, StringComparison.Ordinal);
        Assert.EndsWith("api/transcript/export?format=md", handler.Calls[1].Uri, StringComparison.Ordinal);
        Assert.EndsWith("api/transcript/export?format=srt", handler.Calls[2].Uri, StringComparison.Ordinal);
        Assert.Equal("phien-dich-2026.txt", txt.FileName);
        Assert.StartsWith("text/plain", txt.ContentType, StringComparison.Ordinal);
        Assert.Contains("Xin chào", Encoding.UTF8.GetString(txt.Content), StringComparison.Ordinal);
        Assert.Equal("transcript.md", md.FileName);
        Assert.Equal("transcript.srt", srt.FileName);
        Assert.Equal("application/octet-stream", srt.ContentType);
        Assert.Equal(3, srt.Content.Length);
    }

    [Fact]
    public async Task ApiClient_Error_ExtractsDetailOrFallsBackToRawBody()
    {
        int responses = 0;
        RecordingHandler handler = new(_ => Interlocked.Increment(ref responses) == 1
            ? new HttpResponseMessage(HttpStatusCode.Conflict)
            {
                Content = new StringContent(
                    JsonSerializer.Serialize(new { detail = "another session is running" }),
                    Encoding.UTF8,
                    "application/json"),
            }
            : new HttpResponseMessage(HttpStatusCode.InternalServerError)
            {
                Content = new StringContent("  sidecar crashed  ", Encoding.UTF8, "text/plain"),
            });
        SidecarApiClient client = CreateApiClient(handler);

        SidecarApiException conflict = await Assert.ThrowsAsync<SidecarApiException>(
            () => client.StartSessionAsync(SampleConfig()));
        Assert.Equal(HttpStatusCode.Conflict, conflict.StatusCode);
        Assert.Equal("api/session/start", conflict.Endpoint);
        Assert.Equal("another session is running", conflict.Detail);
        Assert.Contains("another session is running", conflict.RawBody, StringComparison.Ordinal);

        SidecarApiException crash = await Assert.ThrowsAsync<SidecarApiException>(
            () => client.GetSessionStatusAsync());
        Assert.Equal(HttpStatusCode.InternalServerError, crash.StatusCode);
        Assert.Equal("sidecar crashed", crash.Detail);
        Assert.Equal("  sidecar crashed  ", crash.RawBody);
    }

    // ------------------------------------------------------------------ event stream

    [Fact]
    public async Task EventStream_ConnectsToEventsUri_AndPublishesTelemetry()
    {
        FakeWebSocket socket = new();
        socket.EnqueueText(Serialize(new SidecarEventDto
        {
            EventType = SidecarEventType.Telemetry,
            Timestamp = FixedTimestamp,
            Sequence = 1,
            Telemetry = SampleTelemetry(),
        }));

        Uri? connectedUri = null;
        SidecarEventStreamClient client = CreateStreamClient(
            () => socket,
            (_, uri, _) =>
            {
                connectedUri = uri;
                return Task.CompletedTask;
            });

        await using (client)
        {
            await client.StartAsync();
            await WaitUntilAsync(() => client.LatestTelemetry is not null);

            Assert.Equal(new Uri("ws://127.0.0.1:8001/ws/events"), connectedUri);
            Assert.Equal(SidecarConnectionState.Connected, client.State);
            Assert.Equal(SidecarEventType.Telemetry, client.LastEvent!.EventType);
            Assert.Equal(1, client.LastEvent.Sequence);
            Assert.Equal(2738.05, client.LatestTelemetry!.VramUsedMb);
            Assert.Equal(6144, client.LatestTelemetry.VramTotalMb);
        }
    }

    [Fact]
    public async Task EventStream_ReassemblesMultiFramePayload()
    {
        FakeWebSocket socket = new();
        string payload = Serialize(new SidecarEventDto
        {
            EventType = SidecarEventType.FinalMt,
            Timestamp = FixedTimestamp,
            Sequence = 9,
            SourceLang = LanguageCode.Vi,
            TargetLang = LanguageCode.En,
            SourceText = "Chúng ta bắt đầu cuộc họp.",
            TranslatedText = "Let us start the meeting.",
            IsFinal = true,
        });
        int firstCut = payload.Length / 3;
        socket.EnqueueFragments(
            payload[..firstCut],
            payload[firstCut..(firstCut * 2)],
            payload[(firstCut * 2)..]);

        SidecarEventStreamClient client = CreateStreamClient(() => socket);
        await using (client)
        {
            TaskCompletionSource<SidecarEventDto> received = new(TaskCreationOptions.RunContinuationsAsynchronously);
            client.EventReceived += sidecarEvent => received.TrySetResult(sidecarEvent);

            await client.StartAsync();

            SidecarEventDto finalEvent = await received.Task.WaitAsync(TimeSpan.FromSeconds(5));
            Assert.Equal(SidecarEventType.FinalMt, finalEvent.EventType);
            Assert.Equal("Let us start the meeting.", finalEvent.TranslatedText);
            Assert.Equal(9, finalEvent.Sequence);
        }
    }

    [Fact]
    public async Task EventStream_SurvivesMalformedJson_AndKeepsReading()
    {
        FakeWebSocket socket = new();
        socket.EnqueueText("{ this is not valid json");
        socket.EnqueueText(Serialize(new SidecarEventDto
        {
            EventType = SidecarEventType.PartialAsr,
            Timestamp = FixedTimestamp,
            Sequence = 11,
            SourceText = "hello",
        }));

        SidecarEventStreamClient client = CreateStreamClient(() => socket);
        await using (client)
        {
            await client.StartAsync();
            await WaitUntilAsync(() => client.LastEvent?.Sequence == 11);

            Assert.Equal(SidecarConnectionState.Connected, client.State);
            Assert.Equal("hello", client.LastEvent!.SourceText);
        }
    }

    [Fact]
    public async Task EventStream_ListenerFailure_DoesNotStopTheStream()
    {
        FakeWebSocket socket = new();
        socket.EnqueueText(Serialize(new SidecarEventDto
        {
            EventType = SidecarEventType.DuckingState,
            Timestamp = FixedTimestamp,
            Sequence = 12,
            DuckingActive = true,
        }));

        SidecarEventStreamClient client = CreateStreamClient(() => socket);
        await using (client)
        {
            client.EventReceived += _ => throw new InvalidOperationException("listener bug");
            await client.StartAsync();
            await WaitUntilAsync(() => client.LastEvent?.Sequence == 12);

            Assert.Equal(SidecarConnectionState.Connected, client.State);
            Assert.True(client.LastEvent!.DuckingActive);
        }
    }

    [Fact]
    public async Task EventStream_ReconnectsWithCappedExponentialBackoff()
    {
        FakeWebSocket socket = new();
        ConcurrentQueue<double> delays = new();
        int attempts = 0;

        SidecarEventStreamClient client = new(
            Options.Create(new SidecarOptions { ReconnectInitialDelayMs = 100, ReconnectMaxDelayMs = 250 }),
            NullLogger<SidecarEventStreamClient>.Instance,
            () => socket,
            (_, _, _) =>
            {
                Interlocked.Increment(ref attempts);
                throw new InvalidOperationException("sidecar is offline");
            },
            (delay, cancellationToken) =>
            {
                delays.Enqueue(delay.TotalMilliseconds);
                return delays.Count >= 4
                    ? Task.Delay(Timeout.InfiniteTimeSpan, cancellationToken)
                    : Task.CompletedTask;
            });

        await using (client)
        {
            await client.StartAsync();
            await WaitUntilAsync(() => delays.Count >= 4);
            await client.StopAsync();

            Assert.Equal([100d, 200d, 250d, 250d], delays.ToArray());
            Assert.True(attempts >= 4);
            Assert.Equal(SidecarConnectionState.Disconnected, client.State);
        }
    }

    [Fact]
    public async Task EventStream_ResetsBackoff_AfterSuccessfulReconnect()
    {
        FakeWebSocket firstSocket = new();
        FakeWebSocket secondSocket = new();
        Queue<FakeWebSocket> sockets = new([firstSocket, secondSocket]);
        ConcurrentQueue<double> delays = new();
        int attempts = 0;

        SidecarEventStreamClient client = new(
            Options.Create(new SidecarOptions { ReconnectInitialDelayMs = 100, ReconnectMaxDelayMs = 800 }),
            NullLogger<SidecarEventStreamClient>.Instance,
            () => sockets.Count > 0 ? sockets.Dequeue() : new FakeWebSocket(),
            (_, _, _) =>
            {
                int attempt = Interlocked.Increment(ref attempts);
                return attempt == 1 || attempt >= 3
                    ? throw new InvalidOperationException("sidecar is offline")
                    : Task.CompletedTask;
            },
            (delay, cancellationToken) =>
            {
                delays.Enqueue(delay.TotalMilliseconds);
                return delays.Count >= 3
                    ? Task.Delay(Timeout.InfiniteTimeSpan, cancellationToken)
                    : Task.CompletedTask;
            });

        await using (client)
        {
            await client.StartAsync();
            await WaitUntilAsync(() => client.State == SidecarConnectionState.Connected);

            // The sidecar drops the live socket: reconnect must restart the backoff at the initial delay.
            secondSocket.EnqueueClose();
            await WaitUntilAsync(() => delays.Count >= 3);
            await client.StopAsync();

            Assert.Equal([100d, 100d, 200d], delays.ToArray());
            Assert.True(attempts >= 3);
        }
    }

    [Fact]
    public async Task EventStream_StartAsync_IsIdempotent()
    {
        FakeWebSocket socket = new();
        int created = 0;

        SidecarEventStreamClient client = CreateStreamClient(() =>
        {
            Interlocked.Increment(ref created);
            return socket;
        });

        await using (client)
        {
            await client.StartAsync();
            await client.StartAsync();
            await client.StartAsync();

            Assert.Equal(1, created);
            Assert.Equal(SidecarConnectionState.Connected, client.State);
        }
    }

    [Fact]
    public async Task EventStream_DisposeAsync_ClosesSocketAndIsRepeatable()
    {
        FakeWebSocket socket = new();
        SidecarEventStreamClient client = CreateStreamClient(() => socket);

        await client.StartAsync();
        await WaitUntilAsync(() => client.State == SidecarConnectionState.Connected);

        await client.DisposeAsync().AsTask().WaitAsync(TimeSpan.FromSeconds(5));

        Assert.Equal(SidecarConnectionState.Disposed, client.State);
        Assert.True(socket.CloseOutputCount >= 1);
        Assert.True(socket.Disposed);

        await client.DisposeAsync().AsTask().WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(SidecarConnectionState.Disposed, client.State);
        await Assert.ThrowsAsync<ObjectDisposedException>(() => client.StartAsync());
    }

    // ------------------------------------------------------------------ fixtures

    private static readonly DateTimeOffset FixedTimestamp =
        DateTimeOffset.Parse("2026-12-13T15:00:00+07:00", CultureInfo.InvariantCulture);

    private static string Serialize(SidecarEventDto sidecarEvent)
        => JsonSerializer.Serialize(sidecarEvent, SidecarJson.Options);

    private static SidecarApiClient CreateApiClient(RecordingHandler handler)
        => new(new HttpClient(handler, disposeHandler: false)
        {
            BaseAddress = new Uri("http://127.0.0.1:8001/"),
        });

    private static SidecarEventStreamClient CreateStreamClient(
        Func<WebSocket> socketFactory,
        Func<WebSocket, Uri, CancellationToken, Task>? connect = null)
        => new(
            Options.Create(new SidecarOptions { ReconnectInitialDelayMs = 50, ReconnectMaxDelayMs = 200 }),
            NullLogger<SidecarEventStreamClient>.Instance,
            socketFactory,
            connect ?? ((_, _, _) => Task.CompletedTask),
            (_, _) => Task.CompletedTask);

    private static HttpResponseMessage JsonResponse<T>(T value, HttpStatusCode statusCode = HttpStatusCode.OK)
        => new(statusCode)
        {
            Content = new StringContent(
                JsonSerializer.Serialize(value, SidecarJson.Options),
                Encoding.UTF8,
                "application/json"),
        };

    private static TelemetrySnapshotDto SampleTelemetry() => new()
    {
        Timestamp = FixedTimestamp,
        GpuName = "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
        VramUsedMb = 2738.05,
        VramTotalMb = 6144,
        VramBudgetMb = 4800,
        CpuPercent = 34.5,
        RamUsedGb = 7.4,
        RamTotalGb = 15.71,
    };

    private static HealthResponse SampleHealth() => new()
    {
        Status = "ok",
        SidecarVersion = "0.1.0",
        SessionState = SessionState.Idle,
        LlamaServerReady = true,
        LoadedModels = new LoadedModelsDto
        {
            Asr = "large-v3-turbo",
            Mt = "HY-MT1.5-1.8B-Q4_K_M.gguf",
            TtsVi = "vits-piper-vi_VN-vais1000-medium",
            TtsEnZh = "vits-piper-en_US-lessac-medium",
        },
        Telemetry = SampleTelemetry(),
    };

    private static SessionConfigDto SampleConfig() => new()
    {
        SourceMode = AudioSourceMode.ProcessLoopback,
        TargetProcessPid = 4242,
        SourceLang = LanguageCode.En,
        TargetLang = LanguageCode.Vi,
        SpeedMode = SpeedMode.UltraFast,
        AutoDuckingEnabled = true,
        DuckingLevel = 0.3,
        AdaptiveSpeedEnabled = true,
    };

    private static SessionStatusResponse SampleSessionStatus() => new()
    {
        State = SessionState.Running,
        SessionId = "sess-2026",
        Config = SampleConfig(),
        StartedAt = FixedTimestamp,
    };

    private static async Task WaitUntilAsync(Func<bool> condition, int timeoutMs = 5000)
    {
        Stopwatch stopwatch = Stopwatch.StartNew();
        while (!condition())
        {
            if (stopwatch.ElapsedMilliseconds > timeoutMs)
            {
                throw new TimeoutException("The expected sidecar client state was not reached in time.");
            }

            await Task.Delay(10);
        }
    }

    private sealed record HttpCall(HttpMethod Method, string? Uri, string? Body);

    private sealed class RecordingHandler(Func<HttpRequestMessage, HttpResponseMessage> responder) : HttpMessageHandler
    {
        public List<HttpCall> Calls { get; } = [];

        protected override async Task<HttpResponseMessage> SendAsync(
            HttpRequestMessage request,
            CancellationToken cancellationToken)
        {
            string? body = request.Content is null
                ? null
                : await request.Content.ReadAsStringAsync(cancellationToken);
            Calls.Add(new HttpCall(request.Method, request.RequestUri?.ToString(), body));
            return responder(request);
        }
    }

    /// <summary>Scripted in-memory <see cref="WebSocket"/>; frames are dequeued on demand.</summary>
    private sealed class FakeWebSocket : WebSocket
    {
        private readonly Queue<Frame> _frames = new();
        private readonly SemaphoreSlim _available = new(0);
        private Frame? _current;
        private WebSocketState _state = WebSocketState.Open;
        private WebSocketCloseStatus? _closeStatus;

        public int CloseOutputCount { get; private set; }

        public bool Disposed { get; private set; }

        public override WebSocketState State => _state;

        public override WebSocketCloseStatus? CloseStatus => _closeStatus;

        public override string? CloseStatusDescription => null;

        public override string? SubProtocol => null;

        public void EnqueueText(string payload, bool endOfMessage = true)
            => Enqueue(WebSocketMessageType.Text, payload, endOfMessage);

        public void EnqueueFragments(params string[] parts)
        {
            for (int index = 0; index < parts.Length; index++)
            {
                EnqueueText(parts[index], endOfMessage: index == parts.Length - 1);
            }
        }

        public void EnqueueClose()
            => Enqueue(WebSocketMessageType.Close, string.Empty, endOfMessage: true);

        public override Task<WebSocketReceiveResult> ReceiveAsync(
            ArraySegment<byte> buffer,
            CancellationToken cancellationToken)
            => ReceiveCoreAsync(buffer, cancellationToken);

        public override Task SendAsync(
            ArraySegment<byte> buffer,
            WebSocketMessageType messageType,
            bool endOfMessage,
            CancellationToken cancellationToken)
            => throw new NotSupportedException("The companion shell never sends on /ws/events.");

        public override Task CloseOutputAsync(
            WebSocketCloseStatus closeStatus,
            string? statusDescription,
            CancellationToken cancellationToken)
        {
            CloseOutputCount++;
            _closeStatus = closeStatus;
            if (_state == WebSocketState.Open)
            {
                _state = WebSocketState.CloseSent;
            }

            return Task.CompletedTask;
        }

        public override Task CloseAsync(
            WebSocketCloseStatus closeStatus,
            string? statusDescription,
            CancellationToken cancellationToken)
        {
            _closeStatus = closeStatus;
            _state = WebSocketState.Closed;
            return Task.CompletedTask;
        }

        public override void Abort() => _state = WebSocketState.Aborted;

        public override void Dispose()
        {
            Disposed = true;
            _state = WebSocketState.Closed;
            _available.Dispose();
        }

        private void Enqueue(WebSocketMessageType messageType, string payload, bool endOfMessage)
        {
            lock (_frames)
            {
                _frames.Enqueue(new Frame(messageType, Encoding.UTF8.GetBytes(payload), endOfMessage));
            }

            _available.Release();
        }

        private async Task<WebSocketReceiveResult> ReceiveCoreAsync(
            ArraySegment<byte> buffer,
            CancellationToken cancellationToken)
        {
            while (true)
            {
                Frame? frame = TakeFrame();
                if (frame is null)
                {
                    await _available.WaitAsync(cancellationToken);
                    continue;
                }

                if (frame.MessageType == WebSocketMessageType.Close)
                {
                    _current = null;
                    _state = WebSocketState.CloseReceived;
                    return new WebSocketReceiveResult(0, WebSocketMessageType.Close, true, _closeStatus, null);
                }

                int remaining = frame.Payload.Length - frame.Offset;
                int count = Math.Min(remaining, buffer.Count);
                if (count > 0)
                {
                    Buffer.BlockCopy(frame.Payload, frame.Offset, buffer.Array!, buffer.Offset, count);
                }

                frame.Offset += count;
                if (frame.Offset >= frame.Payload.Length)
                {
                    _current = null;
                }

                bool endOfMessage = _current is null && frame.EndOfMessage;
                return new WebSocketReceiveResult(count, frame.MessageType, endOfMessage);
            }
        }

        private Frame? TakeFrame()
        {
            if (_current is not null)
            {
                return _current;
            }

            lock (_frames)
            {
                if (_frames.Count > 0)
                {
                    _current = _frames.Dequeue();
                }
            }

            return _current;
        }

        private sealed class Frame(WebSocketMessageType messageType, byte[] payload, bool endOfMessage)
        {
            public WebSocketMessageType MessageType { get; } = messageType;

            public byte[] Payload { get; } = payload;

            public bool EndOfMessage { get; } = endOfMessage;

            public int Offset { get; set; }
        }
    }
}
