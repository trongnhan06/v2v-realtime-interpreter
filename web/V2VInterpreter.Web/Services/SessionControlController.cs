using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Options;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Circuit-scoped coordinator for the "Phiên &amp; Nguồn âm thanh" panel. Keeps the editable
/// session configuration, the observable session state and every side effect (REST calls,
/// browser tab capture, rollback, barge-in) in one fully unit-testable class.
/// </summary>
public sealed class SessionControlController : IDisposable
{
    private readonly ISidecarApiClient _api;
    private readonly IBrowserTabAudioInterop _tabAudio;
    private readonly SidecarOptions _options;
    private readonly ILogger<SessionControlController> _logger;
    private bool _disposed;

    public SessionControlController(
        ISidecarApiClient api,
        IBrowserTabAudioInterop tabAudio,
        IOptions<SidecarOptions> options,
        ILogger<SessionControlController> logger)
    {
        ArgumentNullException.ThrowIfNull(api);
        ArgumentNullException.ThrowIfNull(tabAudio);
        ArgumentNullException.ThrowIfNull(options);
        ArgumentNullException.ThrowIfNull(logger);

        _api = api;
        _tabAudio = tabAudio;
        _options = options.Value;
        _logger = logger;

        _tabAudio.CaptureStopped += OnCaptureStopped;
        _tabAudio.CaptureError += OnCaptureError;
    }

    /// <summary>Raised after every state mutation so the panel can call <c>InvokeAsync(StateHasChanged)</c>.</summary>
    public event Action? StateChanged;

    // ---------------------------------------------------------------- catalogue

    /// <summary>Available capture-side devices.</summary>
    public IReadOnlyList<AudioDeviceDto> InputDevices { get; private set; } = [];

    /// <summary>Available playback-side devices.</summary>
    public IReadOnlyList<AudioDeviceDto> OutputDevices { get; private set; } = [];

    /// <summary>Audio-producing Windows processes that can be captured with WASAPI loopback.</summary>
    public IReadOnlyList<AudioProcessDto> Processes { get; private set; } = [];

    /// <summary>Curated local CPU TTS voices loaded from <c>GET /api/tts/voices</c>.</summary>
    public IReadOnlyList<TtsVoiceDto> Voices { get; private set; } = [];

    /// <summary>Voices available for the currently selected target language.</summary>
    public IReadOnlyList<TtsVoiceDto> AvailableVoicesForTargetLang => Voices
        .Where(v => v.Available && v.Language == TargetLang)
        .ToList();

    // ---------------------------------------------------------------- editable configuration

    /// <summary>Selected audio source.</summary>
    public AudioSourceMode SourceMode { get; set; } = AudioSourceMode.ProcessLoopback;

    /// <summary>WASAPI loopback target process.</summary>
    public int? TargetProcessPid { get; set; }

    /// <summary>Microphone device id.</summary>
    public int? InputDeviceId { get; set; }

    /// <summary>Headphone output device id; <c>null</c> follows the Windows default output (auto hot-swap).</summary>
    public int? OutputDeviceId { get; set; }

    /// <summary>Spoken language of the meeting.</summary>
    public LanguageCode SourceLang { get; set; } = LanguageCode.Auto;

    private LanguageCode _targetLang = LanguageCode.Vi;

    /// <summary>Language the meeting is translated into.</summary>
    public LanguageCode TargetLang
    {
        get => _targetLang;
        set
        {
            if (_targetLang == value)
            {
                return;
            }

            _targetLang = value;
            EnsureTtsVoiceCompatible();
        }
    }

    /// <summary>Selected local CPU TTS voice id; <see langword="null"/> = Piper default.</summary>
    public string? TtsVoiceId { get; set; }

    /// <summary>Latency / quality trade-off (defaults to stable 2–3 s listening profile).</summary>
    public SpeedMode SpeedMode { get; set; } = SpeedMode.Stable2_3s;

    /// <summary>Duck other applications while the interpreter speaks.</summary>
    public bool AutoDuckingEnabled { get; set; } = true;

    /// <summary>Duck level in the frozen contract range <c>[0.05, 1.0]</c>.</summary>
    public double DuckingLevel { get; set; } = 0.30;

    /// <summary>Adaptive TTS catch-up (1.0x → 1.55x); disabled by default for steady listening.</summary>
    public bool AdaptiveSpeedEnabled { get; set; }

    /// <summary>Locked TTS speed in <c>[0.80, 1.55]</c> used when adaptive speed is disabled.</summary>
    public double TtsSpeed { get; set; } = 1.0;

    /// <summary>CPU active noise suppression for physical microphone capture (0 MB VRAM).</summary>
    public bool NoiseSuppressionEnabled { get; set; } = true;

    /// <summary>Multi-speaker diarization / separation policy (ADR-012 v1.5, default off).</summary>
    public SpeakerSeparationMode SpeakerSeparationMode { get; set; } = SpeakerSeparationMode.Off;

    /// <summary>Speaker id pinned to be prioritized during overlapped speech in focusDominant mode.</summary>
    public string? FocusedSpeakerId { get; set; }

    // ---------------------------------------------------------------- runtime state

    /// <summary>Last known sidecar session state.</summary>
    public SessionState CurrentSessionState { get; private set; } = SessionState.Idle;

    /// <summary>Sidecar session identifier while a session exists.</summary>
    public string? ActiveSessionId { get; private set; }

    /// <summary>True while a REST call is in flight.</summary>
    public bool IsBusy { get; private set; }

    /// <summary>True while device / process catalogues are being loaded.</summary>
    public bool IsLoadingDevices { get; private set; }

    /// <summary>True while the browser is streaming tab audio to the sidecar.</summary>
    public bool IsBrowserTabCapturing => _tabAudio.IsCapturing;

    /// <summary>True once <see cref="InitializeAsync"/> completed successfully.</summary>
    public bool IsInitialized { get; private set; }

    /// <summary>Informational message for the operator (Vietnamese).</summary>
    public string? StatusMessage { get; private set; }

    /// <summary>Actionable error message for the operator (Vietnamese).</summary>
    public string? ErrorMessage { get; private set; }

    /// <summary>Frozen contract violations plus UI-only prerequisites.</summary>
    public IReadOnlyList<string> ValidationErrors
    {
        get
        {
            List<string> errors = [.. BuildConfig().Validate()];

            if (SourceMode == AudioSourceMode.ProcessLoopback && TargetProcessPid is not > 0)
            {
                errors.Add("Chế độ Ứng dụng Windows yêu cầu chọn một ứng dụng đang phát âm thanh.");
            }

            if (SourceMode == AudioSourceMode.Microphone && InputDeviceId is null)
            {
                errors.Add("Chế độ Micro yêu cầu chọn thiết bị thu âm.");
            }

            return errors.AsReadOnly();
        }
    }

    // ---------------------------------------------------------------- operations

    /// <summary>Loads devices, processes and the current session status, then applies sensible defaults.</summary>
    public async Task InitializeAsync(CancellationToken cancellationToken = default)
    {
        IsBusy = true;
        IsLoadingDevices = true;
        RaiseStateChanged();

        try
        {
            Task<AudioDevicesResponse> devicesTask = _api.GetAudioDevicesAsync(cancellationToken);
            Task<AudioProcessesResponse> processesTask = _api.GetAudioProcessesAsync(cancellationToken);
            Task<SessionStatusResponse> statusTask = _api.GetSessionStatusAsync(cancellationToken);
            await Task.WhenAll(devicesTask, processesTask, statusTask).ConfigureAwait(false);

            ApplyDevices(await devicesTask.ConfigureAwait(false), preserveSelection: false);
            ApplyProcesses((await processesTask.ConfigureAwait(false)).Processes, preserveSelection: false);
            ApplyStatus(await statusTask.ConfigureAwait(false));
            await LoadVoicesSafelyAsync(cancellationToken).ConfigureAwait(false);

            IsInitialized = true;
            ErrorMessage = null;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không tải được cấu hình từ AI Engine (127.0.0.1:8001): " + Describe(ex);
            _logger.LogWarning(ex, "Tải cấu hình phiên từ Sidecar thất bại.");
        }
        finally
        {
            IsBusy = false;
            IsLoadingDevices = false;
            RaiseStateChanged();
        }
    }

    /// <summary>Reloads devices and processes, keeping the current selection when it still exists.</summary>
    public async Task RefreshDevicesAndProcessesAsync(CancellationToken cancellationToken = default)
    {
        IsLoadingDevices = true;
        RaiseStateChanged();

        try
        {
            Task<AudioDevicesResponse> devicesTask = _api.GetAudioDevicesAsync(cancellationToken);
            Task<AudioProcessesResponse> processesTask = _api.GetAudioProcessesAsync(cancellationToken);
            await Task.WhenAll(devicesTask, processesTask).ConfigureAwait(false);

            ApplyDevices(await devicesTask.ConfigureAwait(false), preserveSelection: true);
            ApplyProcesses((await processesTask.ConfigureAwait(false)).Processes, preserveSelection: true);
            await LoadVoicesSafelyAsync(cancellationToken).ConfigureAwait(false);

            StatusMessage = "Đã làm mới danh sách thiết bị và ứng dụng.";
            ErrorMessage = null;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không làm mới được danh sách thiết bị: " + Describe(ex);
            _logger.LogWarning(ex, "Làm mới thiết bị từ Sidecar thất bại.");
        }
        finally
        {
            IsLoadingDevices = false;
            RaiseStateChanged();
        }
    }

    /// <summary>Swaps the translation direction, resolving <see cref="LanguageCode.Auto"/> to a valid pair.</summary>
    public void SwapLanguages()
    {
        if (SourceLang != LanguageCode.Auto)
        {
            (SourceLang, TargetLang) = (TargetLang, SourceLang);
        }
        else if (TargetLang == LanguageCode.Vi)
        {
            SourceLang = LanguageCode.Vi;
            TargetLang = LanguageCode.En;
        }
        else
        {
            SourceLang = TargetLang;
            TargetLang = LanguageCode.Vi;
        }

        EnsureTtsVoiceCompatible();
        RaiseStateChanged();
    }

    /// <summary>Starts the interpreter session, wiring browser tab capture when that source is selected.</summary>
    public async Task StartSessionAsync(CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        IReadOnlyList<string> errors = ValidationErrors;
        if (errors.Count > 0)
        {
            ErrorMessage = string.Join(" ", errors);
            RaiseStateChanged();
            return;
        }

        IsBusy = true;
        ErrorMessage = null;
        StatusMessage = "Đang khởi động phiên dịch...";
        RaiseStateChanged();

        try
        {
            SessionStatusResponse status = await _api
                .StartSessionAsync(BuildConfig(), cancellationToken)
                .ConfigureAwait(false);
            ApplyStatus(status);

            if (SourceMode != AudioSourceMode.BrowserTab)
            {
                StatusMessage = "Phiên dịch đang chạy.";
                return;
            }

            try
            {
                await _tabAudio
                    .StartCaptureAsync(_options.GetAudioInWebSocketUri(), cancellationToken)
                    .ConfigureAwait(false);
                StatusMessage = "Đang thu âm thanh từ tab trình duyệt.";
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Thu âm thanh tab trình duyệt thất bại; rollback phiên Sidecar.");
                await RollbackBrowserTabSessionAsync().ConfigureAwait(false);
                ErrorMessage = "Không thu được âm thanh từ tab trình duyệt. Hãy chọn lại tab và tích \"Chia sẻ âm thanh của tab\".";
            }
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không khởi động được phiên dịch: " + Describe(ex);
            _logger.LogWarning(ex, "Bắt đầu phiên dịch thất bại.");
        }
        finally
        {
            IsBusy = false;
            RaiseStateChanged();
        }
    }

    /// <summary>Stops browser tab capture (when active) and then the sidecar session.</summary>
    public async Task StopSessionAsync(CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        IsBusy = true;
        RaiseStateChanged();

        try
        {
            if (_tabAudio.IsCapturing)
            {
                await _tabAudio.StopCaptureAsync(cancellationToken).ConfigureAwait(false);
            }

            SessionStatusResponse status = await _api
                .StopSessionAsync(cancellationToken)
                .ConfigureAwait(false);
            ApplyStatus(status);
            StatusMessage = "Đã dừng phiên dịch.";
            ErrorMessage = null;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không dừng được phiên dịch: " + Describe(ex);
            _logger.LogWarning(ex, "Dừng phiên dịch thất bại.");
        }
        finally
        {
            IsBusy = false;
            RaiseStateChanged();
        }
    }

    /// <summary>PATCHes the configuration of a running session; ignored while the session is idle.</summary>
    public async Task ApplyHotConfigAsync(CancellationToken cancellationToken = default)
    {
        if (CurrentSessionState != SessionState.Running)
        {
            StatusMessage = "Chỉ áp dụng được cấu hình khi phiên đang chạy.";
            RaiseStateChanged();
            return;
        }

        IReadOnlyList<string> errors = ValidationErrors;
        if (errors.Count > 0)
        {
            ErrorMessage = string.Join(" ", errors);
            RaiseStateChanged();
            return;
        }

        IsBusy = true;
        ErrorMessage = null;
        RaiseStateChanged();

        try
        {
            SessionStatusResponse status = await _api
                .UpdateSessionConfigAsync(BuildConfig(), cancellationToken)
                .ConfigureAwait(false);
            ApplyStatus(status);
            StatusMessage = "Đã áp dụng cấu hình mới.";
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không áp dụng được cấu hình: " + Describe(ex);
            _logger.LogWarning(ex, "Áp dụng cấu hình nóng thất bại.");
        }
        finally
        {
            IsBusy = false;
            RaiseStateChanged();
        }
    }

    /// <summary>
    /// 1-click speaker focus: a non-blank id pins that speaker and upgrades the session to
    /// <see cref="SpeakerSeparationMode.FocusDominant"/>; blank clears the pin. Hot-applies while running.
    /// </summary>
    public async Task FocusSpeakerAsync(string? speakerId, CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(speakerId))
        {
            FocusedSpeakerId = null;
        }
        else
        {
            FocusedSpeakerId = speakerId.Trim();
            SpeakerSeparationMode = SpeakerSeparationMode.FocusDominant;
        }

        RaiseStateChanged();

        if (CurrentSessionState == SessionState.Running && !IsBusy)
        {
            await ApplyHotConfigAsync(cancellationToken).ConfigureAwait(false);
        }
    }

    /// <summary>Barge-in: cancels the utterance currently being synthesized.</summary>
    public async Task CancelCurrentUtteranceAsync(CancellationToken cancellationToken = default)
    {
        if (CurrentSessionState != SessionState.Running)
        {
            StatusMessage = "Chưa có phiên nào đang chạy.";
            RaiseStateChanged();
            return;
        }

        try
        {
            await _api.CancelCurrentUtteranceAsync(cancellationToken).ConfigureAwait(false);
            StatusMessage = "Đã ngắt câu đang đọc.";
            ErrorMessage = null;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không ngắt được câu đang đọc: " + Describe(ex);
        }

        RaiseStateChanged();
    }

    /// <summary>Mirrors sidecar stream events into the panel state.</summary>
    public void ApplySidecarEvent(SidecarEventDto sidecarEvent)
    {
        ArgumentNullException.ThrowIfNull(sidecarEvent);

        if (sidecarEvent.EventType != SidecarEventType.Error)
        {
            return;
        }

        CurrentSessionState = SessionState.Error;
        ErrorMessage = string.IsNullOrWhiteSpace(sidecarEvent.ErrorMessage)
            ? "AI Engine báo lỗi trong phiên dịch."
            : sidecarEvent.ErrorMessage;
        RaiseStateChanged();
    }

    /// <summary>Handles the browser "Stop sharing" notification while a session is running.</summary>
    public Task HandleTabCaptureStoppedAsync(string reason) => SyncAfterBrowserTabCaptureEndedAsync(reason, isError: false);

    /// <summary>Handles a capture-side failure reported by the browser.</summary>
    public Task HandleTabCaptureErrorAsync(string message) => SyncAfterBrowserTabCaptureEndedAsync(message, isError: true);

    /// <summary>Builds the frozen <see cref="SessionConfigDto"/> from the current UI selection.</summary>
    public SessionConfigDto BuildConfig() => new()
    {
        SourceMode = SourceMode,
        TargetProcessPid = TargetProcessPid,
        InputDeviceId = InputDeviceId,
        OutputDeviceId = OutputDeviceId,
        SourceLang = SourceLang,
        TargetLang = TargetLang,
        SpeedMode = SpeedMode,
        AutoDuckingEnabled = AutoDuckingEnabled,
        DuckingLevel = DuckingLevel,
        AdaptiveSpeedEnabled = AdaptiveSpeedEnabled,
        TtsVoiceId = TtsVoiceId,
        TtsSpeed = TtsSpeed,
        NoiseSuppressionEnabled = NoiseSuppressionEnabled,
        SpeakerSeparationMode = SpeakerSeparationMode,
        FocusedSpeakerId = SpeakerSeparationMode == SpeakerSeparationMode.FocusDominant
            ? FocusedSpeakerId
            : null,
    };

    /// <inheritdoc />
    public void Dispose()
    {
        if (_disposed)
        {
            return;
        }

        _disposed = true;
        _tabAudio.CaptureStopped -= OnCaptureStopped;
        _tabAudio.CaptureError -= OnCaptureError;
    }

    private void OnCaptureStopped(string reason) => _ = HandleTabCaptureStoppedAsync(reason);

    private void OnCaptureError(string message) => _ = HandleTabCaptureErrorAsync(message);

    private async Task SyncAfterBrowserTabCaptureEndedAsync(string reason, bool isError)
    {
        bool sessionRunning = SourceMode == AudioSourceMode.BrowserTab
            && CurrentSessionState is SessionState.Running or SessionState.Starting;

        if (!sessionRunning)
        {
            if (isError)
            {
                ErrorMessage = "Mất kết nối âm thanh từ tab trình duyệt (" + reason + ").";
                RaiseStateChanged();
            }

            return;
        }

        try
        {
            SessionStatusResponse status = await _api
                .StopSessionAsync(CancellationToken.None)
                .ConfigureAwait(false);
            ApplyStatus(status);
            StatusMessage = isError
                ? "Tab trình duyệt gặp lỗi âm thanh — phiên dịch đã dừng theo."
                : "Tab đã ngừng chia sẻ — phiên dịch đã dừng theo.";
            ErrorMessage = null;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Tab đã ngừng chia sẻ nhưng chưa dừng được phiên Sidecar: " + Describe(ex);
            _logger.LogWarning(ex, "Đồng bộ dừng phiên sau khi tab ngừng chia sẻ thất bại.");
        }

        RaiseStateChanged();
    }

    private async Task RollbackBrowserTabSessionAsync()
    {
        CurrentSessionState = SessionState.Idle;
        ActiveSessionId = null;

        try
        {
            await _api.StopSessionAsync(CancellationToken.None).ConfigureAwait(false);
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            _logger.LogWarning(ex, "Rollback dừng phiên sau lỗi thu âm thanh tab thất bại.");
        }
    }

    private void ApplyDevices(AudioDevicesResponse response, bool preserveSelection)
    {
        InputDevices = response.Inputs;
        OutputDevices = response.Outputs;

        if (!preserveSelection || InputDeviceId is null || !InputDevices.Any(device => device.Id == InputDeviceId))
        {
            InputDeviceId = InputDevices.FirstOrDefault(device => device.IsDefault)?.Id
                ?? InputDevices.FirstOrDefault()?.Id;
        }

        // Playback always follows the Windows default output (OutputDeviceId = null) unless the
        // operator explicitly pinned a headset. A pin is only kept while that device is still
        // present; unplugging it falls back to the Windows default so playback never goes silent.
        if (preserveSelection && OutputDeviceId is not null)
        {
            if (!OutputDevices.Any(device => device.Id == OutputDeviceId))
            {
                OutputDeviceId = null;
            }
        }
        else
        {
            OutputDeviceId = null;
        }
    }

    private void ApplyProcesses(IReadOnlyList<AudioProcessDto> processes, bool preserveSelection)
    {
        Processes = processes;

        if (!preserveSelection || TargetProcessPid is null || !Processes.Any(process => process.Pid == TargetProcessPid))
        {
            TargetProcessPid = Processes.FirstOrDefault(process => process.IsAudioActive)?.Pid
                ?? Processes.FirstOrDefault()?.Pid;
        }
    }

    private void ApplyStatus(SessionStatusResponse status)
    {
        ArgumentNullException.ThrowIfNull(status);

        CurrentSessionState = status.State;
        ActiveSessionId = status.SessionId;

        if (status.State != SessionState.Running)
        {
            return;
        }

        SessionConfigDto config = status.Config;
        SourceMode = config.SourceMode;
        TargetProcessPid = config.TargetProcessPid ?? TargetProcessPid;
        InputDeviceId = config.InputDeviceId ?? InputDeviceId;
        OutputDeviceId = config.OutputDeviceId ?? OutputDeviceId;
        SourceLang = config.SourceLang;
        TargetLang = config.TargetLang;
        SpeedMode = config.SpeedMode;
        AutoDuckingEnabled = config.AutoDuckingEnabled;
        DuckingLevel = config.DuckingLevel;
        AdaptiveSpeedEnabled = config.AdaptiveSpeedEnabled;
        TtsVoiceId = config.TtsVoiceId;
        TtsSpeed = config.TtsSpeed ?? 1.0;
        NoiseSuppressionEnabled = config.NoiseSuppressionEnabled ?? NoiseSuppressionEnabled;
        SpeakerSeparationMode = config.SpeakerSeparationMode ?? SpeakerSeparationMode.Off;
        FocusedSpeakerId = config.FocusedSpeakerId;
    }

    private async Task LoadVoicesSafelyAsync(CancellationToken cancellationToken)
    {
        try
        {
            TtsVoicesResponse response = await _api.GetTtsVoicesAsync(cancellationToken).ConfigureAwait(false);
            Voices = response.Voices ?? [];
            EnsureTtsVoiceCompatible();
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Không tải được danh sách giọng đọc TTS; dùng giọng Piper mặc định.");
        }
    }

    private void EnsureTtsVoiceCompatible()
    {
        if (TtsVoiceId is not null
            && !AvailableVoicesForTargetLang.Any(voice =>
                string.Equals(voice.Id, TtsVoiceId, StringComparison.Ordinal)))
        {
            TtsVoiceId = null;
        }
    }

    private void RaiseStateChanged()
    {
        Action? handlers = StateChanged;
        if (handlers is null)
        {
            return;
        }

        foreach (Action handler in handlers.GetInvocationList())
        {
            try
            {
                handler();
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Một listener của bảng điều khiển phiên đã ném lỗi và bị cô lập.");
            }
        }
    }

    private static bool IsSidecarFailure(Exception exception)
        => exception is HttpRequestException
            or SidecarApiException
            or TaskCanceledException
            or OperationCanceledException;

    private static string Describe(Exception exception)
        => exception is SidecarApiException apiError ? apiError.Detail : exception.Message;
}
