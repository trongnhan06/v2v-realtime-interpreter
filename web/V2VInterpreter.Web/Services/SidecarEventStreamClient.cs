using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Options;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// <see cref="ClientWebSocket"/> implementation of the sidecar event stream with
/// multi-frame reassembly, resilient JSON parsing and capped exponential reconnect.
/// </summary>
public sealed class SidecarEventStreamClient : ISidecarEventStreamClient
{
    private const int MaxPayloadBytes = 1024 * 1024;
    private const int ReceiveBufferBytes = 8 * 1024;
    private static readonly TimeSpan CloseTimeout = TimeSpan.FromMilliseconds(500);
    private static readonly TimeSpan StopTimeout = TimeSpan.FromSeconds(5);

    private readonly SidecarOptions _options;
    private readonly ILogger<SidecarEventStreamClient> _logger;
    private readonly Func<WebSocket> _webSocketFactory;
    private readonly Func<WebSocket, Uri, CancellationToken, Task> _connectAsync;
    private readonly Func<TimeSpan, CancellationToken, Task> _delayAsync;
    private readonly Uri _eventsUri;
    private readonly object _gate = new();

    private CancellationTokenSource? _cts;
    private Task? _runTask;
    private TaskCompletionSource<bool>? _firstAttempt;
    private WebSocket? _socket;
    private volatile SidecarConnectionState _state = SidecarConnectionState.Disconnected;
    private SidecarEventDto? _lastEvent;
    private TelemetrySnapshotDto? _latestTelemetry;

    public SidecarEventStreamClient(
        IOptions<SidecarOptions> options,
        ILogger<SidecarEventStreamClient> logger)
        : this(
            options,
            logger,
            static () => new ClientWebSocket(),
            static (socket, uri, cancellationToken) => ((ClientWebSocket)socket).ConnectAsync(uri, cancellationToken),
            static (delay, cancellationToken) => Task.Delay(delay, cancellationToken))
    {
    }

    internal SidecarEventStreamClient(
        IOptions<SidecarOptions> options,
        ILogger<SidecarEventStreamClient> logger,
        Func<WebSocket> webSocketFactory,
        Func<WebSocket, Uri, CancellationToken, Task> connectAsync,
        Func<TimeSpan, CancellationToken, Task> delayAsync)
    {
        ArgumentNullException.ThrowIfNull(options);
        ArgumentNullException.ThrowIfNull(logger);
        ArgumentNullException.ThrowIfNull(webSocketFactory);
        ArgumentNullException.ThrowIfNull(connectAsync);
        ArgumentNullException.ThrowIfNull(delayAsync);

        _options = options.Value;
        _logger = logger;
        _webSocketFactory = webSocketFactory;
        _connectAsync = connectAsync;
        _delayAsync = delayAsync;
        _eventsUri = _options.GetEventsWebSocketUri();
    }

    /// <inheritdoc />
    public SidecarConnectionState State => _state;

    /// <inheritdoc />
    public SidecarEventDto? LastEvent => _lastEvent;

    /// <inheritdoc />
    public TelemetrySnapshotDto? LatestTelemetry => _latestTelemetry;

    /// <inheritdoc />
    public event Action<SidecarEventDto>? EventReceived;

    /// <inheritdoc />
    public event Action<SidecarConnectionState>? ConnectionStateChanged;

    /// <inheritdoc />
    public Task StartAsync(CancellationToken cancellationToken = default)
    {
        cancellationToken.ThrowIfCancellationRequested();

        TaskCompletionSource<bool> firstAttempt;
        lock (_gate)
        {
            if (_state == SidecarConnectionState.Disposed)
            {
                throw new ObjectDisposedException(nameof(SidecarEventStreamClient));
            }

            if (_runTask is not null)
            {
                return Task.CompletedTask;
            }

            _cts = new CancellationTokenSource();
            firstAttempt = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            _firstAttempt = firstAttempt;
            CancellationToken token = _cts.Token;
            _runTask = Task.Run(() => RunAsync(token), CancellationToken.None);
        }

        return AwaitFirstAttemptAsync(firstAttempt);
    }

    /// <inheritdoc />
    public async Task StopAsync(CancellationToken cancellationToken = default)
    {
        _ = cancellationToken;

        Task? runTask;
        WebSocket? socket;
        lock (_gate)
        {
            _cts?.Cancel();
            runTask = _runTask;
            socket = _socket;
        }

        if (socket is not null && socket.State == WebSocketState.Open)
        {
            try
            {
                await socket
                    .CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "client stop", CancellationToken.None)
                    .WaitAsync(CloseTimeout, CancellationToken.None)
                    .ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                _logger.LogDebug(ex, "Closing the sidecar event socket did not complete cleanly.");
            }
        }

        if (runTask is not null)
        {
            try
            {
                await runTask.WaitAsync(StopTimeout, CancellationToken.None).ConfigureAwait(false);
            }
            catch (Exception ex) when (ex is OperationCanceledException or TimeoutException)
            {
                _logger.LogDebug(ex, "The sidecar event receive loop stopped with a cancellation.");
            }
        }

        lock (_gate)
        {
            _cts?.Dispose();
            _cts = null;
            _runTask = null;
            _firstAttempt = null;
            _socket = null;
        }

        SetState(SidecarConnectionState.Disconnected);
    }

    /// <inheritdoc />
    public async ValueTask DisposeAsync()
    {
        if (_state == SidecarConnectionState.Disposed)
        {
            return;
        }

        await StopAsync().ConfigureAwait(false);
        SetState(SidecarConnectionState.Disposed);
    }

    private async Task AwaitFirstAttemptAsync(TaskCompletionSource<bool> firstAttempt)
    {
        try
        {
            await firstAttempt.Task.ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "The first sidecar event stream connection attempt did not complete cleanly.");
        }
    }

    private async Task RunAsync(CancellationToken cancellationToken)
    {
        int initialDelayMs = _options.GetInitialReconnectDelayMs();
        int maxDelayMs = _options.GetMaxReconnectDelayMs();
        int delayMs = initialDelayMs;
        bool hasEverConnected = false;

        while (!cancellationToken.IsCancellationRequested)
        {
            SetState(hasEverConnected ? SidecarConnectionState.Reconnecting : SidecarConnectionState.Connecting);

            WebSocket? socket = null;
            try
            {
                socket = _webSocketFactory();
                lock (_gate)
                {
                    _socket = socket;
                }

                await _connectAsync(socket, _eventsUri, cancellationToken).ConfigureAwait(false);

                hasEverConnected = true;
                delayMs = initialDelayMs;
                SetState(SidecarConnectionState.Connected);
                SignalFirstAttempt();

                await ReceiveLoopAsync(socket, cancellationToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
            {
                SignalFirstAttempt();
                break;
            }
            catch (Exception ex)
            {
                SignalFirstAttempt();
                _logger.LogWarning(ex, "Sidecar event stream connection attempt failed; retrying with backoff.");
            }
            finally
            {
                lock (_gate)
                {
                    if (ReferenceEquals(_socket, socket))
                    {
                        _socket = null;
                    }
                }

                socket?.Dispose();
            }

            if (cancellationToken.IsCancellationRequested)
            {
                break;
            }

            SetState(SidecarConnectionState.Reconnecting);

            try
            {
                await _delayAsync(TimeSpan.FromMilliseconds(delayMs), cancellationToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                break;
            }

            delayMs = (int)Math.Min((long)delayMs * 2, maxDelayMs);
        }

        SignalFirstAttempt();
        SetState(SidecarConnectionState.Disconnected);
    }

    private async Task ReceiveLoopAsync(WebSocket socket, CancellationToken cancellationToken)
    {
        byte[] buffer = new byte[ReceiveBufferBytes];
        using MemoryStream assembly = new(MaxPayloadBytes);

        while (!cancellationToken.IsCancellationRequested)
        {
            assembly.SetLength(0);
            WebSocketMessageType messageType = WebSocketMessageType.Text;
            bool oversized = false;

            while (true)
            {
                WebSocketReceiveResult result = await socket
                    .ReceiveAsync(new ArraySegment<byte>(buffer), cancellationToken)
                    .ConfigureAwait(false);

                if (result.MessageType == WebSocketMessageType.Close)
                {
                    await TryCloseOutputAsync(socket, cancellationToken).ConfigureAwait(false);
                    return;
                }

                messageType = result.MessageType;
                if (assembly.Length + result.Count > MaxPayloadBytes)
                {
                    oversized = true;
                }
                else
                {
                    assembly.Write(buffer, 0, result.Count);
                }

                if (result.EndOfMessage)
                {
                    break;
                }
            }

            if (oversized)
            {
                _logger.LogWarning(
                    "Dropped a sidecar event frame larger than {LimitBytes} bytes.",
                    MaxPayloadBytes);
                continue;
            }

            if (messageType != WebSocketMessageType.Text)
            {
                continue;
            }

            string json = Encoding.UTF8.GetString(assembly.GetBuffer(), 0, (int)assembly.Length);
            Dispatch(json);
        }
    }

    private void Dispatch(string json)
    {
        SidecarEventDto? sidecarEvent;
        try
        {
            sidecarEvent = JsonSerializer.Deserialize<SidecarEventDto>(json, SidecarJson.Options);
        }
        catch (JsonException ex)
        {
            _logger.LogWarning(ex, "Ignored a malformed sidecar event payload.");
            return;
        }
        catch (NotSupportedException ex)
        {
            _logger.LogWarning(ex, "Ignored a sidecar event payload with an unsupported shape.");
            return;
        }

        if (sidecarEvent is null)
        {
            _logger.LogWarning("Ignored a sidecar event payload that deserialized to null.");
            return;
        }

        _lastEvent = sidecarEvent;
        if (sidecarEvent.EventType == SidecarEventType.Telemetry && sidecarEvent.Telemetry is not null)
        {
            _latestTelemetry = sidecarEvent.Telemetry;
        }

        Action<SidecarEventDto>? handlers = EventReceived;
        if (handlers is null)
        {
            return;
        }

        foreach (Action<SidecarEventDto> handler in handlers.GetInvocationList())
        {
            try
            {
                handler(sidecarEvent);
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "A sidecar event listener threw and was isolated.");
            }
        }
    }

    private void SetState(SidecarConnectionState newState)
    {
        if (_state == newState)
        {
            return;
        }

        _state = newState;

        Action<SidecarConnectionState>? handlers = ConnectionStateChanged;
        if (handlers is null)
        {
            return;
        }

        foreach (Action<SidecarConnectionState> handler in handlers.GetInvocationList())
        {
            try
            {
                handler(newState);
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "A connection state listener threw and was isolated.");
            }
        }
    }

    private void SignalFirstAttempt()
    {
        TaskCompletionSource<bool>? pending = _firstAttempt;
        if (pending is null)
        {
            return;
        }

        _firstAttempt = null;
        pending.TrySetResult(true);
    }

    private async Task TryCloseOutputAsync(WebSocket socket, CancellationToken cancellationToken)
    {
        if (socket.State is not (WebSocketState.Open or WebSocketState.CloseReceived))
        {
            return;
        }

        try
        {
            await socket
                .CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "server closed", cancellationToken)
                .WaitAsync(CloseTimeout, cancellationToken)
                .ConfigureAwait(false);
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            _logger.LogDebug(ex, "Acknowledging the server close frame did not complete cleanly.");
        }
    }
}
