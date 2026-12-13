using Microsoft.JSInterop;
using Microsoft.Extensions.Logging;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Scoped, circuit-safe wrapper over the vanilla <c>tabAudioCapture.js</c> ES module.
/// Every JS call swallows <see cref="JSDisconnectedException"/> so a closed browser tab
/// can never crash the Blazor circuit during shutdown.
/// </summary>
public sealed class BrowserTabAudioInterop : IBrowserTabAudioInterop
{
    private const string ModulePath = "./js/tabAudioCapture.js";

    private readonly IJSRuntime _js;
    private readonly ILogger<BrowserTabAudioInterop> _logger;

    private IJSObjectReference? _module;
    private DotNetObjectReference<BrowserTabAudioInterop>? _selfReference;
    private bool _disposed;

    public BrowserTabAudioInterop(IJSRuntime js, ILogger<BrowserTabAudioInterop> logger)
    {
        ArgumentNullException.ThrowIfNull(js);
        ArgumentNullException.ThrowIfNull(logger);

        _js = js;
        _logger = logger;
    }

    /// <inheritdoc />
    public bool IsCapturing { get; private set; }

    /// <inheritdoc />
    public event Action<string>? CaptureStopped;

    /// <inheritdoc />
    public event Action<string>? CaptureError;

    /// <inheritdoc />
    public async Task StartCaptureAsync(Uri audioInWebSocketUri, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(audioInWebSocketUri);
        ObjectDisposedException.ThrowIf(_disposed, this);

        _module ??= await _js.InvokeAsync<IJSObjectReference>("import", cancellationToken, ModulePath);
        _selfReference ??= DotNetObjectReference.Create(this);

        await _module.InvokeVoidAsync("startCapture", cancellationToken, audioInWebSocketUri.AbsoluteUri, _selfReference);
        IsCapturing = true;
    }

    /// <inheritdoc />
    public async Task StopCaptureAsync(CancellationToken cancellationToken = default)
    {
        if (_module is null)
        {
            IsCapturing = false;
            return;
        }

        try
        {
            await _module.InvokeVoidAsync("stopCapture", cancellationToken);
        }
        catch (Exception ex) when (IsShutdownException(ex))
        {
            _logger.LogDebug(ex, "Dừng thu âm thanh tab trình duyệt sau khi circuit đã đóng.");
        }
        finally
        {
            IsCapturing = false;
        }
    }

    /// <summary>Invoked from JS when the browser stops sharing the tab.</summary>
    [JSInvokable]
    public void HandleCaptureStopped(string reason)
    {
        IsCapturing = false;
        Raise(CaptureStopped, reason);
    }

    /// <summary>Invoked from JS when the capture pipeline fails.</summary>
    [JSInvokable]
    public void HandleCaptureError(string message)
    {
        IsCapturing = false;
        Raise(CaptureError, message);
    }

    /// <inheritdoc />
    public async ValueTask DisposeAsync()
    {
        if (_disposed)
        {
            return;
        }

        await StopCaptureAsync();
        _disposed = true;

        if (_module is not null)
        {
            try
            {
                await _module.DisposeAsync();
            }
            catch (Exception ex) when (IsShutdownException(ex))
            {
                _logger.LogDebug(ex, "Giải phóng module JS thu âm thanh tab sau khi circuit đã đóng.");
            }
        }

        _selfReference?.Dispose();
        _selfReference = null;
        _module = null;
    }

    private void Raise(Action<string>? handlers, string reason)
    {
        if (handlers is null)
        {
            return;
        }

        foreach (Action<string> handler in handlers.GetInvocationList())
        {
            try
            {
                handler(reason);
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Một listener thu âm thanh tab đã ném lỗi và bị cô lập.");
            }
        }
    }

    private static bool IsShutdownException(Exception exception)
        => exception is JSDisconnectedException or ObjectDisposedException or OperationCanceledException or JSException;
}
