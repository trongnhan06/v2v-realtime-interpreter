using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;
using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>Default <see cref="ISidecarApiClient"/> implementation over a typed <see cref="HttpClient"/>.</summary>
public sealed class SidecarApiClient : ISidecarApiClient
{
    private const string HealthEndpoint = "api/health";
    private const string AudioDevicesEndpoint = "api/audio/devices";
    private const string AudioProcessesEndpoint = "api/audio/processes";
    private const string SessionStatusEndpoint = "api/session/status";
    private const string SessionStartEndpoint = "api/session/start";
    private const string SessionStopEndpoint = "api/session/stop";
    private const string SessionConfigEndpoint = "api/session/config";
    private const string SessionCancelEndpoint = "api/session/cancel";
    private const string GlossaryEndpoint = "api/glossary";
    private const string GlossaryTopicsEndpoint = "api/glossary/topics";
    private const string GlossaryTopicLoadEndpoint = "api/glossary/topics/load";
    private const string TtsVoicesEndpoint = "api/tts/voices";

    private readonly HttpClient _http;

    public SidecarApiClient(HttpClient http)
    {
        ArgumentNullException.ThrowIfNull(http);
        _http = http;
    }

    public Task<HealthResponse> GetHealthAsync(CancellationToken cancellationToken = default)
        => SendAsync<HealthResponse>(HttpMethod.Get, HealthEndpoint, payload: null, cancellationToken);

    public Task<AudioDevicesResponse> GetAudioDevicesAsync(CancellationToken cancellationToken = default)
        => SendAsync<AudioDevicesResponse>(HttpMethod.Get, AudioDevicesEndpoint, payload: null, cancellationToken);

    public Task<AudioProcessesResponse> GetAudioProcessesAsync(CancellationToken cancellationToken = default)
        => SendAsync<AudioProcessesResponse>(HttpMethod.Get, AudioProcessesEndpoint, payload: null, cancellationToken);

    public Task<SessionStatusResponse> GetSessionStatusAsync(CancellationToken cancellationToken = default)
        => SendAsync<SessionStatusResponse>(HttpMethod.Get, SessionStatusEndpoint, payload: null, cancellationToken);

    public Task<SessionStatusResponse> StartSessionAsync(SessionConfigDto config, CancellationToken cancellationToken = default)
    {
        EnsureValid(config);
        return SendAsync<SessionStatusResponse>(HttpMethod.Post, SessionStartEndpoint, config, cancellationToken);
    }

    public Task<SessionStatusResponse> StopSessionAsync(CancellationToken cancellationToken = default)
        => SendAsync<SessionStatusResponse>(HttpMethod.Post, SessionStopEndpoint, payload: null, cancellationToken);

    public Task<SessionStatusResponse> UpdateSessionConfigAsync(SessionConfigDto config, CancellationToken cancellationToken = default)
    {
        EnsureValid(config);
        return SendAsync<SessionStatusResponse>(HttpMethod.Patch, SessionConfigEndpoint, config, cancellationToken);
    }

    public Task<SessionStatusResponse> CancelCurrentUtteranceAsync(CancellationToken cancellationToken = default)
        => SendAsync<SessionStatusResponse>(HttpMethod.Post, SessionCancelEndpoint, payload: null, cancellationToken);

    public Task<GlossaryPayload> GetGlossaryAsync(CancellationToken cancellationToken = default)
        => SendAsync<GlossaryPayload>(HttpMethod.Get, GlossaryEndpoint, payload: null, cancellationToken);

    public Task<GlossaryPayload> UpdateGlossaryAsync(GlossaryPayload payload, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(payload);
        return SendAsync<GlossaryPayload>(HttpMethod.Put, GlossaryEndpoint, payload, cancellationToken);
    }

    public Task<GlossaryTopicsResponse> GetGlossaryTopicsAsync(CancellationToken cancellationToken = default)
        => SendAsync<GlossaryTopicsResponse>(HttpMethod.Get, GlossaryTopicsEndpoint, payload: null, cancellationToken);

    public Task<LoadGlossaryTopicResponse> LoadGlossaryTopicAsync(
        LoadGlossaryTopicRequest request,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(request);
        return SendAsync<LoadGlossaryTopicResponse>(HttpMethod.Post, GlossaryTopicLoadEndpoint, request, cancellationToken);
    }

    public Task<TtsVoicesResponse> GetTtsVoicesAsync(CancellationToken cancellationToken = default)
        => SendAsync<TtsVoicesResponse>(HttpMethod.Get, TtsVoicesEndpoint, payload: null, cancellationToken);

    public async Task<TranscriptExportFile> ExportTranscriptAsync(
        TranscriptExportFormat format,
        CancellationToken cancellationToken = default)
    {
        string extension = ToExtension(format);
        string endpoint = "api/transcript/export?format=" + extension;

        using HttpResponseMessage response = await _http
            .GetAsync(endpoint, HttpCompletionOption.ResponseHeadersRead, cancellationToken)
            .ConfigureAwait(false);

        if (!response.IsSuccessStatusCode)
        {
            string rawBody = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            throw BuildException(response.StatusCode, endpoint, rawBody);
        }

        byte[] content = await response.Content.ReadAsByteArrayAsync(cancellationToken).ConfigureAwait(false);
        string contentType = response.Content.Headers.ContentType?.ToString() ?? "application/octet-stream";
        string fileName = ResolveFileName(response.Content.Headers.ContentDisposition, extension);

        return new TranscriptExportFile(content, contentType, fileName);
    }

    private async Task<TResponse> SendAsync<TResponse>(
        HttpMethod method,
        string endpoint,
        object? payload,
        CancellationToken cancellationToken)
        where TResponse : class
    {
        using HttpRequestMessage request = new(method, endpoint);
        if (payload is not null)
        {
            request.Content = JsonContent.Create(payload, payload.GetType(), options: SidecarJson.Options);
        }

        using HttpResponseMessage response = await _http
            .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationToken)
            .ConfigureAwait(false);

        string rawBody = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);

        if (!response.IsSuccessStatusCode)
        {
            throw BuildException(response.StatusCode, endpoint, rawBody);
        }

        TResponse? parsed = JsonSerializer.Deserialize<TResponse>(rawBody, SidecarJson.Options);
        return parsed ?? throw new SidecarApiException(
            response.StatusCode,
            endpoint,
            "The sidecar returned an empty JSON payload.",
            rawBody);
    }

    private static void EnsureValid(SessionConfigDto config)
    {
        ArgumentNullException.ThrowIfNull(config);

        IReadOnlyList<string> violations = config.Validate();
        if (violations.Count == 0)
        {
            return;
        }

        throw new ArgumentException(
            "Session configuration is invalid: " + string.Join(" ", violations),
            nameof(config));
    }

    private static SidecarApiException BuildException(HttpStatusCode statusCode, string endpoint, string rawBody)
        => new(statusCode, endpoint, ExtractDetail(rawBody), rawBody);

    private static string ExtractDetail(string rawBody)
    {
        if (string.IsNullOrWhiteSpace(rawBody))
        {
            return "The sidecar returned no response body.";
        }

        try
        {
            using JsonDocument document = JsonDocument.Parse(rawBody);
            if (document.RootElement.ValueKind == JsonValueKind.Object
                && document.RootElement.TryGetProperty("detail", out JsonElement detail))
            {
                return detail.ValueKind == JsonValueKind.String
                    ? detail.GetString() ?? rawBody.Trim()
                    : detail.GetRawText();
            }
        }
        catch (JsonException)
        {
            // Not JSON: the FastAPI error shape is absent, fall back to the raw body below.
        }

        return rawBody.Trim();
    }

    private static string ToExtension(TranscriptExportFormat format) => format switch
    {
        TranscriptExportFormat.Txt => "txt",
        TranscriptExportFormat.Md => "md",
        TranscriptExportFormat.Srt => "srt",
        _ => throw new ArgumentOutOfRangeException(
            nameof(format),
            format.ToString(),
            "Unsupported transcript export format."),
    };

    private static string ResolveFileName(ContentDispositionHeaderValue? disposition, string extension)
    {
        string fallback = string.Concat("transcript.", extension);

        if (disposition is null)
        {
            return fallback;
        }

        string? candidate = disposition.FileNameStar ?? disposition.FileName;
        if (string.IsNullOrWhiteSpace(candidate))
        {
            return fallback;
        }

        string trimmed = candidate.Trim().Trim('"');
        if (trimmed.Length == 0)
        {
            return fallback;
        }

        if (trimmed.Contains('%', StringComparison.Ordinal))
        {
            trimmed = Uri.UnescapeDataString(trimmed);
        }

        return string.IsNullOrWhiteSpace(trimmed) ? fallback : trimmed;
    }
}
