namespace V2VInterpreter.Web.Services;

/// <summary>
/// Blazor JS-Interop wrapper around <c>wwwroot/js/tabAudioCapture.js</c>: captures a browser
/// tab through <c>getDisplayMedia</c> + <c>AudioWorklet</c> and streams 16 kHz mono Int16
/// frames straight to the sidecar <c>ws/audio-in</c> endpoint.
/// </summary>
public interface IBrowserTabAudioInterop : IAsyncDisposable
{
    /// <summary><see langword="true"/> while the browser is streaming tab audio to the sidecar.</summary>
    bool IsCapturing { get; }

    /// <summary>Raised when the browser stops sharing (user pressed "Stop sharing" or the track ended).</summary>
    event Action<string>? CaptureStopped;

    /// <summary>Raised when the capture pipeline fails (socket closed, worklet error, ...).</summary>
    event Action<string>? CaptureError;

    /// <summary>Opens the tab picker and starts streaming binary PCM16 frames to <paramref name="audioInWebSocketUri"/>.</summary>
    Task StartCaptureAsync(Uri audioInWebSocketUri, CancellationToken cancellationToken = default);

    /// <summary>Stops the capture loop; idempotent and safe when nothing is being captured.</summary>
    Task StopCaptureAsync(CancellationToken cancellationToken = default);
}
