using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Scoped, self-healing WebSocket client for the sidecar event stream
/// (<c>/ws/events</c>). One instance lives per Blazor SignalR circuit and must be
/// disposed with the circuit.
/// </summary>
public interface ISidecarEventStreamClient : IAsyncDisposable
{
    /// <summary>Current connection lifecycle state.</summary>
    SidecarConnectionState State { get; }

    /// <summary>Last successfully deserialized event, if any.</summary>
    SidecarEventDto? LastEvent { get; }

    /// <summary>Most recent telemetry snapshot received over the stream.</summary>
    TelemetrySnapshotDto? LatestTelemetry { get; }

    /// <summary>Raised on the receive loop for every well-formed event.</summary>
    event Action<SidecarEventDto>? EventReceived;

    /// <summary>Raised whenever <see cref="State"/> changes.</summary>
    event Action<SidecarConnectionState>? ConnectionStateChanged;

    /// <summary>
    /// Starts the connect / receive loop. Idempotent: calling it twice keeps a single loop
    /// and returns once the first connection attempt has completed.
    /// </summary>
    Task StartAsync(CancellationToken cancellationToken = default);

    /// <summary>Stops the loop and closes the socket cleanly. Idempotent and never throws on cancellation.</summary>
    Task StopAsync(CancellationToken cancellationToken = default);
}
