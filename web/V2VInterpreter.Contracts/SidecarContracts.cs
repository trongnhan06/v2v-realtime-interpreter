using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace V2VInterpreter.Contracts;

/// <summary>
/// The single System.Text.Json configuration shared by every DTO in this namespace.
/// It mirrors <c>backend/app/core/schemas.py</c> (Pydantic <c>alias_generator=to_camel</c>)
/// so the Python AI Engine Sidecar and the Blazor Web App exchange the same camelCase JSON.
/// </summary>
public static class SidecarJson
{
    /// <summary>CamelCase property names, case-insensitive reads and camelCase string enums.</summary>
    public static JsonSerializerOptions Options { get; } = Create();

    private static JsonSerializerOptions Create()
    {
        var options = new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
            PropertyNameCaseInsensitive = true,
        };
        options.Converters.Add(new JsonStringEnumConverter(JsonNamingPolicy.CamelCase));
        return options;
    }
}

/// <summary>Language of an utterance. <see cref="LanguageCode.Auto"/> is valid for the source language only.</summary>
public enum LanguageCode
{
    Vi,
    En,
    Zh,
    Ja,
    Ko,
    Fr,
    De,
    Es,
    It,
    Ru,
    Auto,
}

/// <summary>Multi-speaker separation policy of one session (ADR-012 v1.5).</summary>
public enum SpeakerSeparationMode
{
    Off,
    Diarize,
    FocusDominant,
}

/// <summary>Where the meeting audio is captured from.</summary>
public enum AudioSourceMode
{
    ProcessLoopback,
    BrowserTab,
    Microphone,
}

/// <summary>Latency / quality trade-off of the streaming pipeline.</summary>
public enum SpeedMode
{
    UltraFast,
    Balanced,
    Stable2_3s,
}

/// <summary>Lifecycle state of an interpretation session.</summary>
public enum SessionState
{
    Idle,
    Starting,
    Running,
    Stopping,
    Error,
}

/// <summary>Discriminator carried by every <see cref="SidecarEventDto"/> on <c>/ws/events</c>.</summary>
public enum SidecarEventType
{
    PartialAsr,
    FinalAsr,
    PartialMt,
    FinalMt,
    TtsStatus,
    Telemetry,
    DuckingState,
    SessionState,
    Error,
}

/// <summary>File format of an exported bilingual transcript.</summary>
public enum TranscriptExportFormat
{
    Txt,
    Md,
    Srt,
}

/// <summary>Model identifiers currently loaded by the Sidecar; <see langword="null"/> means "not loaded".</summary>
public sealed record LoadedModelsDto
{
    public string? Asr { get; init; }

    public string? Mt { get; init; }

    public string? TtsVi { get; init; }

    public string? TtsEnZh { get; init; }
}

/// <summary>One hardware sample: GPU VRAM from NVML plus CPU / RAM counters.</summary>
public sealed record TelemetrySnapshotDto
{
    public required DateTimeOffset Timestamp { get; init; }

    public required string GpuName { get; init; }

    public required double VramUsedMb { get; init; }

    public required double VramTotalMb { get; init; }

    public required double VramBudgetMb { get; init; }

    public required double CpuPercent { get; init; }

    public required double RamUsedGb { get; init; }

    public required double RamTotalGb { get; init; }
}

/// <summary>Response of <c>GET /api/health</c>.</summary>
public sealed record HealthResponse
{
    public required string Status { get; init; }

    public required string SidecarVersion { get; init; }

    public required SessionState SessionState { get; init; }

    public required bool LlamaServerReady { get; init; }

    public required LoadedModelsDto LoadedModels { get; init; }

    public required TelemetrySnapshotDto Telemetry { get; init; }
}

/// <summary>One Windows audio endpoint as exposed by <c>sounddevice</c>.</summary>
public sealed record AudioDeviceDto
{
    public required int Id { get; init; }

    public required string Name { get; init; }

    public required string HostApi { get; init; }

    public required int Channels { get; init; }

    public required int DefaultSampleRate { get; init; }

    public required bool IsDefault { get; init; }
}

/// <summary>Response of <c>GET /api/audio/devices</c>.</summary>
public sealed record AudioDevicesResponse
{
    public required IReadOnlyList<AudioDeviceDto> Inputs { get; init; }

    public required IReadOnlyList<AudioDeviceDto> Outputs { get; init; }
}

/// <summary>One process that can be captured through WASAPI per-process loopback.</summary>
public sealed record AudioProcessDto
{
    public required int Pid { get; init; }

    public required string Name { get; init; }

    public required string DisplayName { get; init; }

    public required bool IsAudioActive { get; init; }
}

/// <summary>Response of <c>GET /api/audio/processes</c>.</summary>
public sealed record AudioProcessesResponse
{
    public required IReadOnlyList<AudioProcessDto> Processes { get; init; }
}

/// <summary>Body of <c>POST /api/session/start</c> and <c>PATCH /api/session/config</c>.</summary>
public sealed record SessionConfigDto
{
    /// <summary>Lowest ducking level allowed by the contract.</summary>
    public const double DuckingLevelMinimum = 0.05;

    /// <summary>Highest ducking level allowed by the contract.</summary>
    public const double DuckingLevelMaximum = 1.0;

    /// <summary>Lowest fixed TTS speed allowed by the v1.2 contract.</summary>
    public const double TtsSpeedMinimum = 0.80;

    /// <summary>Highest fixed TTS speed allowed by the v1.2 contract.</summary>
    public const double TtsSpeedMaximum = 1.55;

    public required AudioSourceMode SourceMode { get; init; }

    public int? TargetProcessPid { get; init; }

    public int? InputDeviceId { get; init; }

    public int? OutputDeviceId { get; init; }

    public required LanguageCode SourceLang { get; init; }

    public required LanguageCode TargetLang { get; init; }

    public required SpeedMode SpeedMode { get; init; }

    public required bool AutoDuckingEnabled { get; init; }

    public required double DuckingLevel { get; init; }

    public required bool AdaptiveSpeedEnabled { get; init; }

    /// <summary>
    /// Optional v1.1 studio/fast CPU TTS voice id; <see langword="null"/> selects the
    /// Ultra-Fast Piper default for <see cref="TargetLang"/>.
    /// </summary>
    public string? TtsVoiceId { get; init; }

    /// <summary>
    /// Optional v1.2 fixed TTS playback speed in <c>[0.80, 1.55]</c>; <see langword="null"/>
    /// defaults to <c>1.0x</c> when <see cref="AdaptiveSpeedEnabled"/> is <see langword="false"/>.
    /// </summary>
    public double? TtsSpeed { get; init; }

    /// <summary>
    /// Optional v1.4 CPU active noise suppression for physical microphones before Silero VAD v5;
    /// <see langword="null"/> defaults to <see langword="false"/> for legacy callers.
    /// </summary>
    public bool? NoiseSuppressionEnabled { get; init; }

    /// <summary>
    /// Optional v1.5 multi-speaker separation policy; <see langword="null"/> defaults to
    /// <see cref="SpeakerSeparationMode.Off"/> for legacy callers.
    /// </summary>
    public SpeakerSeparationMode? SpeakerSeparationMode { get; init; }

    /// <summary>
    /// Optional v1.5 speaker id (e.g. <c>"spk-1"</c>) pinning the voice to keep during
    /// overlapped speech when <see cref="SpeakerSeparationMode"/> is
    /// <see cref="SpeakerSeparationMode.FocusDominant"/>.
    /// </summary>
    public string? FocusedSpeakerId { get; init; }

    /// <summary>
    /// Applies the same rules as the Pydantic model validator in
    /// <c>backend/app/core/schemas.py</c>. Returns every violated rule; an empty
    /// list means the configuration is valid.
    /// </summary>
    public IReadOnlyList<string> Validate()
    {
        List<string> violations = [];

        if (TargetLang == LanguageCode.Auto)
        {
            violations.Add("targetLang must not be \"auto\": the target language has to be explicit.");
        }

        if (SourceLang != LanguageCode.Auto && SourceLang == TargetLang)
        {
            violations.Add("sourceLang must differ from targetLang when sourceLang is not \"auto\".");
        }

        if (!double.IsFinite(DuckingLevel) || DuckingLevel < DuckingLevelMinimum || DuckingLevel > DuckingLevelMaximum)
        {
            violations.Add(
                $"duckingLevel must be within [{FormatLevel(DuckingLevelMinimum)}, {FormatLevel(DuckingLevelMaximum)}].");
        }

        if (TtsSpeed is double ttsSpeed
            && (!double.IsFinite(ttsSpeed) || ttsSpeed < TtsSpeedMinimum || ttsSpeed > TtsSpeedMaximum))
        {
            violations.Add(
                $"ttsSpeed must be within [{FormatLevel(TtsSpeedMinimum)}, {FormatLevel(TtsSpeedMaximum)}].");
        }

        return violations.AsReadOnly();
    }

    private static string FormatLevel(double level) => level.ToString("0.0#", CultureInfo.InvariantCulture);
}

/// <summary>Response of the session <c>start</c> / <c>stop</c> / <c>config</c> endpoints.</summary>
public sealed record SessionStatusResponse
{
    public required SessionState State { get; init; }

    public required string SessionId { get; init; }

    public required SessionConfigDto Config { get; init; }

    public required DateTimeOffset StartedAt { get; init; }

    public string? ErrorMessage { get; init; }
}

/// <summary>One live glossary term mapping.</summary>
public sealed record GlossaryEntryDto
{
    public required string SourceTerm { get; init; }

    public required string TargetTerm { get; init; }

    public required LanguageCode SourceLang { get; init; }

    public required LanguageCode TargetLang { get; init; }

    public string? Notes { get; init; }
}

/// <summary>Body of <c>PUT /api/glossary</c> and response of <c>GET /api/glossary</c>.</summary>
public sealed record GlossaryPayload
{
    public required IReadOnlyList<GlossaryEntryDto> Entries { get; init; }
}

/// <summary>Summary of one curated domain glossary pack from <c>GET /api/glossary/topics</c> (v1.3).</summary>
public sealed record GlossaryTopicDto
{
    public required string Id { get; init; }

    public required string Name { get; init; }

    public required string Description { get; init; }

    public required int TermCount { get; init; }

    public IReadOnlyList<string> Keywords { get; init; } = [];
}

/// <summary>Response of <c>GET /api/glossary/topics</c> (v1.3).</summary>
public sealed record GlossaryTopicsResponse
{
    public required IReadOnlyList<GlossaryTopicDto> Topics { get; init; }
}

/// <summary>Body of <c>POST /api/glossary/topics/load</c> (v1.3).</summary>
public sealed record LoadGlossaryTopicRequest
{
    public required string Topic { get; init; }

    public bool Merge { get; init; } = true;
}

/// <summary>Response of <c>POST /api/glossary/topics/load</c> (v1.3).</summary>
public sealed record LoadGlossaryTopicResponse
{
    public required GlossaryTopicDto Topic { get; init; }

    public required IReadOnlyList<GlossaryEntryDto> Entries { get; init; }

    public required int AddedCount { get; init; }
}

/// <summary>One selectable local CPU TTS voice from <c>GET /api/tts/voices</c> (v1.1).</summary>
public sealed record TtsVoiceDto
{
    public required string Id { get; init; }

    public required LanguageCode Language { get; init; }

    public required string DisplayName { get; init; }

    public required string Engine { get; init; }

    public required string Style { get; init; }

    public required bool IsDefault { get; init; }

    public required bool Available { get; init; }
}

/// <summary>Response of <c>GET /api/tts/voices</c> (v1.1).</summary>
public sealed record TtsVoicesResponse
{
    public required IReadOnlyList<TtsVoiceDto> Voices { get; init; }
}

/// <summary>Stage latencies of one utterance in milliseconds.</summary>
public sealed record LatencyBreakdownDto
{
    public required double CaptureMs { get; init; }

    public required double AsrMs { get; init; }

    public required double MtTtftMs { get; init; }

    public required double TtsTtfaMs { get; init; }

    public required double TotalTtfaMs { get; init; }
}

/// <summary>
/// Uniform envelope of every message on <c>/ws/events</c>. Fields that do not apply
/// to a given <see cref="EventType"/> are <see langword="null"/> and are serialized
/// as JSON <c>null</c>; nullable members mirror the optional Pydantic fields.
/// </summary>
public sealed record SidecarEventDto
{
    public required SidecarEventType EventType { get; init; }

    public required DateTimeOffset Timestamp { get; init; }

    public string? UtteranceId { get; init; }

    public required int Sequence { get; init; }

    public LanguageCode? SourceLang { get; init; }

    public LanguageCode? TargetLang { get; init; }

    public string? SourceText { get; init; }

    public string? TranslatedText { get; init; }

    public bool? IsFinal { get; init; }

    public LatencyBreakdownDto? Latency { get; init; }

    public double? TtsSpeedMultiplier { get; init; }

    public double? TtsQueueSeconds { get; init; }

    public bool? DuckingActive { get; init; }

    public TelemetrySnapshotDto? Telemetry { get; init; }

    public string? ErrorMessage { get; init; }

    /// <summary>Optional v1.5 multi-speaker id (e.g. <c>"spk-1"</c>).</summary>
    public string? SpeakerId { get; init; }

    /// <summary>Optional v1.5 human-readable speaker label (e.g. <c>"Người nói 1"</c>).</summary>
    public string? SpeakerLabel { get; init; }

    /// <summary>Optional v1.5 flag: <see langword="true"/> when simultaneous crosstalk was detected.</summary>
    public bool? IsOverlappingSpeech { get; init; }
}
