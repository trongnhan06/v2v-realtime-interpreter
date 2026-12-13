namespace V2VInterpreter.Web.Options;

/// <summary>
/// Connection settings for the local Python AI Engine Sidecar (<c>127.0.0.1:8001</c>).
/// Bound from the <c>Sidecar</c> configuration section.
/// </summary>
public sealed class SidecarOptions
{
    /// <summary>Configuration section name.</summary>
    public const string SectionName = "Sidecar";

    /// <summary>HTTP base URL of the FastAPI sidecar.</summary>
    public string BaseUrl { get; set; } = "http://127.0.0.1:8001";

    /// <summary>Per-request timeout of the sidecar REST client.</summary>
    public int HttpTimeoutSeconds { get; set; } = 15;

    /// <summary>First reconnect delay of the <c>/ws/events</c> stream.</summary>
    public int ReconnectInitialDelayMs { get; set; } = 500;

    /// <summary>Upper bound of the exponential reconnect backoff.</summary>
    public int ReconnectMaxDelayMs { get; set; } = 5000;

    /// <summary>
    /// Validates <see cref="BaseUrl"/> as an absolute <c>http</c>/<c>https</c> URI and
    /// guarantees a trailing slash so relative endpoint paths resolve predictably.
    /// </summary>
    /// <exception cref="InvalidOperationException">The configured URL is missing or not http/https.</exception>
    public Uri GetBaseUri()
    {
        if (string.IsNullOrWhiteSpace(BaseUrl))
        {
            throw new InvalidOperationException("Sidecar:BaseUrl must not be empty.");
        }

        if (!Uri.TryCreate(BaseUrl.Trim(), UriKind.Absolute, out Uri? parsed)
            || (parsed.Scheme != Uri.UriSchemeHttp && parsed.Scheme != Uri.UriSchemeHttps))
        {
            throw new InvalidOperationException(
                $"Sidecar:BaseUrl must be an absolute http/https URI (current value: '{BaseUrl}').");
        }

        return EnsureTrailingSlash(parsed);
    }

    /// <summary>WebSocket URI of the sidecar event stream (<c>/ws/events</c>).</summary>
    public Uri GetEventsWebSocketUri() => BuildWebSocketUri("ws/events");

    /// <summary>WebSocket URI of the browser-tab audio ingress (<c>/ws/audio-in</c>).</summary>
    public Uri GetAudioInWebSocketUri() => BuildWebSocketUri("ws/audio-in");

    /// <summary>Clamped reconnect delay, never below 1 ms and never above <see cref="ReconnectMaxDelayMs"/>.</summary>
    public int GetInitialReconnectDelayMs() => Math.Max(1, Math.Min(ReconnectInitialDelayMs, GetMaxReconnectDelayMs()));

    /// <summary>Clamped maximum reconnect delay, never below 1 ms.</summary>
    public int GetMaxReconnectDelayMs() => Math.Max(1, ReconnectMaxDelayMs);

    private Uri BuildWebSocketUri(string relativePath)
    {
        Uri httpUri = GetBaseUri();
        UriBuilder builder = new(httpUri)
        {
            Scheme = httpUri.Scheme == Uri.UriSchemeHttps ? "wss" : "ws",
            Path = httpUri.AbsolutePath.TrimEnd('/') + "/" + relativePath,
        };

        return builder.Uri;
    }

    private static Uri EnsureTrailingSlash(Uri uri)
    {
        if (uri.AbsolutePath.EndsWith("/", StringComparison.Ordinal))
        {
            return uri;
        }

        UriBuilder builder = new(uri) { Path = uri.AbsolutePath + "/" };
        return builder.Uri;
    }
}
