using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Typed client for the 12 REST endpoints (v1.0 + v1.1 additive) of the Python AI Engine
/// Sidecar (<c>http://127.0.0.1:8001</c>). Every payload is serialized with
/// <see cref="SidecarJson.Options"/> so the wire format stays camelCase.
/// </summary>
public interface ISidecarApiClient
{
    /// <summary><c>GET /api/health</c>.</summary>
    Task<HealthResponse> GetHealthAsync(CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/audio/devices</c>.</summary>
    Task<AudioDevicesResponse> GetAudioDevicesAsync(CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/audio/processes</c>.</summary>
    Task<AudioProcessesResponse> GetAudioProcessesAsync(CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/session/status</c>.</summary>
    Task<SessionStatusResponse> GetSessionStatusAsync(CancellationToken cancellationToken = default);

    /// <summary><c>POST /api/session/start</c>.</summary>
    Task<SessionStatusResponse> StartSessionAsync(SessionConfigDto config, CancellationToken cancellationToken = default);

    /// <summary><c>POST /api/session/stop</c>.</summary>
    Task<SessionStatusResponse> StopSessionAsync(CancellationToken cancellationToken = default);

    /// <summary><c>PATCH /api/session/config</c>.</summary>
    Task<SessionStatusResponse> UpdateSessionConfigAsync(SessionConfigDto config, CancellationToken cancellationToken = default);

    /// <summary><c>POST /api/session/cancel</c> (barge-in of the current utterance).</summary>
    Task<SessionStatusResponse> CancelCurrentUtteranceAsync(CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/glossary</c>.</summary>
    Task<GlossaryPayload> GetGlossaryAsync(CancellationToken cancellationToken = default);

    /// <summary><c>PUT /api/glossary</c>.</summary>
    Task<GlossaryPayload> UpdateGlossaryAsync(GlossaryPayload payload, CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/glossary/topics</c> (v1.3 domain glossary packs).</summary>
    Task<GlossaryTopicsResponse> GetGlossaryTopicsAsync(CancellationToken cancellationToken = default);

    /// <summary><c>POST /api/glossary/topics/load</c> (v1.3 load a domain glossary pack).</summary>
    Task<LoadGlossaryTopicResponse> LoadGlossaryTopicAsync(
        LoadGlossaryTopicRequest request,
        CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/tts/voices</c> (v1.1 local CPU studio voice catalog).</summary>
    Task<TtsVoicesResponse> GetTtsVoicesAsync(CancellationToken cancellationToken = default);

    /// <summary><c>GET /api/transcript/export?format=txt|md|srt</c>.</summary>
    Task<TranscriptExportFile> ExportTranscriptAsync(TranscriptExportFormat format, CancellationToken cancellationToken = default);
}
