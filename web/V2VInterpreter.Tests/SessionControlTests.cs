using System.Diagnostics;
using System.Globalization;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Options;
using Microsoft.JSInterop;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Options;
using V2VInterpreter.Web.Services;
using Xunit;

namespace V2VInterpreter.Tests;

/// <summary>
/// Deterministic tests for the session control panel: <see cref="SessionControlController"/>
/// orchestration (start / rollback / hot config / barge-in), the <see cref="BrowserTabAudioInterop"/>
/// JS bridge and the two vanilla audio assets. No sidecar, browser or audio device is required.
/// </summary>
public sealed class SessionControlTests
{
    private static readonly DateTimeOffset FixedTimestamp =
        DateTimeOffset.Parse("2026-12-13T15:40:00+07:00", CultureInfo.InvariantCulture);

    // ---------------------------------------------------------------- initialisation

    [Fact]
    public async Task InitializeAsync_LoadsCataloguesAndPicksDefaults()
    {
        Harness harness = new();

        await harness.Controller.InitializeAsync();

        Assert.Contains("devices", harness.Timeline);
        Assert.Contains("processes", harness.Timeline);
        Assert.Contains("status", harness.Timeline);
        Assert.Equal(7, harness.Controller.InputDeviceId);
        Assert.Null(harness.Controller.OutputDeviceId);
        Assert.Equal(111, harness.Controller.TargetProcessPid);
        Assert.True(harness.Controller.IsInitialized);
        Assert.Null(harness.Controller.ErrorMessage);
        Assert.Equal(SessionState.Idle, harness.Controller.CurrentSessionState);
        Assert.Equal(SpeedMode.Stable2_3s, harness.Controller.SpeedMode);
        Assert.False(harness.Controller.AdaptiveSpeedEnabled);
        Assert.Equal(1.0, harness.Controller.TtsSpeed);
        Assert.True(harness.Controller.NoiseSuppressionEnabled);
    }

    [Fact]
    public async Task InitializeAsync_DefaultsOutputToWindowsSystemDefault()
    {
        Harness harness = new();

        await harness.Controller.InitializeAsync();

        Assert.Null(harness.Controller.OutputDeviceId);
        Assert.Null(harness.Controller.BuildConfig().OutputDeviceId);
        Assert.Equal(3, harness.Controller.OutputDevices[0].Id);
    }

    [Fact]
    public async Task RefreshDevices_KeepsPinnedOutputWhileDeviceStillPresent()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.OutputDeviceId = 3;

        await harness.Controller.RefreshDevicesAndProcessesAsync();

        Assert.Equal(3, harness.Controller.OutputDeviceId);
    }

    [Fact]
    public async Task RefreshDevices_UnpluggedPinnedOutput_FallsBackToWindowsDefault()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.OutputDeviceId = 3;
        harness.Api.Devices = new AudioDevicesResponse
        {
            Inputs = harness.Api.Devices.Inputs,
            Outputs = [],
        };

        await harness.Controller.RefreshDevicesAndProcessesAsync();

        Assert.Null(harness.Controller.OutputDeviceId);
        Assert.Null(harness.Controller.BuildConfig().OutputDeviceId);
    }

    [Fact]
    public async Task InitializeAsync_WhenSidecarRunning_SyncsLiveConfiguration()
    {
        Harness harness = new();
        SessionConfigDto live = BuildConfig(
            sourceMode: AudioSourceMode.Microphone,
            source: LanguageCode.En,
            target: LanguageCode.Zh);
        live = live with
        {
            SpeedMode = SpeedMode.Balanced,
            DuckingLevel = 0.6,
            AutoDuckingEnabled = false,
            AdaptiveSpeedEnabled = false,
            InputDeviceId = 5,
        };
        harness.Api.Status = RunningStatus(live);

        await harness.Controller.InitializeAsync();

        Assert.Equal(SessionState.Running, harness.Controller.CurrentSessionState);
        Assert.Equal("sess-running", harness.Controller.ActiveSessionId);
        Assert.Equal(AudioSourceMode.Microphone, harness.Controller.SourceMode);
        Assert.Equal(LanguageCode.En, harness.Controller.SourceLang);
        Assert.Equal(LanguageCode.Zh, harness.Controller.TargetLang);
        Assert.Equal(SpeedMode.Balanced, harness.Controller.SpeedMode);
        Assert.Equal(0.6, harness.Controller.DuckingLevel);
        Assert.False(harness.Controller.AutoDuckingEnabled);
        Assert.Equal(5, harness.Controller.InputDeviceId);
    }

    [Fact]
    public async Task InitializeAsync_LoadsVoicesAndFiltersByTargetLangAvailability()
    {
        Harness harness = new();
        harness.Api.Voices = SampleVoices();

        await harness.Controller.InitializeAsync();

        Assert.Contains("voices", harness.Timeline);
        Assert.Equal(4, harness.Controller.Voices.Count);
        Assert.Equal(
            ["vi_piper_fast", "vi_vieneu_xuantien"],
            harness.Controller.AvailableVoicesForTargetLang.Select(voice => voice.Id));
        await harness.Controller.RefreshDevicesAndProcessesAsync();
        Assert.Equal(2, harness.Api.GetTtsVoicesCalls);
    }

    [Fact]
    public async Task TargetLangChangeAndSwapLanguages_ResetIncompatibleVoiceId()
    {
        Harness harness = new();
        harness.Api.Voices = SampleVoices();
        await harness.Controller.InitializeAsync();

        harness.Controller.TtsVoiceId = "vi_vieneu_xuantien";
        Assert.Equal("vi_vieneu_xuantien", harness.Controller.BuildConfig().TtsVoiceId);

        harness.Controller.TargetLang = LanguageCode.En;
        Assert.Null(harness.Controller.TtsVoiceId);

        harness.Controller.TtsVoiceId = "en_kokoro_heart";
        harness.Controller.TargetLang = LanguageCode.Vi;
        Assert.Null(harness.Controller.TtsVoiceId);

        harness.Controller.SourceLang = LanguageCode.En;
        harness.Controller.TtsVoiceId = "vi_piper_fast";
        harness.Controller.SwapLanguages();
        Assert.Equal(LanguageCode.En, harness.Controller.TargetLang);
        Assert.Null(harness.Controller.TtsVoiceId);
    }

    [Fact]
    public async Task VoiceSelection_FlowsIntoStartHotPatchAndRestoresFromStatus()
    {
        Harness harness = new();
        harness.Api.Voices = SampleVoices();
        await harness.Controller.InitializeAsync();
        harness.Controller.TargetLang = LanguageCode.Vi;
        harness.Controller.TtsVoiceId = "vi_vieneu_xuantien";

        await harness.Controller.StartSessionAsync();
        Assert.Equal("vi_vieneu_xuantien", harness.Api.LastStartConfig!.TtsVoiceId);

        harness.Controller.TtsVoiceId = "vi_vieneu_adam";
        harness.Controller.TtsSpeed = 0.85;
        harness.Controller.NoiseSuppressionEnabled = false;
        await harness.Controller.ApplyHotConfigAsync();
        Assert.Equal("vi_vieneu_adam", harness.Api.LastPatchedConfig!.TtsVoiceId);
        Assert.Equal(0.85, harness.Api.LastPatchedConfig!.TtsSpeed);
        Assert.False(harness.Api.LastPatchedConfig!.NoiseSuppressionEnabled);

        SessionConfigDto live = BuildConfig(source: LanguageCode.En, target: LanguageCode.Vi) with
        {
            SpeedMode = SpeedMode.Stable2_3s,
            AdaptiveSpeedEnabled = false,
            TtsVoiceId = "vi_piper_fast",
            TtsSpeed = 0.90,
            NoiseSuppressionEnabled = true,
        };
        harness.Api.Status = RunningStatus(live);
        await harness.Controller.InitializeAsync();
        Assert.Equal(SpeedMode.Stable2_3s, harness.Controller.SpeedMode);
        Assert.False(harness.Controller.AdaptiveSpeedEnabled);
        Assert.Equal("vi_piper_fast", harness.Controller.TtsVoiceId);
        Assert.Equal(0.90, harness.Controller.TtsSpeed);
        Assert.True(harness.Controller.NoiseSuppressionEnabled);
        Assert.Equal("vi_piper_fast", harness.Controller.BuildConfig().TtsVoiceId);
        Assert.Equal(0.90, harness.Controller.BuildConfig().TtsSpeed);
        Assert.True(harness.Controller.BuildConfig().NoiseSuppressionEnabled);
    }

    [Fact]
    public async Task InitializeAsync_WhenVoicesEndpointFails_GracefullyKeepsDefaults()
    {
        Harness harness = new();
        harness.Api.VoicesFailure = new HttpRequestException("voices unavailable");

        await harness.Controller.InitializeAsync();

        Assert.True(harness.Controller.IsInitialized);
        Assert.Empty(harness.Controller.Voices);
        Assert.Null(harness.Controller.ErrorMessage);
        Assert.Null(harness.Controller.TtsVoiceId);
    }

    // ---------------------------------------------------------------- validation

    [Fact]
    public void ValidationErrors_FlagIdenticalLanguagePair()
    {
        Harness harness = new();
        harness.Controller.SourceLang = LanguageCode.Vi;
        harness.Controller.TargetLang = LanguageCode.Vi;

        Assert.Contains(
            harness.Controller.ValidationErrors,
            error => error.Contains("sourceLang", StringComparison.Ordinal));
    }

    [Fact]
    public void ValidationErrors_FlagDuckingLevelOutsideContractRange()
    {
        Harness harness = new();
        harness.Controller.DuckingLevel = 0.01;

        Assert.Contains(
            harness.Controller.ValidationErrors,
            error => error.Contains("duckingLevel", StringComparison.Ordinal));
    }

    [Fact]
    public void ValidationErrors_RequireProcessForLoopbackMode()
    {
        Harness harness = new();
        harness.Controller.SourceMode = AudioSourceMode.ProcessLoopback;
        harness.Controller.TargetProcessPid = null;

        Assert.Contains(
            harness.Controller.ValidationErrors,
            error => error.Contains("Ứng dụng Windows", StringComparison.Ordinal));
    }

    [Fact]
    public async Task StartSessionAsync_WithInvalidConfiguration_NeverCallsSidecar()
    {
        Harness harness = new();
        harness.Controller.SourceLang = LanguageCode.Vi;
        harness.Controller.TargetLang = LanguageCode.Vi;

        await harness.Controller.StartSessionAsync();

        Assert.DoesNotContain("start", harness.Timeline);
        Assert.NotNull(harness.Controller.ErrorMessage);
        Assert.Equal(SessionState.Idle, harness.Controller.CurrentSessionState);
    }

    // ---------------------------------------------------------------- start / stop

    [Fact]
    public async Task StartSessionAsync_NonBrowserModes_OnlyCallTheSidecar()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();

        await harness.Controller.StartSessionAsync();
        Assert.Equal(0, harness.TabAudio.StartCalls);
        Assert.Equal(AudioSourceMode.ProcessLoopback, harness.Api.LastStartConfig!.SourceMode);

        harness.Timeline.Clear();
        harness.Api.StartResponse = null;
        harness.Controller.SourceMode = AudioSourceMode.Microphone;
        harness.Controller.InputDeviceId = 7;

        await harness.Controller.StartSessionAsync();

        Assert.Equal(0, harness.TabAudio.StartCalls);
        Assert.Equal(0, harness.TabAudio.StopCalls);
        Assert.Contains("start", harness.Timeline);
        Assert.Equal(AudioSourceMode.Microphone, harness.Api.LastStartConfig.SourceMode);
    }

    [Fact]
    public async Task StartSessionAsync_BrowserTab_StartsSidecarBeforeCapture_WithAudioInUri()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.SourceMode = AudioSourceMode.BrowserTab;
        harness.Timeline.Clear();

        await harness.Controller.StartSessionAsync();

        Assert.Equal(["start", "capture-start"], harness.Timeline);
        Assert.Equal(new Uri("ws://127.0.0.1:8001/ws/audio-in"), harness.TabAudio.StartedUri);
        Assert.Equal(SessionState.Running, harness.Controller.CurrentSessionState);
        Assert.True(harness.Controller.IsBrowserTabCapturing);
    }

    [Fact]
    public async Task StartSessionAsync_BrowserTab_CaptureFailure_RollsBackToIdle()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.SourceMode = AudioSourceMode.BrowserTab;
        harness.TabAudio.StartFailure = new InvalidOperationException("NO_AUDIO_TRACK");
        harness.Timeline.Clear();

        await harness.Controller.StartSessionAsync();

        Assert.Equal(["start", "capture-start", "stop"], harness.Timeline);
        Assert.Equal(SessionState.Idle, harness.Controller.CurrentSessionState);
        Assert.Null(harness.Controller.ActiveSessionId);
        Assert.Contains("Chia sẻ âm thanh", harness.Controller.ErrorMessage!, StringComparison.Ordinal);
        Assert.False(harness.Controller.IsBrowserTabCapturing);
    }

    [Fact]
    public async Task StopSessionAsync_WhileCapturing_StopsCaptureBeforeSidecar()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.SourceMode = AudioSourceMode.BrowserTab;
        await harness.Controller.StartSessionAsync();
        harness.Timeline.Clear();

        await harness.Controller.StopSessionAsync();

        Assert.Equal(["capture-stop", "stop"], harness.Timeline);
        Assert.Equal(SessionState.Idle, harness.Controller.CurrentSessionState);
        Assert.False(harness.Controller.IsBrowserTabCapturing);
    }

    [Fact]
    public async Task StopSessionAsync_WithoutCapture_OnlyCallsSidecar()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();

        await harness.Controller.StopSessionAsync();

        Assert.Equal(["stop"], harness.Timeline);
        Assert.Equal(0, harness.TabAudio.StopCalls);
    }

    // ---------------------------------------------------------------- capture lifecycle sync

    [Fact]
    public async Task CaptureStopped_WhileRunning_StopsTheSidecarSession()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.SourceMode = AudioSourceMode.BrowserTab;
        await harness.Controller.StartSessionAsync();
        harness.Timeline.Clear();

        harness.TabAudio.RaiseCaptureStopped("STOP_SHARING");
        await WaitUntilAsync(() => harness.Timeline.Contains("stop"));

        Assert.Equal(SessionState.Idle, harness.Controller.CurrentSessionState);
        Assert.Contains("ngừng chia sẻ", harness.Controller.StatusMessage!, StringComparison.Ordinal);
    }

    [Fact]
    public async Task CaptureError_WhileIdle_SetsMessageWithoutStoppingAnything()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();

        harness.TabAudio.RaiseCaptureError("WEBSOCKET_CLOSED");
        await WaitUntilAsync(() => harness.Controller.ErrorMessage is not null);

        Assert.DoesNotContain("stop", harness.Timeline);
        Assert.Equal(SessionState.Idle, harness.Controller.CurrentSessionState);
        Assert.Contains("WEBSOCKET_CLOSED", harness.Controller.ErrorMessage!, StringComparison.Ordinal);
    }

    // ---------------------------------------------------------------- hot config & barge-in

    [Fact]
    public async Task ApplyHotConfig_OnlyPatchesWhileSessionIsRunning()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();

        await harness.Controller.ApplyHotConfigAsync();
        Assert.DoesNotContain("patch", harness.Timeline);

        harness.Api.Status = RunningStatus(BuildConfig(source: LanguageCode.En, target: LanguageCode.Zh));
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();
        harness.Controller.TargetLang = LanguageCode.En;
        harness.Controller.SourceLang = LanguageCode.Zh;

        await harness.Controller.ApplyHotConfigAsync();

        Assert.Contains("patch", harness.Timeline);
        Assert.Equal(LanguageCode.Zh, harness.Api.LastPatchedConfig!.SourceLang);
        Assert.Equal(LanguageCode.En, harness.Api.LastPatchedConfig.TargetLang);
    }

    [Fact]
    public async Task CancelCurrentUtterance_RequiresRunningSession()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();

        await harness.Controller.CancelCurrentUtteranceAsync();
        Assert.DoesNotContain("cancel", harness.Timeline);

        harness.Api.Status = RunningStatus(BuildConfig());
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();

        await harness.Controller.CancelCurrentUtteranceAsync();

        Assert.Equal(["cancel"], harness.Timeline);
        Assert.Contains("ngắt câu", harness.Controller.StatusMessage!, StringComparison.Ordinal);
    }

    // ---------------------------------------------------------------- helpers & events

    [Fact]
    public void SwapLanguages_SwapsAnExplicitPair()
    {
        Harness harness = new();
        harness.Controller.SourceLang = LanguageCode.En;
        harness.Controller.TargetLang = LanguageCode.Vi;

        harness.Controller.SwapLanguages();

        Assert.Equal(LanguageCode.Vi, harness.Controller.SourceLang);
        Assert.Equal(LanguageCode.En, harness.Controller.TargetLang);
    }

    [Fact]
    public void SwapLanguages_ResolvesAutoSourceToAValidPair()
    {
        Harness harness = new();
        harness.Controller.SourceLang = LanguageCode.Auto;
        harness.Controller.TargetLang = LanguageCode.Vi;

        harness.Controller.SwapLanguages();
        Assert.Equal(LanguageCode.Vi, harness.Controller.SourceLang);
        Assert.Equal(LanguageCode.En, harness.Controller.TargetLang);

        harness.Controller.SourceLang = LanguageCode.Auto;
        harness.Controller.TargetLang = LanguageCode.En;

        harness.Controller.SwapLanguages();
        Assert.Equal(LanguageCode.En, harness.Controller.SourceLang);
        Assert.Equal(LanguageCode.Vi, harness.Controller.TargetLang);
    }

    [Fact]
    public void ApplySidecarEvent_ErrorEvent_SetsErrorStateAndMessage()
    {
        Harness harness = new();

        harness.Controller.ApplySidecarEvent(new SidecarEventDto
        {
            EventType = SidecarEventType.Error,
            Timestamp = FixedTimestamp,
            Sequence = 21,
            ErrorMessage = "MT server unreachable",
        });

        Assert.Equal(SessionState.Error, harness.Controller.CurrentSessionState);
        Assert.Equal("MT server unreachable", harness.Controller.ErrorMessage);
    }

    // ---------------------------------------------------------------- JS bridge

    [Fact]
    public async Task Interop_StartAndStop_UseTheVanillaModule()
    {
        FakeJsRuntime jsRuntime = new();
        await using BrowserTabAudioInterop interop = new(jsRuntime, NullLogger<BrowserTabAudioInterop>.Instance);
        FakeJsObjectReference module = (FakeJsObjectReference)jsRuntime.Module;

        await interop.StartCaptureAsync(new Uri("ws://127.0.0.1:8001/ws/audio-in"));

        Assert.Equal(["import"], jsRuntime.Identifiers);
        Assert.Equal("startCapture", module.Calls[0].Identifier);
        Assert.Equal("ws://127.0.0.1:8001/ws/audio-in", module.Calls[0].Args![0]);
        Assert.True(interop.IsCapturing);

        await interop.StopCaptureAsync();

        Assert.Equal("stopCapture", module.Calls[1].Identifier);
        Assert.False(interop.IsCapturing);
    }

    [Fact]
    public async Task Interop_JsInvokableCallbacks_RaiseEventsAndResetCaptureFlag()
    {
        FakeJsRuntime jsRuntime = new();
        await using BrowserTabAudioInterop interop = new(jsRuntime, NullLogger<BrowserTabAudioInterop>.Instance);
        string? stoppedReason = null;
        string? errorMessage = null;
        interop.CaptureStopped += reason => stoppedReason = reason;
        interop.CaptureError += message => errorMessage = message;

        await interop.StartCaptureAsync(new Uri("ws://127.0.0.1:8001/ws/audio-in"));
        interop.HandleCaptureStopped("STOP_SHARING");
        Assert.False(interop.IsCapturing);
        Assert.Equal("STOP_SHARING", stoppedReason);

        await interop.StartCaptureAsync(new Uri("ws://127.0.0.1:8001/ws/audio-in"));
        interop.HandleCaptureError("WEBSOCKET_CLOSED");
        Assert.False(interop.IsCapturing);
        Assert.Equal("WEBSOCKET_CLOSED", errorMessage);
    }

    [Fact]
    public async Task Interop_DisposeAsync_SwallowsJsDisconnectedException()
    {
        FakeJsRuntime jsRuntime = new();
        FakeJsObjectReference module = (FakeJsObjectReference)jsRuntime.Module;
        module.StopFailure = new JSDisconnectedException("circuit already gone");
        BrowserTabAudioInterop interop = new(jsRuntime, NullLogger<BrowserTabAudioInterop>.Instance);

        await interop.StartCaptureAsync(new Uri("ws://127.0.0.1:8001/ws/audio-in"));
        await interop.DisposeAsync().AsTask().WaitAsync(TimeSpan.FromSeconds(5));

        Assert.True(module.Disposed);
        Assert.False(interop.IsCapturing);
    }

    // ---------------------------------------------------------------- audio assets contract

    [Fact]
    public async Task AudioAssets_MatchTheAudioInContract()
    {
        string jsDirectory = Path.GetFullPath(Path.Combine(
            AppContext.BaseDirectory,
            "..",
            "..",
            "..",
            "..",
            "V2VInterpreter.Web",
            "wwwroot",
            "js"));
        string workletPath = Path.Combine(jsDirectory, "pcm16WorkletProcessor.js");
        string capturePath = Path.Combine(jsDirectory, "tabAudioCapture.js");

        Assert.True(File.Exists(workletPath), "pcm16WorkletProcessor.js phải tồn tại.");
        Assert.True(File.Exists(capturePath), "tabAudioCapture.js phải tồn tại.");

        string worklet = await File.ReadAllTextAsync(workletPath);
        string capture = await File.ReadAllTextAsync(capturePath);

        Assert.Contains("class Pcm16ResampleProcessor extends AudioWorkletProcessor", worklet, StringComparison.Ordinal);
        Assert.Contains("pcm16-16k-processor", worklet, StringComparison.Ordinal);
        Assert.Contains("16000", worklet, StringComparison.Ordinal);
        Assert.Contains("Int16Array(FRAME_SAMPLES)", worklet, StringComparison.Ordinal);
        Assert.Contains("postMessage", worklet, StringComparison.Ordinal);

        Assert.Contains("getDisplayMedia", capture, StringComparison.Ordinal);
        Assert.Contains("AudioWorkletNode", capture, StringComparison.Ordinal);
        Assert.Contains("binaryType", capture, StringComparison.Ordinal);
        Assert.Contains("export async function startCapture", capture, StringComparison.Ordinal);
        Assert.Contains("export async function stopCapture", capture, StringComparison.Ordinal);

        Assert.DoesNotContain("https://", worklet, StringComparison.Ordinal);
        Assert.DoesNotContain("https://", capture, StringComparison.Ordinal);
        Assert.DoesNotContain("import(", capture, StringComparison.Ordinal);
    }

    [Fact]
    public async Task TranscriptScrollAsset_IsCompactVanillaModuleForFlowingParagraphs()
    {
        string jsDirectory = Path.GetFullPath(Path.Combine(
            AppContext.BaseDirectory,
            "..",
            "..",
            "..",
            "..",
            "V2VInterpreter.Web",
            "wwwroot",
            "js"));
        string scrollPath = Path.Combine(jsDirectory, "transcriptScroll.js");

        Assert.True(File.Exists(scrollPath), "transcriptScroll.js phải tồn tại.");
        string script = await File.ReadAllTextAsync(scrollPath);

        Assert.True(script.Split('\n').Length <= 40, "transcriptScroll.js phải gọn (<= 40 dòng).");
        Assert.Contains("export function attach", script, StringComparison.Ordinal);
        Assert.Contains("export function scrollIfPinned", script, StringComparison.Ordinal);
        Assert.Contains("export function scrollToBottom", script, StringComparison.Ordinal);
        Assert.Contains("export function detach", script, StringComparison.Ordinal);
        Assert.Contains("behavior: \"smooth\"", script, StringComparison.Ordinal);
        Assert.DoesNotContain("https://", script, StringComparison.Ordinal);
        Assert.DoesNotContain("import(", script, StringComparison.Ordinal);
    }

    // ---------------------------------------------------------------- v1.7 multi-speaker & world languages

    [Fact]
    public void BuildConfig_SpeakerSeparationDefaultsOffAndOnlySendsFocusedIdWhenFocusDominant()
    {
        Harness harness = new();
        Assert.Equal(SpeakerSeparationMode.Off, harness.Controller.SpeakerSeparationMode);
        Assert.Null(harness.Controller.FocusedSpeakerId);
        SessionConfigDto defaultConfig = harness.Controller.BuildConfig();
        Assert.Equal(SpeakerSeparationMode.Off, defaultConfig.SpeakerSeparationMode);
        Assert.Null(defaultConfig.FocusedSpeakerId);

        harness.Controller.SpeakerSeparationMode = SpeakerSeparationMode.Diarize;
        harness.Controller.FocusedSpeakerId = "spk-1";
        SessionConfigDto diarizeConfig = harness.Controller.BuildConfig();
        Assert.Equal(SpeakerSeparationMode.Diarize, diarizeConfig.SpeakerSeparationMode);
        Assert.Null(diarizeConfig.FocusedSpeakerId);

        harness.Controller.SpeakerSeparationMode = SpeakerSeparationMode.FocusDominant;
        SessionConfigDto focusConfig = harness.Controller.BuildConfig();
        Assert.Equal(SpeakerSeparationMode.FocusDominant, focusConfig.SpeakerSeparationMode);
        Assert.Equal("spk-1", focusConfig.FocusedSpeakerId);
    }

    [Fact]
    public async Task InitializeAsync_WhenRunning_MirrorsSpeakerSeparationConfigAndDefaultsNullToOff()
    {
        Harness harness = new();
        SessionConfigDto live = BuildConfig() with
        {
            SpeakerSeparationMode = SpeakerSeparationMode.FocusDominant,
            FocusedSpeakerId = "spk-2",
        };
        harness.Api.Status = RunningStatus(live);

        await harness.Controller.InitializeAsync();

        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Controller.SpeakerSeparationMode);
        Assert.Equal("spk-2", harness.Controller.FocusedSpeakerId);
        Assert.Equal("spk-2", harness.Controller.BuildConfig().FocusedSpeakerId);

        Harness legacy = new();
        legacy.Api.Status = RunningStatus(BuildConfig());
        await legacy.Controller.InitializeAsync();
        Assert.Equal(SpeakerSeparationMode.Off, legacy.Controller.SpeakerSeparationMode);
        Assert.Null(legacy.Controller.FocusedSpeakerId);
    }

    [Fact]
    public async Task FocusSpeakerAsync_WhileRunning_PinsSpeakerUpgradesModeAndHotPatches()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Api.Status = RunningStatus(BuildConfig());
        await harness.Controller.InitializeAsync();
        harness.Controller.SpeakerSeparationMode = SpeakerSeparationMode.Diarize;
        harness.Timeline.Clear();
        int notifications = 0;
        harness.Controller.StateChanged += () => notifications++;

        await harness.Controller.FocusSpeakerAsync("  spk-2  ");

        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Controller.SpeakerSeparationMode);
        Assert.Equal("spk-2", harness.Controller.FocusedSpeakerId);
        Assert.Contains("patch", harness.Timeline);
        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Api.LastPatchedConfig!.SpeakerSeparationMode);
        Assert.Equal("spk-2", harness.Api.LastPatchedConfig!.FocusedSpeakerId);
        Assert.True(notifications >= 1);
    }

    [Fact]
    public async Task FocusSpeakerAsync_WithBlankId_ClearsPinKeepsModeAndHotPatches()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        SessionConfigDto live = BuildConfig() with
        {
            SpeakerSeparationMode = SpeakerSeparationMode.FocusDominant,
            FocusedSpeakerId = "spk-1",
        };
        harness.Api.Status = RunningStatus(live);
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();

        await harness.Controller.FocusSpeakerAsync("   ");

        Assert.Null(harness.Controller.FocusedSpeakerId);
        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Controller.SpeakerSeparationMode);
        Assert.Contains("patch", harness.Timeline);
        Assert.Null(harness.Api.LastPatchedConfig!.FocusedSpeakerId);
        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Api.LastPatchedConfig!.SpeakerSeparationMode);
    }

    [Fact]
    public async Task FocusSpeakerAsync_WhileIdle_UpdatesStateWithoutCallingSidecar()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Timeline.Clear();
        int notifications = 0;
        harness.Controller.StateChanged += () => notifications++;

        await harness.Controller.FocusSpeakerAsync(" spk-3 ");

        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Controller.SpeakerSeparationMode);
        Assert.Equal("spk-3", harness.Controller.FocusedSpeakerId);
        Assert.DoesNotContain("patch", harness.Timeline);
        Assert.Equal(1, notifications);
    }

    [Fact]
    public async Task SpeakerSeparationConfig_FlowsThroughStartAndHotPatch_AndSwapHandlesWorldLanguages()
    {
        Harness harness = new();
        await harness.Controller.InitializeAsync();
        harness.Controller.SpeakerSeparationMode = SpeakerSeparationMode.Diarize;

        await harness.Controller.StartSessionAsync();

        Assert.Equal(SpeakerSeparationMode.Diarize, harness.Api.LastStartConfig!.SpeakerSeparationMode);
        Assert.Null(harness.Api.LastStartConfig!.FocusedSpeakerId);

        harness.Controller.SourceLang = LanguageCode.Ja;
        harness.Controller.TargetLang = LanguageCode.Ru;
        Assert.Empty(harness.Controller.ValidationErrors);
        harness.Controller.SwapLanguages();
        Assert.Equal(LanguageCode.Ru, harness.Controller.SourceLang);
        Assert.Equal(LanguageCode.Ja, harness.Controller.TargetLang);

        await harness.Controller.FocusSpeakerAsync("spk-4");

        Assert.Contains("patch", harness.Timeline);
        Assert.Equal(SpeakerSeparationMode.FocusDominant, harness.Api.LastPatchedConfig!.SpeakerSeparationMode);
        Assert.Equal("spk-4", harness.Api.LastPatchedConfig!.FocusedSpeakerId);
        Assert.Equal(LanguageCode.Ru, harness.Api.LastPatchedConfig!.SourceLang);
        Assert.Equal(LanguageCode.Ja, harness.Api.LastPatchedConfig!.TargetLang);
    }

    [Fact]
    public async Task WebComponents_ExposeWorldLanguagesSpeakerPillsOverlapChipAndFocusControls()
    {
        string webRoot = Path.GetFullPath(Path.Combine(
            AppContext.BaseDirectory,
            "..",
            "..",
            "..",
            "..",
            "V2VInterpreter.Web"));
        string controlPanel = await File.ReadAllTextAsync(
            Path.Combine(webRoot, "Components", "SessionControlPanel.razor"));
        string subtitlePanel = await File.ReadAllTextAsync(
            Path.Combine(webRoot, "Components", "LiveSubtitlePanel.razor"));
        string glossary = await File.ReadAllTextAsync(
            Path.Combine(webRoot, "Components", "GlossaryDrawer.razor"));
        string css = await File.ReadAllTextAsync(Path.Combine(webRoot, "wwwroot", "app.css"));

        foreach (string code in new[] { "Vi", "En", "Zh", "Ja", "Ko", "Fr", "De", "Es", "It", "Ru" })
        {
            Assert.Contains($"@LanguageCode.{code}", controlPanel, StringComparison.Ordinal);
            Assert.Contains($"@LanguageCode.{code}", glossary, StringComparison.Ordinal);
        }

        Assert.Contains("@LanguageCode.Auto", controlPanel, StringComparison.Ordinal);
        Assert.Contains("Tắt (1 người nói · tối ưu tốc độ)", controlPanel, StringComparison.Ordinal);
        Assert.Contains("Phân biệt người nói (CPU 0 MB VRAM)", controlPanel, StringComparison.Ordinal);
        Assert.Contains("Tách &amp; ưu tiên giọng chính khi nói đè (CPU)", controlPanel, StringComparison.Ordinal);
        Assert.Contains("OnSpeakerModeChanged", controlPanel, StringComparison.Ordinal);
        Assert.Contains("Đang ưu tiên:", controlPanel, StringComparison.Ordinal);
        Assert.Contains("Bỏ ghim", controlPanel, StringComparison.Ordinal);
        Assert.Contains("ApplyLiveConfigAsync", controlPanel, StringComparison.Ordinal);

        Assert.Contains("@inject SessionControlController SessionControl", subtitlePanel, StringComparison.Ordinal);
        Assert.Contains("Bấm để ưu tiên tách giọng này khi nói đè", subtitlePanel, StringComparison.Ordinal);
        Assert.Contains("Nói song song", subtitlePanel, StringComparison.Ordinal);
        Assert.Contains("speaker-pill-focused", subtitlePanel, StringComparison.Ordinal);
        Assert.Contains("SessionControl.FocusSpeakerAsync", subtitlePanel, StringComparison.Ordinal);
        foreach (string code in new[] { "Ja", "Ko", "Fr", "De", "Es", "It", "Ru" })
        {
            Assert.Contains($"LanguageCode.{code} =>", subtitlePanel, StringComparison.Ordinal);
            Assert.Contains($"LanguageCode.{code} =>", glossary, StringComparison.Ordinal);
        }

        foreach (string token in new[]
        {
            ".speaker-pill",
            ".speaker-color-1",
            ".speaker-color-2",
            ".speaker-color-3",
            ".speaker-color-4",
            ".speaker-pill-focused",
            ".overlap-chip",
            ".speaker-focus-bar",
        })
        {
            Assert.Contains(token, css, StringComparison.Ordinal);
        }
    }

    // ---------------------------------------------------------------- fixtures

    private static async Task WaitUntilAsync(Func<bool> condition, int timeoutMs = 5000)
    {
        Stopwatch stopwatch = Stopwatch.StartNew();
        while (!condition())
        {
            if (stopwatch.ElapsedMilliseconds > timeoutMs)
            {
                throw new TimeoutException("The expected session control state was not reached in time.");
            }

            await Task.Delay(10);
        }
    }

    private static SessionConfigDto BuildConfig(
        AudioSourceMode sourceMode = AudioSourceMode.ProcessLoopback,
        LanguageCode source = LanguageCode.En,
        LanguageCode target = LanguageCode.Vi) => new()
        {
            SourceMode = sourceMode,
            TargetProcessPid = 111,
            InputDeviceId = 7,
            OutputDeviceId = 3,
            SourceLang = source,
            TargetLang = target,
            SpeedMode = SpeedMode.UltraFast,
            AutoDuckingEnabled = true,
            DuckingLevel = 0.3,
            AdaptiveSpeedEnabled = true,
        };

    private static TtsVoicesResponse SampleVoices() => new()
    {
        Voices =
        [
            new TtsVoiceDto
            {
                Id = "vi_piper_fast",
                Language = LanguageCode.Vi,
                DisplayName = "Vais1000 · Nữ chuẩn (Siêu nhanh)",
                Engine = "sherpa_piper",
                Style = "fast",
                IsDefault = true,
                Available = true,
            },
            new TtsVoiceDto
            {
                Id = "vi_vieneu_xuantien",
                Language = LanguageCode.Vi,
                DisplayName = "Xuân Tiên · Nữ Bắc tin tức (Studio 24kHz)",
                Engine = "vieneu_tts",
                Style = "studio",
                IsDefault = false,
                Available = true,
            },
            new TtsVoiceDto
            {
                Id = "vi_vieneu_adam",
                Language = LanguageCode.Vi,
                DisplayName = "Adam · Nam Nam tự nhiên (Studio 24kHz)",
                Engine = "vieneu_tts",
                Style = "studio",
                IsDefault = false,
                Available = false,
            },
            new TtsVoiceDto
            {
                Id = "en_kokoro_heart",
                Language = LanguageCode.En,
                DisplayName = "Heart · Nữ Mỹ ấm áp (Studio)",
                Engine = "sherpa_kokoro",
                Style = "studio",
                IsDefault = false,
                Available = true,
            },
        ],
    };

    private static SessionStatusResponse IdleStatus() => new()
    {
        State = SessionState.Idle,
        SessionId = "sess-idle",
        Config = BuildConfig(),
        StartedAt = FixedTimestamp,
    };

    private static SessionStatusResponse RunningStatus(SessionConfigDto config) => new()
    {
        State = SessionState.Running,
        SessionId = "sess-running",
        Config = config,
        StartedAt = FixedTimestamp,
    };

    private sealed class Harness
    {
        public Harness()
        {
            Timeline = [];
            Api = new FakeSidecarApi(Timeline);
            TabAudio = new FakeBrowserTabAudio(Timeline);
            Controller = new SessionControlController(
                Api,
                TabAudio,
                Options.Create(new SidecarOptions { BaseUrl = "http://127.0.0.1:8001" }),
                NullLogger<SessionControlController>.Instance);
        }

        public List<string> Timeline { get; }

        public FakeSidecarApi Api { get; }

        public FakeBrowserTabAudio TabAudio { get; }

        public SessionControlController Controller { get; }
    }

    private sealed class FakeSidecarApi(List<string> timeline) : ISidecarApiClient
    {
        public AudioDevicesResponse Devices { get; set; } = new()
        {
            Inputs =
            [
                new AudioDeviceDto
                {
                    Id = 5,
                    Name = "Micro Array",
                    HostApi = "Windows WASAPI",
                    Channels = 2,
                    DefaultSampleRate = 48000,
                    IsDefault = false,
                },
                new AudioDeviceDto
                {
                    Id = 7,
                    Name = "Headset Mic",
                    HostApi = "Windows WASAPI",
                    Channels = 1,
                    DefaultSampleRate = 48000,
                    IsDefault = true,
                },
            ],
            Outputs =
            [
                new AudioDeviceDto
                {
                    Id = 3,
                    Name = "Tai nghe",
                    HostApi = "Windows WASAPI",
                    Channels = 2,
                    DefaultSampleRate = 48000,
                    IsDefault = true,
                },
            ],
        };

        public AudioProcessesResponse Processes { get; set; } = new()
        {
            Processes =
            [
                new AudioProcessDto
                {
                    Pid = 100,
                    Name = "chrome.exe",
                    DisplayName = "Google Chrome",
                    IsAudioActive = false,
                },
                new AudioProcessDto
                {
                    Pid = 111,
                    Name = "Zoom.exe",
                    DisplayName = "Zoom Meeting",
                    IsAudioActive = true,
                },
            ],
        };

        public SessionStatusResponse Status { get; set; } = IdleStatus();

        public TtsVoicesResponse Voices { get; set; } = new() { Voices = [] };

        public Exception? VoicesFailure { get; set; }

        public int GetTtsVoicesCalls { get; private set; }

        public SessionStatusResponse? StartResponse { get; set; }

        public SessionConfigDto? LastStartConfig { get; private set; }

        public SessionConfigDto? LastPatchedConfig { get; private set; }

        public Task<HealthResponse> GetHealthAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new HealthResponse
            {
                Status = "ok",
                SidecarVersion = "0.1.0",
                SessionState = Status.State,
                LlamaServerReady = true,
                LoadedModels = new LoadedModelsDto(),
                Telemetry = new TelemetrySnapshotDto
                {
                    Timestamp = FixedTimestamp,
                    GpuName = "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
                    VramUsedMb = 2738.05,
                    VramTotalMb = 6144,
                    VramBudgetMb = 4800,
                    CpuPercent = 30,
                    RamUsedGb = 7.4,
                    RamTotalGb = 15.71,
                },
            });

        public Task<AudioDevicesResponse> GetAudioDevicesAsync(CancellationToken cancellationToken = default)
        {
            timeline.Add("devices");
            return Task.FromResult(Devices);
        }

        public Task<AudioProcessesResponse> GetAudioProcessesAsync(CancellationToken cancellationToken = default)
        {
            timeline.Add("processes");
            return Task.FromResult(Processes);
        }

        public Task<SessionStatusResponse> GetSessionStatusAsync(CancellationToken cancellationToken = default)
        {
            timeline.Add("status");
            return Task.FromResult(Status);
        }

        public Task<SessionStatusResponse> StartSessionAsync(
            SessionConfigDto config,
            CancellationToken cancellationToken = default)
        {
            timeline.Add("start");
            LastStartConfig = config;
            return Task.FromResult(StartResponse ?? RunningStatus(config));
        }

        public Task<SessionStatusResponse> StopSessionAsync(CancellationToken cancellationToken = default)
        {
            timeline.Add("stop");
            return Task.FromResult(IdleStatus());
        }

        public Task<SessionStatusResponse> UpdateSessionConfigAsync(
            SessionConfigDto config,
            CancellationToken cancellationToken = default)
        {
            timeline.Add("patch");
            LastPatchedConfig = config;
            return Task.FromResult(RunningStatus(config));
        }

        public Task<SessionStatusResponse> CancelCurrentUtteranceAsync(CancellationToken cancellationToken = default)
        {
            timeline.Add("cancel");
            return Task.FromResult(RunningStatus(LastStartConfig ?? BuildConfig()));
        }

        public Task<GlossaryPayload> GetGlossaryAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new GlossaryPayload { Entries = [] });

        public Task<GlossaryPayload> UpdateGlossaryAsync(
            GlossaryPayload payload,
            CancellationToken cancellationToken = default)
            => Task.FromResult(payload);

        public Task<GlossaryTopicsResponse> GetGlossaryTopicsAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new GlossaryTopicsResponse { Topics = [] });

        public Task<LoadGlossaryTopicResponse> LoadGlossaryTopicAsync(
            LoadGlossaryTopicRequest request,
            CancellationToken cancellationToken = default)
            => Task.FromResult(new LoadGlossaryTopicResponse
            {
                Topic = new GlossaryTopicDto
                {
                    Id = request.Topic,
                    Name = request.Topic,
                    Description = string.Empty,
                    TermCount = 0,
                },
                Entries = [],
                AddedCount = 0,
            });

        public Task<TtsVoicesResponse> GetTtsVoicesAsync(CancellationToken cancellationToken = default)
        {
            timeline.Add("voices");
            GetTtsVoicesCalls++;
            if (VoicesFailure is not null)
            {
                return Task.FromException<TtsVoicesResponse>(VoicesFailure);
            }

            return Task.FromResult(Voices);
        }

        public Task<TranscriptExportFile> ExportTranscriptAsync(
            TranscriptExportFormat format,
            CancellationToken cancellationToken = default)
            => Task.FromResult(new TranscriptExportFile([], "text/plain; charset=utf-8", "transcript.txt"));
    }

    private sealed class FakeBrowserTabAudio(List<string> timeline) : IBrowserTabAudioInterop
    {
        public bool IsCapturing { get; private set; }

        public Uri? StartedUri { get; private set; }

        public int StartCalls { get; private set; }

        public int StopCalls { get; private set; }

        public Exception? StartFailure { get; set; }

        public event Action<string>? CaptureStopped;

        public event Action<string>? CaptureError;

        public Task StartCaptureAsync(Uri audioInWebSocketUri, CancellationToken cancellationToken = default)
        {
            StartCalls++;
            StartedUri = audioInWebSocketUri;
            timeline.Add("capture-start");

            if (StartFailure is not null)
            {
                return Task.FromException(StartFailure);
            }

            IsCapturing = true;
            return Task.CompletedTask;
        }

        public Task StopCaptureAsync(CancellationToken cancellationToken = default)
        {
            StopCalls++;
            IsCapturing = false;
            timeline.Add("capture-stop");
            return Task.CompletedTask;
        }

        public ValueTask DisposeAsync()
        {
            IsCapturing = false;
            return ValueTask.CompletedTask;
        }

        public void RaiseCaptureStopped(string reason)
        {
            IsCapturing = false;
            CaptureStopped?.Invoke(reason);
        }

        public void RaiseCaptureError(string message)
        {
            IsCapturing = false;
            CaptureError?.Invoke(message);
        }
    }

    private sealed class FakeJsRuntime : IJSRuntime
    {
        public IJSObjectReference Module { get; set; } = new FakeJsObjectReference();

        public List<string> Identifiers { get; } = [];

        public ValueTask<TValue> InvokeAsync<TValue>(string identifier, object?[]? args)
            => InvokeAsync<TValue>(identifier, CancellationToken.None, args);

        public ValueTask<TValue> InvokeAsync<TValue>(
            string identifier,
            CancellationToken cancellationToken,
            object?[]? args)
        {
            Identifiers.Add(identifier);

            if (identifier != "import")
            {
                return ValueTask.FromException<TValue>(
                    new InvalidOperationException("Unexpected JS identifier: " + identifier));
            }

            return ValueTask.FromResult((TValue)(object)Module);
        }
    }

    private sealed class FakeJsObjectReference : IJSObjectReference
    {
        public List<(string Identifier, object?[]? Args)> Calls { get; } = [];

        public Exception? StopFailure { get; set; }

        public bool Disposed { get; private set; }

        public ValueTask<TValue> InvokeAsync<TValue>(string identifier, object?[]? args)
            => InvokeAsync<TValue>(identifier, CancellationToken.None, args);

        public ValueTask<TValue> InvokeAsync<TValue>(
            string identifier,
            CancellationToken cancellationToken,
            object?[]? args)
        {
            Calls.Add((identifier, args));

            if (identifier == "stopCapture" && StopFailure is not null)
            {
                return ValueTask.FromException<TValue>(StopFailure);
            }

            return ValueTask.FromResult(default(TValue)!);
        }

        public ValueTask DisposeAsync()
        {
            Disposed = true;
            return ValueTask.CompletedTask;
        }
    }
}
