using System.Net;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Raised when the Python sidecar answers with a non-success HTTP status.
/// Carries the FastAPI <c>{"detail": "..."}</c> message plus the raw body for diagnostics.
/// </summary>
public sealed class SidecarApiException : Exception
{
    public SidecarApiException(HttpStatusCode statusCode, string endpoint, string detail, string rawBody)
        : base($"Sidecar endpoint '{endpoint}' failed with HTTP {(int)statusCode} ({statusCode}): {detail}")
    {
        StatusCode = statusCode;
        Endpoint = endpoint;
        Detail = detail;
        RawBody = rawBody;
    }

    /// <summary>HTTP status code returned by the sidecar.</summary>
    public HttpStatusCode StatusCode { get; }

    /// <summary>Relative endpoint that failed, including any query string.</summary>
    public string Endpoint { get; }

    /// <summary>Human readable detail (FastAPI <c>detail</c> field when present).</summary>
    public string Detail { get; }

    /// <summary>Unmodified response body.</summary>
    public string RawBody { get; }
}
