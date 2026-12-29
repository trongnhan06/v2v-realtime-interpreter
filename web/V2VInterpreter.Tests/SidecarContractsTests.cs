using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;
using V2VInterpreter.Contracts;
using Xunit;

namespace V2VInterpreter.Tests;

/// <summary>
/// Cross-language parity tests for the frozen Sidecar contract. The three canonical
/// fixtures below are byte-identical to tests/test_core_contracts.py (a Python test
/// enforces that), so both suites prove they read and write the very same JSON.
/// </summary>
public sealed class SidecarContractsTests
{
    // --- canonical contract fixtures: byte-identical to the Python suite in tests/test_core_contracts.py ---
    private const string CanonicalHealthResponseJson = """
{
  "status": "ok",
  "sidecarVersion": "0.1.0",
  "sessionState": "idle",
  "llamaServerReady": false,
  "loadedModels": {
    "asr": null,
    "mt": null,
    "ttsVi": null,
    "ttsEnZh": null
  },
  "telemetry": {
    "timestamp": "2026-12-12T12:30:00+07:00",
    "gpuName": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
    "vramUsedMb": 143.0,
    "vramTotalMb": 6144.0,
    "vramBudgetMb": 4800.0,
    "cpuPercent": 12.5,
    "ramUsedGb": 7.4,
    "ramTotalGb": 15.71
  }
}
""";

    private const string CanonicalSessionConfigJson = """
{
  "sourceMode": "processLoopback",
  "targetProcessPid": 12345,
  "inputDeviceId": null,
  "outputDeviceId": 4,
  "sourceLang": "en",
  "targetLang": "vi",
  "speedMode": "ultraFast",
  "autoDuckingEnabled": true,
  "duckingLevel": 0.30,
  "adaptiveSpeedEnabled": true
}
""";

    private const string CanonicalSidecarEventJson = """
{
  "eventType": "finalMt",
  "timestamp": "2026-12-12T12:30:01+07:00",
  "utteranceId": "utt-0001",
  "sequence": 42,
  "sourceLang": "en",
  "targetLang": "vi",
  "sourceText": "Let's review the deployment timeline.",
  "translatedText": "Hãy cùng xem lại lịch trình triển khai.",
  "isFinal": true,
  "latency": {
    "captureMs": 45.0,
    "asrMs": 220.0,
    "mtTtftMs": 195.0,
    "ttsTtfaMs": 170.0,
    "totalTtfaMs": 630.0
  },
  "ttsSpeedMultiplier": 1.0,
  "ttsQueueSeconds": 0.4,
  "duckingActive": true,
  "telemetry": null,
  "errorMessage": null
}
""";
    // --- end of canonical contract fixtures ---

    private static readonly TimeSpan IndochinaOffset = TimeSpan.FromHours(7);

    private static readonly string[] LoadedModelsKeys = ["asr", "mt", "ttsVi", "ttsEnZh"];

    private static readonly string[] TelemetryKeys =
    [
        "timestamp", "gpuName", "vramUsedMb", "vramTotalMb", "vramBudgetMb", "cpuPercent", "ramUsedGb", "ramTotalGb",
    ];

    private static readonly string[] HealthResponseKeys =
    [
        "status", "sidecarVersion", "sessionState", "llamaServerReady", "loadedModels", "telemetry",
    ];

    private static readonly string[] AudioDevicesKeys = ["inputs", "outputs"];

    private static readonly string[] AudioDeviceKeys =
    [
        "id", "name", "hostApi", "channels", "defaultSampleRate", "isDefault",
    ];

    private static readonly string[] AudioProcessesKeys = ["processes"];

    private static readonly string[] AudioProcessKeys = ["pid", "name", "displayName", "isAudioActive"];

    private static readonly string[] SessionConfigKeys =
    [
        "sourceMode", "targetProcessPid", "inputDeviceId", "outputDeviceId", "sourceLang", "targetLang",
        "speedMode", "autoDuckingEnabled", "duckingLevel", "adaptiveSpeedEnabled", "ttsVoiceId", "ttsSpeed",
        "noiseSuppressionEnabled", "speakerSeparationMode", "focusedSpeakerId",
    ];

    private static readonly string[] TtsVoicesKeys = ["voices"];

    private static readonly string[] TtsVoiceKeys =
    [
        "id", "language", "displayName", "engine", "style", "isDefault", "available",
    ];

    private static readonly string[] SessionStatusKeys =
    [
        "state", "sessionId", "config", "startedAt", "errorMessage",
    ];

    private static readonly string[] GlossaryKeys = ["entries"];

    private static readonly string[] GlossaryEntryKeys =
    [
        "sourceTerm", "targetTerm", "sourceLang", "targetLang", "notes",
    ];

    private static readonly string[] LatencyKeys =
    [
        "captureMs", "asrMs", "mtTtftMs", "ttsTtfaMs", "totalTtfaMs",
    ];

    private static readonly string[] SidecarEventKeys =
    [
        "eventType", "timestamp", "utteranceId", "sequence", "sourceLang", "targetLang", "sourceText",
        "translatedText", "isFinal", "latency", "ttsSpeedMultiplier", "ttsQueueSeconds", "duckingActive",
        "telemetry", "errorMessage", "speakerId", "speakerLabel", "isOverlappingSpeech",
    ];

    private const string TargetLangAutoViolation = "targetLang must not be \"auto\": the target language has to be explicit.";

    private const string SameLanguageViolation = "sourceLang must differ from targetLang when sourceLang is not \"auto\".";

    private const string DuckingLevelViolation = "duckingLevel must be within [0.05, 1.0].";

    private const string TtsSpeedViolation = "ttsSpeed must be within [0.8, 1.55].";

    [Theory]
    [InlineData(LanguageCode.Vi, "vi")]
    [InlineData(LanguageCode.En, "en")]
    [InlineData(LanguageCode.Zh, "zh")]
    [InlineData(LanguageCode.Ja, "ja")]
    [InlineData(LanguageCode.Ko, "ko")]
    [InlineData(LanguageCode.Fr, "fr")]
    [InlineData(LanguageCode.De, "de")]
    [InlineData(LanguageCode.Es, "es")]
    [InlineData(LanguageCode.It, "it")]
    [InlineData(LanguageCode.Ru, "ru")]
    [InlineData(LanguageCode.Auto, "auto")]
    [InlineData(SpeakerSeparationMode.Off, "off")]
    [InlineData(SpeakerSeparationMode.Diarize, "diarize")]
    [InlineData(SpeakerSeparationMode.FocusDominant, "focusDominant")]
    [InlineData(AudioSourceMode.ProcessLoopback, "processLoopback")]
    [InlineData(AudioSourceMode.BrowserTab, "browserTab")]
    [InlineData(AudioSourceMode.Microphone, "microphone")]
    [InlineData(SpeedMode.UltraFast, "ultraFast")]
    [InlineData(SpeedMode.Balanced, "balanced")]
    [InlineData(SpeedMode.Stable2_3s, "stable2_3s")]
    [InlineData(SessionState.Idle, "idle")]
    [InlineData(SessionState.Starting, "starting")]
    [InlineData(SessionState.Running, "running")]
    [InlineData(SessionState.Stopping, "stopping")]
    [InlineData(SessionState.Error, "error")]
    [InlineData(SidecarEventType.PartialAsr, "partialAsr")]
    [InlineData(SidecarEventType.FinalAsr, "finalAsr")]
    [InlineData(SidecarEventType.PartialMt, "partialMt")]
    [InlineData(SidecarEventType.FinalMt, "finalMt")]
    [InlineData(SidecarEventType.TtsStatus, "ttsStatus")]
    [InlineData(SidecarEventType.Telemetry, "telemetry")]
    [InlineData(SidecarEventType.DuckingState, "duckingState")]
    [InlineData(SidecarEventType.SessionState, "sessionState")]
    [InlineData(SidecarEventType.Error, "error")]
    [InlineData(TranscriptExportFormat.Txt, "txt")]
    [InlineData(TranscriptExportFormat.Md, "md")]
    [InlineData(TranscriptExportFormat.Srt, "srt")]
    public void Enum_wire_string_round_trips<TEnum>(TEnum value, string wire)
        where TEnum : struct, Enum
    {
        string json = JsonSerializer.Serialize(value, SidecarJson.Options);

        Assert.Equal($"\"{wire}\"", json);
        Assert.Equal(value, JsonSerializer.Deserialize<TEnum>(json, SidecarJson.Options));
    }

    [Fact]
    public void SidecarJson_options_are_pinned_to_the_contract()
    {
        Assert.Same(JsonNamingPolicy.CamelCase, SidecarJson.Options.PropertyNamingPolicy);
        Assert.True(SidecarJson.Options.PropertyNameCaseInsensitive);
        Assert.Single(SidecarJson.Options.Converters.OfType<JsonStringEnumConverter>());
        Assert.Same(SidecarJson.Options, SidecarJson.Options);
    }

    [Fact]
    public void HealthResponse_round_trips_with_exact_camel_case_keys()
    {
        HealthResponse original = SampleHealthResponse();

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(HealthResponseKeys, Keys(ElementAt(json)));
        Assert.Equal(LoadedModelsKeys, Keys(ElementAt(json, "loadedModels")));
        Assert.Equal(TelemetryKeys, Keys(ElementAt(json, "telemetry")));
        Assert.Equal(original, Read<HealthResponse>(json));
    }

    [Fact]
    public void HealthResponse_reads_and_rewrites_the_canonical_python_fixture()
    {
        HealthResponse dto = Read<HealthResponse>(CanonicalHealthResponseJson);

        string json = JsonSerializer.Serialize(dto, SidecarJson.Options);

        Assert.Equal(SampleHealthResponse(), dto);
        Assert.Equal("2026-12-12T12:30:00+07:00", StringValue(json, "telemetry", "timestamp"));
        AssertJsonEquivalent(CanonicalHealthResponseJson, json);
    }

    [Fact]
    public void AudioDevicesResponse_round_trips_with_exact_camel_case_keys()
    {
        AudioDevicesResponse original = new()
        {
            Inputs = [SampleDevice(1, "Microphone Array")],
            Outputs = [SampleDevice(4, "Headphones (Realtek)")],
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(AudioDevicesKeys, Keys(ElementAt(json)));
        Assert.Equal(AudioDeviceKeys, Keys(ElementAt(json, "inputs")[0]));
        Assert.Equal(AudioDeviceKeys, Keys(ElementAt(json, "outputs")[0]));
        // Records compare collection properties by reference, so the elements and
        // the re-serialized JSON are compared instead of the record instances.
        AudioDevicesResponse restored = Read<AudioDevicesResponse>(json);

        Assert.Equal(original.Inputs, restored.Inputs);
        Assert.Equal(original.Outputs, restored.Outputs);
        Assert.Equal(json, JsonSerializer.Serialize(restored, SidecarJson.Options));
    }

    [Fact]
    public void AudioProcessesResponse_round_trips_with_exact_camel_case_keys()
    {
        AudioProcessesResponse original = new()
        {
            Processes =
            [
                new AudioProcessDto
                {
                    Pid = 12345,
                    Name = "Zoom.exe",
                    DisplayName = "Zoom Workplace",
                    IsAudioActive = true,
                },
            ],
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(AudioProcessesKeys, Keys(ElementAt(json)));
        Assert.Equal(AudioProcessKeys, Keys(ElementAt(json, "processes")[0]));
        AudioProcessesResponse restored = Read<AudioProcessesResponse>(json);

        Assert.Equal(original.Processes, restored.Processes);
        Assert.Equal(json, JsonSerializer.Serialize(restored, SidecarJson.Options));
    }

    [Fact]
    public void SessionConfigDto_round_trips_with_exact_camel_case_keys()
    {
        SessionConfigDto original = SampleSessionConfig();

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SessionConfigKeys, Keys(ElementAt(json)));
        Assert.Equal(original, Read<SessionConfigDto>(json));
    }

    [Fact]
    public void SessionConfigDto_reads_and_rewrites_the_canonical_python_fixture()
    {
        SessionConfigDto dto = Read<SessionConfigDto>(CanonicalSessionConfigJson);

        Assert.Equal(SampleSessionConfig(), dto);
        string expectedV15 = CanonicalSessionConfigJson.Replace(
            "\"adaptiveSpeedEnabled\": true",
            "\"adaptiveSpeedEnabled\": true,\n  \"ttsVoiceId\": null,\n  \"ttsSpeed\": null,"
                + "\n  \"noiseSuppressionEnabled\": null,\n  \"speakerSeparationMode\": null,"
                + "\n  \"focusedSpeakerId\": null",
            StringComparison.Ordinal);
        AssertJsonEquivalent(expectedV15, JsonSerializer.Serialize(dto, SidecarJson.Options));
    }

    [Fact]
    public void SessionConfigDto_round_trips_the_optional_tts_voice_id()
    {
        SessionConfigDto original = SampleSessionConfig() with { TtsVoiceId = "vi_vieneu_xuantien" };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SessionConfigKeys, Keys(ElementAt(json)));
        Assert.Equal("vi_vieneu_xuantien", StringValue(json, "ttsVoiceId"));
        Assert.Equal(original, Read<SessionConfigDto>(json));
    }

    [Theory]
    [InlineData(0.80)]
    [InlineData(0.85)]
    [InlineData(0.90)]
    [InlineData(1.0)]
    [InlineData(1.55)]
    public void SessionConfigDto_round_trips_v1_2_stable_mode_and_tts_speed(double ttsSpeed)
    {
        SessionConfigDto original = SampleSessionConfig() with
        {
            SpeedMode = SpeedMode.Stable2_3s,
            AdaptiveSpeedEnabled = false,
            TtsSpeed = ttsSpeed,
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SessionConfigKeys, Keys(ElementAt(json)));
        Assert.Equal("stable2_3s", StringValue(json, "speedMode"));
        Assert.Equal(ttsSpeed, ElementAt(json, "ttsSpeed").GetDouble());
        Assert.Equal(original, Read<SessionConfigDto>(json));
        Assert.Empty(original.Validate());
    }

    [Theory]
    [InlineData(0.79)]
    [InlineData(0.5)]
    [InlineData(1.56)]
    [InlineData(2.0)]
    [InlineData(double.NaN)]
    [InlineData(double.PositiveInfinity)]
    public void SessionConfigDto_validate_rejects_tts_speed_outside_v1_2_range(double ttsSpeed)
    {
        SessionConfigDto config = SampleSessionConfig() with { TtsSpeed = ttsSpeed };
        string[] expected = [TtsSpeedViolation];

        Assert.Equal(expected, config.Validate());
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void SessionConfigDto_round_trips_v1_4_noise_suppression_flag(bool enabled)
    {
        SessionConfigDto original = SampleSessionConfig() with
        {
            SourceMode = AudioSourceMode.Microphone,
            NoiseSuppressionEnabled = enabled,
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SessionConfigKeys, Keys(ElementAt(json)));
        Assert.Equal(enabled, ElementAt(json, "noiseSuppressionEnabled").GetBoolean());
        Assert.Equal(original, Read<SessionConfigDto>(json));
    }

    [Fact]
    public void TtsVoicesResponse_round_trips_with_exact_camel_case_keys()
    {
        TtsVoicesResponse original = new()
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
                    Id = "vi_vieneu_minhquan",
                    Language = LanguageCode.Vi,
                    DisplayName = "Minh Quân · Nam Bắc tự nhiên (Studio 24kHz)",
                    Engine = "vieneu_tts",
                    Style = "studio",
                    IsDefault = false,
                    Available = true,
                },
            ],
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(TtsVoicesKeys, Keys(ElementAt(json)));
        Assert.Equal(TtsVoiceKeys, Keys(ElementAt(json, "voices")[0]));
        Assert.Equal(TtsVoiceKeys, Keys(ElementAt(json, "voices")[1]));
        using JsonDocument document = JsonDocument.Parse(json);
        Assert.Equal("vi", document.RootElement.GetProperty("voices")[0].GetProperty("language").GetString());
        Assert.Equal("studio", document.RootElement.GetProperty("voices")[1].GetProperty("style").GetString());
        TtsVoicesResponse restored = Read<TtsVoicesResponse>(json);

        Assert.Equal(original.Voices, restored.Voices);
        Assert.Equal(json, JsonSerializer.Serialize(restored, SidecarJson.Options));
    }

    [Fact]
    public void SessionStatusResponse_round_trips_with_exact_camel_case_keys()
    {
        SessionStatusResponse original = new()
        {
            State = SessionState.Running,
            SessionId = "sess-20261212-123000",
            Config = SampleSessionConfig(),
            StartedAt = At(12, 30),
            ErrorMessage = null,
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SessionStatusKeys, Keys(ElementAt(json)));
        Assert.Equal(SessionConfigKeys, Keys(ElementAt(json, "config")));
        Assert.Equal(original, Read<SessionStatusResponse>(json));
    }

    [Fact]
    public void GlossaryPayload_round_trips_with_exact_camel_case_keys()
    {
        GlossaryPayload original = new()
        {
            Entries =
            [
                new GlossaryEntryDto
                {
                    SourceTerm = "Kubernetes",
                    TargetTerm = "Kubernetes",
                    SourceLang = LanguageCode.En,
                    TargetLang = LanguageCode.Vi,
                    Notes = "Keep technical term",
                },
                new GlossaryEntryDto
                {
                    SourceTerm = "sprint",
                    TargetTerm = "chạy nước rút",
                    SourceLang = LanguageCode.En,
                    TargetLang = LanguageCode.Vi,
                },
            ],
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(GlossaryKeys, Keys(ElementAt(json)));
        Assert.Equal(GlossaryEntryKeys, Keys(ElementAt(json, "entries")[0]));
        Assert.Equal(GlossaryEntryKeys, Keys(ElementAt(json, "entries")[1]));
        GlossaryPayload restored = Read<GlossaryPayload>(json);

        Assert.Equal(original.Entries, restored.Entries);
        Assert.Equal(json, JsonSerializer.Serialize(restored, SidecarJson.Options));
    }

    [Fact]
    public void GlossaryTopics_and_LoadTopic_round_trip_v1_3_camel_case_keys()
    {
        GlossaryTopicsResponse topics = new()
        {
            Topics =
            [
                new GlossaryTopicDto
                {
                    Id = "cybersecurity",
                    Name = "An ninh mạng (Cybersecurity)",
                    Description = "Thuật ngữ an toàn thông tin.",
                    TermCount = 12,
                    Keywords = ["cybersecurity", "an ninh mang"],
                },
            ],
        };

        string topicsJson = JsonSerializer.Serialize(topics, SidecarJson.Options);
        Assert.Equal(["topics"], Keys(ElementAt(topicsJson)));
        Assert.Equal(
            ["id", "name", "description", "termCount", "keywords"],
            Keys(ElementAt(topicsJson, "topics")[0]));
        GlossaryTopicsResponse restoredTopics = Read<GlossaryTopicsResponse>(topicsJson);
        Assert.Equal("cybersecurity", Assert.Single(restoredTopics.Topics).Id);
        Assert.Equal(12, restoredTopics.Topics[0].TermCount);

        LoadGlossaryTopicRequest request = new() { Topic = "cybersecurity", Merge = true };
        string reqJson = JsonSerializer.Serialize(request, SidecarJson.Options);
        Assert.Equal(["topic", "merge"], Keys(ElementAt(reqJson)));
        Assert.Equal(request, Read<LoadGlossaryTopicRequest>(reqJson));

        LoadGlossaryTopicResponse loaded = new()
        {
            Topic = topics.Topics[0],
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
        string loadedJson = JsonSerializer.Serialize(loaded, SidecarJson.Options);
        Assert.Equal(["topic", "entries", "addedCount"], Keys(ElementAt(loadedJson)));
        LoadGlossaryTopicResponse restoredLoaded = Read<LoadGlossaryTopicResponse>(loadedJson);
        Assert.Equal(1, restoredLoaded.AddedCount);
        Assert.Equal("Zero Trust", Assert.Single(restoredLoaded.Entries).SourceTerm);
    }

    [Fact]
    public void SidecarEventDto_round_trips_with_exact_camel_case_keys()
    {
        SidecarEventDto original = SampleFinalMtEvent();

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SidecarEventKeys, Keys(ElementAt(json)));
        Assert.Equal(LatencyKeys, Keys(ElementAt(json, "latency")));
        Assert.Equal(original, Read<SidecarEventDto>(json));
    }

    [Fact]
    public void SidecarEventDto_reads_and_rewrites_the_canonical_python_fixture()
    {
        SidecarEventDto dto = Read<SidecarEventDto>(CanonicalSidecarEventJson);

        Assert.Equal(SampleFinalMtEvent(), dto);
        Assert.Equal("Hãy cùng xem lại lịch trình triển khai.", dto.TranslatedText);
        Assert.Equal(IndochinaOffset, dto.Timestamp.Offset);
        string expectedV15 = CanonicalSidecarEventJson.Replace(
            "\"errorMessage\": null",
            "\"errorMessage\": null,\n  \"speakerId\": null,\n  \"speakerLabel\": null,"
                + "\n  \"isOverlappingSpeech\": null",
            StringComparison.Ordinal);
        AssertJsonEquivalent(expectedV15, JsonSerializer.Serialize(dto, SidecarJson.Options));
    }

    [Fact]
    public void Telemetry_event_serializes_inapplicable_fields_as_null()
    {
        SidecarEventDto telemetryEvent = new()
        {
            EventType = SidecarEventType.Telemetry,
            Timestamp = At(12, 34, millisecond: 500),
            Sequence = 7,
            Telemetry = SampleTelemetry(),
        };

        string json = JsonSerializer.Serialize(telemetryEvent, SidecarJson.Options);

        Assert.Equal(SidecarEventKeys, Keys(ElementAt(json)));
        Assert.Equal("telemetry", StringValue(json, "eventType"));
        Assert.Equal("2026-12-12T12:34:00.5+07:00", StringValue(json, "timestamp"));
        Assert.Equal(TelemetryKeys, Keys(ElementAt(json, "telemetry")));
        string[] inapplicable =
        [
            "utteranceId", "sourceLang", "targetLang", "sourceText", "translatedText", "isFinal", "latency",
            "ttsSpeedMultiplier", "ttsQueueSeconds", "duckingActive", "errorMessage", "speakerId",
            "speakerLabel", "isOverlappingSpeech",
        ];
        foreach (string key in inapplicable)
        {
            Assert.Equal(JsonValueKind.Null, ElementAt(json, key).ValueKind);
        }
    }

    [Fact]
    public void A_real_python_telemetry_event_with_microsecond_precision_is_parsed()
    {
        // Literal dump_camel_json() output of backend/app/core/telemetry.py on the
        // target workstation: Pydantic always writes six fractional digits.
        const string pythonTelemetryEvent = """
            {
              "eventType": "telemetry",
              "timestamp": "2026-12-12T12:35:50.217349+07:00",
              "sequence": 9,
              "telemetry": {
                "timestamp": "2026-12-12T12:35:50.217349+07:00",
                "gpuName": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
                "vramUsedMb": 143.0,
                "vramTotalMb": 6144.0,
                "vramBudgetMb": 4800.0,
                "cpuPercent": 18.9,
                "ramUsedGb": 11.48,
                "ramTotalGb": 15.71
              }
            }
            """;

        SidecarEventDto dto = Read<SidecarEventDto>(pythonTelemetryEvent);

        Assert.Equal(SidecarEventType.Telemetry, dto.EventType);
        Assert.Equal(IndochinaOffset, dto.Timestamp.Offset);
        Assert.Equal(12, dto.Timestamp.Hour);
        Assert.Equal(35, dto.Timestamp.Minute);
        Assert.Equal(50, dto.Timestamp.Second);
        Assert.Equal(217, dto.Timestamp.Millisecond);
        Assert.Equal(349, dto.Timestamp.Microsecond);
        Assert.NotNull(dto.Telemetry);
        Assert.Equal("NVIDIA GeForce RTX 3050 6GB Laptop GPU", dto.Telemetry.GpuName);
        Assert.Equal(143.0, dto.Telemetry.VramUsedMb);
        Assert.Equal(6144.0, dto.Telemetry.VramTotalMb);
        Assert.Equal(4800.0, dto.Telemetry.VramBudgetMb);
        Assert.Equal(dto, Read<SidecarEventDto>(JsonSerializer.Serialize(dto, SidecarJson.Options)));
    }

    [Fact]
    public void Nullable_enum_members_read_wire_strings_and_null()
    {
        const string partialAsr = """
            {
              "eventType": "partialAsr",
              "timestamp": "2026-12-12T05:30:00Z",
              "sequence": 1,
              "sourceLang": "zh",
              "targetLang": null
            }
            """;

        SidecarEventDto dto = Read<SidecarEventDto>(partialAsr);

        Assert.Equal(SidecarEventType.PartialAsr, dto.EventType);
        Assert.Equal(LanguageCode.Zh, dto.SourceLang);
        Assert.Null(dto.TargetLang);
        Assert.Equal(TimeSpan.Zero, dto.Timestamp.Offset);
        // .NET 8 writes a zero offset as +00:00 where Pydantic writes "Z"; both read the other form.
        Assert.Equal("\"2026-12-12T05:30:00+00:00\"", JsonSerializer.Serialize(dto.Timestamp));
        Assert.Equal(dto, Read<SidecarEventDto>(JsonSerializer.Serialize(dto, SidecarJson.Options)));
    }

    [Fact]
    public void SessionConfigDto_validate_rejects_auto_as_the_target_language()
    {
        SessionConfigDto config = SampleSessionConfig() with { TargetLang = LanguageCode.Auto };
        string[] expected = [TargetLangAutoViolation];

        Assert.Equal(expected, config.Validate());
    }

    [Theory]
    [InlineData(LanguageCode.Vi)]
    [InlineData(LanguageCode.En)]
    [InlineData(LanguageCode.Zh)]
    public void SessionConfigDto_validate_rejects_identical_source_and_target_languages(LanguageCode language)
    {
        SessionConfigDto config = SampleSessionConfig() with { SourceLang = language, TargetLang = language };
        string[] expected = [SameLanguageViolation];

        Assert.Equal(expected, config.Validate());
    }

    [Theory]
    [InlineData(0.049)]
    [InlineData(0.0)]
    [InlineData(-0.5)]
    [InlineData(1.01)]
    [InlineData(2.0)]
    [InlineData(double.NaN)]
    [InlineData(double.PositiveInfinity)]
    public void SessionConfigDto_validate_rejects_ducking_levels_outside_the_range(double duckingLevel)
    {
        SessionConfigDto config = SampleSessionConfig() with { DuckingLevel = duckingLevel };
        string[] expected = [DuckingLevelViolation];

        Assert.Equal(expected, config.Validate());
    }

    [Theory]
    [InlineData(LanguageCode.En, LanguageCode.Vi, 0.05)]
    [InlineData(LanguageCode.Auto, LanguageCode.Vi, 0.30)]
    [InlineData(LanguageCode.Auto, LanguageCode.Zh, 1.0)]
    [InlineData(LanguageCode.Zh, LanguageCode.En, 0.5)]
    public void SessionConfigDto_validate_accepts_valid_configurations(
        LanguageCode sourceLang, LanguageCode targetLang, double duckingLevel)
    {
        SessionConfigDto config = SampleSessionConfig() with
        {
            SourceLang = sourceLang,
            TargetLang = targetLang,
            DuckingLevel = duckingLevel,
        };

        Assert.Empty(config.Validate());
    }

    [Fact]
    public void SessionConfigDto_validate_reports_every_violated_rule()
    {
        SessionConfigDto config = SampleSessionConfig() with { TargetLang = LanguageCode.Auto, DuckingLevel = 2.0 };
        string[] expected = [TargetLangAutoViolation, DuckingLevelViolation];

        Assert.Equal(expected, config.Validate());
    }

    [Theory]
    [InlineData("sourceMode")]
    [InlineData("sourceLang")]
    [InlineData("targetLang")]
    [InlineData("speedMode")]
    [InlineData("autoDuckingEnabled")]
    [InlineData("duckingLevel")]
    [InlineData("adaptiveSpeedEnabled")]
    public void SessionConfigDto_rejects_payloads_that_miss_a_required_field(string missingField)
    {
        JsonObject payload = JsonNode.Parse(CanonicalSessionConfigJson)!.AsObject();
        payload.Remove(missingField);

        Assert.Throws<JsonException>(() => Read<SessionConfigDto>(payload.ToJsonString()));
    }

    [Fact]
    public void SessionConfigDto_defaults_optional_fields_to_null_when_absent()
    {
        const string minimal = """
            {
              "sourceMode": "microphone",
              "sourceLang": "auto",
              "targetLang": "en",
              "speedMode": "balanced",
              "autoDuckingEnabled": false,
              "duckingLevel": 1.0,
              "adaptiveSpeedEnabled": false
            }
            """;

        SessionConfigDto dto = Read<SessionConfigDto>(minimal);

        Assert.Null(dto.TargetProcessPid);
        Assert.Null(dto.InputDeviceId);
        Assert.Null(dto.OutputDeviceId);
        Assert.Null(dto.TtsVoiceId);
        Assert.Null(dto.TtsSpeed);
        Assert.Null(dto.NoiseSuppressionEnabled);
        Assert.Null(dto.SpeakerSeparationMode);
        Assert.Null(dto.FocusedSpeakerId);
        Assert.Equal(AudioSourceMode.Microphone, dto.SourceMode);
        Assert.Equal(SpeedMode.Balanced, dto.SpeedMode);
        Assert.Empty(dto.Validate());
    }

    [Fact]
    public void Unknown_properties_are_ignored_like_pydantic_extra_ignore()
    {
        string withUnknown = CanonicalSessionConfigJson.Replace(
            "\"sourceMode\"",
            "\"somethingNew\": 1, \"sourceMode\"",
            StringComparison.Ordinal);

        Assert.Equal(SampleSessionConfig(), Read<SessionConfigDto>(withUnknown));
    }

    [Fact]
    public void Property_names_are_matched_case_insensitively()
    {
        string pascalCase = CanonicalSessionConfigJson
            .Replace("\"sourceLang\"", "\"SourceLang\"", StringComparison.Ordinal)
            .Replace("\"targetLang\"", "\"TARGETLANG\"", StringComparison.Ordinal);

        Assert.Equal(SampleSessionConfig(), Read<SessionConfigDto>(pascalCase));
    }

    [Fact]
    public void SessionConfigDto_round_trips_v1_5_speaker_separation_fields()
    {
        SessionConfigDto original = SampleSessionConfig() with
        {
            SourceLang = LanguageCode.Fr,
            TargetLang = LanguageCode.Ko,
            SpeakerSeparationMode = SpeakerSeparationMode.FocusDominant,
            FocusedSpeakerId = "spk-2",
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SessionConfigKeys, Keys(ElementAt(json)));
        Assert.Equal("focusDominant", StringValue(json, "speakerSeparationMode"));
        Assert.Equal("spk-2", StringValue(json, "focusedSpeakerId"));
        Assert.Equal("fr", StringValue(json, "sourceLang"));
        Assert.Equal("ko", StringValue(json, "targetLang"));
        Assert.Equal(original, Read<SessionConfigDto>(json));
        Assert.Empty(original.Validate());
    }

    [Fact]
    public void SidecarEventDto_round_trips_v1_5_speaker_attribution_fields()
    {
        SidecarEventDto original = SampleFinalMtEvent() with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Nguoi noi 1",
            IsOverlappingSpeech = true,
        };

        string json = JsonSerializer.Serialize(original, SidecarJson.Options);

        Assert.Equal(SidecarEventKeys, Keys(ElementAt(json)));
        Assert.Equal("spk-1", StringValue(json, "speakerId"));
        Assert.Equal("Nguoi noi 1", StringValue(json, "speakerLabel"));
        Assert.True(ElementAt(json, "isOverlappingSpeech").GetBoolean());
        Assert.Equal(original, Read<SidecarEventDto>(json));
    }

    [Fact]
    public void Legacy_sidecar_event_without_v1_5_speaker_fields_defaults_to_null()
    {
        SidecarEventDto dto = Read<SidecarEventDto>(CanonicalSidecarEventJson);

        Assert.Null(dto.SpeakerId);
        Assert.Null(dto.SpeakerLabel);
        Assert.Null(dto.IsOverlappingSpeech);
    }

    [Fact]
    public void Records_are_immutable_and_compare_by_value()
    {
        SessionConfigDto original = SampleSessionConfig();

        SessionConfigDto copy = original with { };
        SessionConfigDto changed = original with { DuckingLevel = 0.6 };

        Assert.NotSame(original, copy);
        Assert.Equal(original, copy);
        Assert.NotEqual(original, changed);
        Assert.Equal(0.30, original.DuckingLevel);
        Assert.Equal(0.60, changed.DuckingLevel);
    }

    private static T Read<T>(string json) where T : class
        => JsonSerializer.Deserialize<T>(json, SidecarJson.Options)!;

    private static DateTimeOffset At(int hour, int minute, int second = 0, int millisecond = 0)
        => new(2026, 12, 12, hour, minute, second, millisecond, IndochinaOffset);

    private static TelemetrySnapshotDto SampleTelemetry() => new()
    {
        Timestamp = At(12, 30),
        GpuName = "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
        VramUsedMb = 143.0,
        VramTotalMb = 6144.0,
        VramBudgetMb = 4800.0,
        CpuPercent = 12.5,
        RamUsedGb = 7.4,
        RamTotalGb = 15.71,
    };

    private static HealthResponse SampleHealthResponse() => new()
    {
        Status = "ok",
        SidecarVersion = "0.1.0",
        SessionState = SessionState.Idle,
        LlamaServerReady = false,
        LoadedModels = new LoadedModelsDto(),
        Telemetry = SampleTelemetry(),
    };

    private static AudioDeviceDto SampleDevice(int id, string name) => new()
    {
        Id = id,
        Name = name,
        HostApi = "Windows WASAPI",
        Channels = 2,
        DefaultSampleRate = 48000,
        IsDefault = true,
    };

    private static SessionConfigDto SampleSessionConfig() => new()
    {
        SourceMode = AudioSourceMode.ProcessLoopback,
        TargetProcessPid = 12345,
        InputDeviceId = null,
        OutputDeviceId = 4,
        SourceLang = LanguageCode.En,
        TargetLang = LanguageCode.Vi,
        SpeedMode = SpeedMode.UltraFast,
        AutoDuckingEnabled = true,
        DuckingLevel = 0.30,
        AdaptiveSpeedEnabled = true,
    };

    private static SidecarEventDto SampleFinalMtEvent() => new()
    {
        EventType = SidecarEventType.FinalMt,
        Timestamp = At(12, 30, second: 1),
        UtteranceId = "utt-0001",
        Sequence = 42,
        SourceLang = LanguageCode.En,
        TargetLang = LanguageCode.Vi,
        SourceText = "Let's review the deployment timeline.",
        TranslatedText = "Hãy cùng xem lại lịch trình triển khai.",
        IsFinal = true,
        Latency = new LatencyBreakdownDto
        {
            CaptureMs = 45.0,
            AsrMs = 220.0,
            MtTtftMs = 195.0,
            TtsTtfaMs = 170.0,
            TotalTtfaMs = 630.0,
        },
        TtsSpeedMultiplier = 1.0,
        TtsQueueSeconds = 0.4,
        DuckingActive = true,
        Telemetry = null,
        ErrorMessage = null,
    };

    /// <summary>Resolves a nested object or value inside <paramref name="json"/> by its property path.</summary>
    private static JsonElement ElementAt(string json, params string[] path)
    {
        using JsonDocument document = JsonDocument.Parse(json);
        JsonElement current = document.RootElement;
        foreach (string property in path)
        {
            current = current.GetProperty(property);
        }

        return current.Clone();
    }

    private static string[] Keys(JsonElement element)
        => [.. element.EnumerateObject().Select(property => property.Name)];

    private static string StringValue(string json, params string[] path)
        => ElementAt(json, path).GetString()!;

    /// <summary>
    /// Compares two JSON documents structurally: identical key order and names,
    /// numbers by value (143 and 143.0 are the same JSON number), strings exactly.
    /// </summary>
    private static void AssertJsonEquivalent(string expectedJson, string actualJson)
    {
        using JsonDocument expected = JsonDocument.Parse(expectedJson);
        using JsonDocument actual = JsonDocument.Parse(actualJson);
        AssertJsonElementEquivalent(expected.RootElement, actual.RootElement, "$");
    }

    private static void AssertJsonElementEquivalent(JsonElement expected, JsonElement actual, string path)
    {
        Assert.Equal(expected.ValueKind, actual.ValueKind);
        switch (expected.ValueKind)
        {
            case JsonValueKind.Object:
                string[] expectedKeys = Keys(expected);
                string[] actualKeys = Keys(actual);
                Assert.True(
                    expectedKeys.SequenceEqual(actualKeys),
                    $"{path}: expected keys [{string.Join(", ", expectedKeys)}] but found "
                        + $"[{string.Join(", ", actualKeys)}].");
                foreach (string key in expectedKeys)
                {
                    AssertJsonElementEquivalent(expected.GetProperty(key), actual.GetProperty(key), $"{path}.{key}");
                }

                break;

            case JsonValueKind.Array:
                Assert.Equal(expected.GetArrayLength(), actual.GetArrayLength());
                for (int index = 0; index < expected.GetArrayLength(); index++)
                {
                    AssertJsonElementEquivalent(expected[index], actual[index], $"{path}[{index}]");
                }

                break;

            case JsonValueKind.Number:
                Assert.True(
                    expected.GetDouble() == actual.GetDouble(),
                    $"{path}: expected {expected.GetRawText()} but found {actual.GetRawText()}.");
                break;

            case JsonValueKind.String:
                Assert.Equal(expected.GetString(), actual.GetString());
                break;

            default:
                // True, False and Null are fully covered by the ValueKind comparison above.
                break;
        }
    }
}
