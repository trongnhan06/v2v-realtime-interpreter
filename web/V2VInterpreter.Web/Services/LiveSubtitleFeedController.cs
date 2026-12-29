using Microsoft.Extensions.Logging;
using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Circuit-scoped state machine of the live bilingual subtitle feed. Merges the four streaming
/// sidecar events of one utterance into a single <see cref="SubtitleUtteranceItem"/>, keeps a
/// hard memory ceiling (<see cref="MaxItems"/>) and derives the live telemetry shown by the
/// cockpit (ducking, TTS speed/queue, latest latency and the median TTFA of the last 20 lines).
/// </summary>
public sealed class LiveSubtitleFeedController
{
    /// <summary>Default ring size: twenty minutes of dense speech without unbounded RAM growth.</summary>
    public const int DefaultMaxItems = 200;

    /// <summary>Number of recent final translations used by <see cref="MedianTtfaMs"/>.</summary>
    public const int TtfaWindowSize = 20;

    /// <summary>How many recent utterance ids are remembered to avoid double-counting TTFA.</summary>
    public const int TtfaDedupeCapacity = 256;

    /// <summary>Minimum speaker pause that starts a new flowing paragraph (ADR-011).</summary>
    public const double ParagraphBreakGapSeconds = 6.0;

    /// <summary>Soft translated-character budget after a completed sentence before a new paragraph.</summary>
    public const int ParagraphSoftCharLimit = 420;

    private readonly ILogger<LiveSubtitleFeedController> _logger;
    private readonly List<SubtitleUtteranceItem> _items = [];
    private readonly Queue<double> _ttfaSamples = new(TtfaWindowSize);
    private readonly HashSet<string> _ttfaRecordedUtterances = new(StringComparer.Ordinal);
    private readonly Queue<string> _ttfaUtteranceOrder = new();
    private double? _medianTtfaMs;

    public LiveSubtitleFeedController(ILogger<LiveSubtitleFeedController> logger, int maxItems = DefaultMaxItems)
    {
        ArgumentNullException.ThrowIfNull(logger);

        _logger = logger;
        MaxItems = Math.Max(1, maxItems);
    }

    /// <summary>Raised after every observable mutation so components can rerender.</summary>
    public event Action? StateChanged;

    /// <summary>Default view mode: continuous flowing paragraphs like live keyboard typing.</summary>
    public bool IsDocumentFlowMode { get; set; } = true;

    /// <summary>Whether the companion source-language paragraph is shown under each translation.</summary>
    public bool ShowSourceParagraphs { get; set; } = true;

    /// <summary>
    /// Chronological flowing paragraphs built from <see cref="Items"/>. A new paragraph starts
    /// on a <c>&gt;= 6.0 s</c> pause, a language-pair switch, a speaker change, or a completed
    /// sentence at the <c>420</c>-character soft limit. The latest span of the last paragraph is
    /// active while it is still streaming.
    /// </summary>
    public IReadOnlyList<TranscriptParagraph> Paragraphs
    {
        get
        {
            List<TranscriptParagraph> paragraphs = [];
            if (_items.Count == 0)
            {
                return paragraphs;
            }

            List<TranscriptSpan> spans = [];
            DateTimeOffset startedAt = default;
            LanguageCode? sourceLang = null;
            LanguageCode? targetLang = null;
            string? paragraphSpeakerId = null;
            string? paragraphSpeakerLabel = null;
            int translatedChars = 0;
            int paragraphIndex = 0;
            int lastItemIndex = _items.Count - 1;

            for (int index = 0; index < _items.Count; index++)
            {
                SubtitleUtteranceItem item = _items[index];
                bool startNew = spans.Count == 0;
                if (!startNew && index > 0)
                {
                    SubtitleUtteranceItem previous = _items[index - 1];
                    bool largeGap = (item.Timestamp - previous.Timestamp).TotalSeconds >= ParagraphBreakGapSeconds;
                    bool pairChanged = item.SourceLang != sourceLang || item.TargetLang != targetLang;
                    bool softBreak = translatedChars >= ParagraphSoftCharLimit
                        && EndsWithTerminalPunctuation(spans[^1].TranslatedText);
                    bool speakerChanged = !string.Equals(item.SpeakerId, paragraphSpeakerId, StringComparison.Ordinal)
                        && (!string.IsNullOrWhiteSpace(item.SpeakerId)
                            || !string.IsNullOrWhiteSpace(paragraphSpeakerId));
                    startNew = largeGap || pairChanged || softBreak || speakerChanged;
                }

                if (startNew)
                {
                    if (spans.Count > 0)
                    {
                        paragraphs.Add(new TranscriptParagraph
                        {
                            ParagraphIndex = paragraphIndex++,
                            StartedAt = startedAt,
                            SourceLang = sourceLang,
                            TargetLang = targetLang,
                            SpeakerId = paragraphSpeakerId,
                            SpeakerLabel = paragraphSpeakerLabel,
                            IsOverlappingSpeech = spans.Any(span => span.IsOverlappingSpeech),
                            Spans = spans,
                        });
                    }

                    spans = [];
                    startedAt = item.Timestamp;
                    sourceLang = item.SourceLang;
                    targetLang = item.TargetLang;
                    paragraphSpeakerId = item.SpeakerId;
                    paragraphSpeakerLabel = item.SpeakerLabel;
                    translatedChars = 0;
                }

                spans.Add(new TranscriptSpan
                {
                    UtteranceId = item.UtteranceId,
                    SourceText = item.SourceText,
                    TranslatedText = item.TranslatedText,
                    IsSourceFinal = item.IsSourceFinal,
                    IsTranslationFinal = item.IsTranslationFinal,
                    IsActive = index == lastItemIndex && !item.IsTranslationFinal,
                    SpeakerId = item.SpeakerId,
                    SpeakerLabel = item.SpeakerLabel,
                    IsOverlappingSpeech = item.IsOverlappingSpeech,
                });
                translatedChars += item.TranslatedText.Length;
            }

            if (spans.Count > 0)
            {
                paragraphs.Add(new TranscriptParagraph
                {
                    ParagraphIndex = paragraphIndex,
                    StartedAt = startedAt,
                    SourceLang = sourceLang,
                    TargetLang = targetLang,
                    SpeakerId = paragraphSpeakerId,
                    SpeakerLabel = paragraphSpeakerLabel,
                    IsOverlappingSpeech = spans.Any(span => span.IsOverlappingSpeech),
                    Spans = spans,
                });
            }

            return paragraphs;
        }
    }

    /// <summary>Subtitle lines in arrival order: oldest first, the line being spoken/translated last.</summary>
    public IReadOnlyList<SubtitleUtteranceItem> Items => _items;

    /// <summary>
    /// Rendering order of the live feed. <c>true</c> (default) pins the line being spoken/translated
    /// at position #1 on top so the operator never has to scroll; <c>false</c> restores oldest-first.
    /// <see cref="Items"/> always keeps the chronological order used by the transcript export.
    /// </summary>
    public bool NewestFirst { get; set; } = true;

    /// <summary>Items in render order: reversed when <see cref="NewestFirst"/> is enabled.</summary>
    public IReadOnlyList<SubtitleUtteranceItem> DisplayItems => NewestFirst
        ? _items.AsEnumerable().Reverse().ToList()
        : _items;

    /// <summary>
    /// Flowing paragraphs in render order: newest paragraph first when <see cref="NewestFirst"/>
    /// is enabled so the active/latest paragraph stays pinned at the top while sentences inside
    /// each paragraph remain in natural reading order.
    /// </summary>
    public IReadOnlyList<TranscriptParagraph> DisplayParagraphs
    {
        get
        {
            IReadOnlyList<TranscriptParagraph> paragraphs = Paragraphs;
            return NewestFirst && paragraphs.Count > 1
                ? paragraphs.Reverse().ToList()
                : paragraphs;
        }
    }

    /// <summary>
    /// Honest end-to-end audio lag: the TTFA already paid for the latest line plus the TTS audio
    /// still queued for playback. <c>null</c> until the first latency breakdown arrives.
    /// </summary>
    public double? EstimatedAudioLagMs => LatestLatency is { } latency
        ? latency.TotalTtfaMs + (CurrentTtsQueueSeconds * 1000.0)
        : null;

    /// <summary>Hard ceiling of retained subtitle lines.</summary>
    public int MaxItems { get; }

    /// <summary>Number of retained lines whose translation is final.</summary>
    public int FinalizedCount => _items.Count(item => item.IsTranslationFinal);

    /// <summary>True while the interpreter ducks the other meeting applications.</summary>
    public bool IsDuckingActive { get; private set; }

    /// <summary>Current adaptive TTS speed multiplier (1.0x → 1.35x).</summary>
    public double CurrentTtsSpeedMultiplier { get; private set; } = 1.0;

    /// <summary>Seconds of audio still queued in the TTS player.</summary>
    public double CurrentTtsQueueSeconds { get; private set; }

    /// <summary>Most recent live hardware snapshot received from the sidecar.</summary>
    public TelemetrySnapshotDto? LatestTelemetry { get; private set; }

    /// <summary>Most recent per-stage latency breakdown received from the sidecar.</summary>
    public LatencyBreakdownDto? LatestLatency { get; private set; }

    /// <summary>Median <c>totalTtfaMs</c> of the last <see cref="TtfaWindowSize"/> final translations.</summary>
    public double? MedianTtfaMs => _medianTtfaMs;

    /// <summary>Merges one sidecar event into the feed; side-band fields are applied for every event type.</summary>
    public void ApplyEvent(SidecarEventDto sidecarEvent)
    {
        ArgumentNullException.ThrowIfNull(sidecarEvent);

        bool changed = ApplySideBandFields(sidecarEvent);
        changed |= ApplyLatency(sidecarEvent);
        changed |= sidecarEvent.EventType switch
        {
            SidecarEventType.PartialAsr => ApplySubtitleEvent(sidecarEvent),
            SidecarEventType.FinalAsr => ApplySubtitleEvent(sidecarEvent),
            SidecarEventType.PartialMt => ApplySubtitleEvent(sidecarEvent),
            SidecarEventType.FinalMt => ApplySubtitleEvent(sidecarEvent),
            _ => false,
        };

        if (changed)
        {
            RaiseStateChanged();
        }
    }

    /// <summary>Flips the render order between newest-first and chronological, then rerenders.</summary>
    public void ToggleSortOrder()
    {
        NewestFirst = !NewestFirst;
        RaiseStateChanged();
    }

    /// <summary>Switches between the default flowing document and the detailed card feed.</summary>
    public void SetDocumentFlowMode(bool enabled)
    {
        IsDocumentFlowMode = enabled;
        RaiseStateChanged();
    }

    /// <summary>Toggles the companion source-language paragraph and rerenders.</summary>
    public void ToggleSourceParagraphs()
    {
        ShowSourceParagraphs = !ShowSourceParagraphs;
        RaiseStateChanged();
    }

    private static bool EndsWithTerminalPunctuation(string text)
    {
        string trimmed = text.TrimEnd();
        if (trimmed.Length == 0)
        {
            return false;
        }

        char last = trimmed[^1];
        return last is '.' or '!' or '?' or '。' or '！' or '？';
    }

    /// <summary>Clears the visible feed, the TTFA window and the dedupe set while keeping telemetry.</summary>
    public void Clear()
    {
        _items.Clear();
        _ttfaSamples.Clear();
        _ttfaRecordedUtterances.Clear();
        _ttfaUtteranceOrder.Clear();
        _medianTtfaMs = null;
        LatestLatency = null;
        RaiseStateChanged();
    }

    private bool ApplyLatency(SidecarEventDto sidecarEvent)
    {
        LatencyBreakdownDto? latency = sidecarEvent.Latency;
        if (latency is null)
        {
            return false;
        }

        LatestLatency = latency;
        string? utteranceId = string.IsNullOrWhiteSpace(sidecarEvent.UtteranceId)
            ? null
            : sidecarEvent.UtteranceId;

        if (utteranceId is null)
        {
            RecordTtfaSample(latency.TotalTtfaMs);
            return true;
        }

        SubtitleUtteranceItem? item = FindItem(utteranceId);
        if (item is not null)
        {
            item.Latency = latency;
        }

        if (TrackTtfaUtterance(utteranceId))
        {
            RecordTtfaSample(latency.TotalTtfaMs);
        }

        return true;
    }

    private bool TrackTtfaUtterance(string utteranceId)
    {
        if (!_ttfaRecordedUtterances.Add(utteranceId))
        {
            return false;
        }

        _ttfaUtteranceOrder.Enqueue(utteranceId);
        while (_ttfaUtteranceOrder.Count > TtfaDedupeCapacity)
        {
            _ttfaRecordedUtterances.Remove(_ttfaUtteranceOrder.Dequeue());
        }

        return true;
    }

    private SubtitleUtteranceItem? FindItem(string utteranceId)
        => _items.Find(candidate => string.Equals(candidate.UtteranceId, utteranceId, StringComparison.Ordinal));

    private bool ApplySideBandFields(SidecarEventDto sidecarEvent)
    {
        bool changed = false;

        if (sidecarEvent.Telemetry is not null)
        {
            LatestTelemetry = sidecarEvent.Telemetry;
            changed = true;
        }

        if (sidecarEvent.DuckingActive.HasValue)
        {
            IsDuckingActive = sidecarEvent.DuckingActive.Value;
            changed = true;
        }

        if (sidecarEvent.TtsSpeedMultiplier.HasValue)
        {
            CurrentTtsSpeedMultiplier = sidecarEvent.TtsSpeedMultiplier.Value;
            changed = true;
        }

        if (sidecarEvent.TtsQueueSeconds.HasValue)
        {
            CurrentTtsQueueSeconds = sidecarEvent.TtsQueueSeconds.Value;
            changed = true;
        }

        return changed;
    }

    private bool ApplySubtitleEvent(SidecarEventDto sidecarEvent)
    {
        bool hasSubtitleContent = !string.IsNullOrWhiteSpace(sidecarEvent.SourceText)
            || !string.IsNullOrWhiteSpace(sidecarEvent.TranslatedText)
            || sidecarEvent.Latency is not null;

        if (!hasSubtitleContent)
        {
            return false;
        }

        bool isSourceStage = sidecarEvent.EventType is SidecarEventType.PartialAsr or SidecarEventType.FinalAsr;
        bool isFinalStage = sidecarEvent.EventType is SidecarEventType.FinalAsr or SidecarEventType.FinalMt;
        string key = string.IsNullOrWhiteSpace(sidecarEvent.UtteranceId)
            ? $"seq-{sidecarEvent.Sequence}"
            : sidecarEvent.UtteranceId;

        SubtitleUtteranceItem? item = FindItem(key);

        if (item is null)
        {
            item = new SubtitleUtteranceItem(key, sidecarEvent.Timestamp, sidecarEvent.Sequence);
            _items.Add(item);

            while (_items.Count > MaxItems)
            {
                _items.RemoveAt(0);
            }
        }

        item.LastSequence = sidecarEvent.Sequence;

        if (sidecarEvent.SourceLang.HasValue)
        {
            item.SourceLang = sidecarEvent.SourceLang;
        }

        if (sidecarEvent.TargetLang.HasValue)
        {
            item.TargetLang = sidecarEvent.TargetLang;
        }

        if (!string.IsNullOrWhiteSpace(sidecarEvent.SourceText))
        {
            item.SourceText = sidecarEvent.SourceText;
        }

        if (!string.IsNullOrWhiteSpace(sidecarEvent.TranslatedText))
        {
            item.TranslatedText = sidecarEvent.TranslatedText;
        }

        bool isFinal = sidecarEvent.IsFinal ?? isFinalStage;
        if (isFinal)
        {
            if (isSourceStage)
            {
                item.IsSourceFinal = true;
            }
            else
            {
                item.IsTranslationFinal = true;
            }
        }

        if (sidecarEvent.Latency is not null)
        {
            item.Latency = sidecarEvent.Latency;
            LatestLatency = sidecarEvent.Latency;
        }

        if (!string.IsNullOrWhiteSpace(sidecarEvent.SpeakerId))
        {
            item.SpeakerId = sidecarEvent.SpeakerId;
        }

        if (!string.IsNullOrWhiteSpace(sidecarEvent.SpeakerLabel))
        {
            item.SpeakerLabel = sidecarEvent.SpeakerLabel;
        }

        if (sidecarEvent.IsOverlappingSpeech == true)
        {
            item.IsOverlappingSpeech = true;
        }

        return true;
    }

    private void RecordTtfaSample(double totalTtfaMs)
    {
        _ttfaSamples.Enqueue(totalTtfaMs);
        while (_ttfaSamples.Count > TtfaWindowSize)
        {
            _ttfaSamples.Dequeue();
        }

        double[] sorted = [.. _ttfaSamples];
        Array.Sort(sorted);
        int count = sorted.Length;
        _medianTtfaMs = count % 2 == 1
            ? sorted[count / 2]
            : (sorted[(count / 2) - 1] + sorted[count / 2]) / 2.0;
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
                _logger.LogWarning(ex, "Một listener của luồng phụ đề đã ném lỗi và bị cô lập.");
            }
        }
    }
}

/// <summary>One utterance span inside a flowing transcript paragraph.</summary>
public sealed record TranscriptSpan
{
    public required string UtteranceId { get; init; }

    public required string SourceText { get; init; }

    public required string TranslatedText { get; init; }

    public required bool IsSourceFinal { get; init; }

    public required bool IsTranslationFinal { get; init; }

    public bool IsActive { get; init; }

    /// <summary>Optional speaker id of this span (ADR-012 v1.5).</summary>
    public string? SpeakerId { get; init; }

    /// <summary>Optional speaker label of this span (ADR-012 v1.5).</summary>
    public string? SpeakerLabel { get; init; }

    /// <summary>True when simultaneous overlapped speech was detected on this span.</summary>
    public bool IsOverlappingSpeech { get; init; }
}

/// <summary>One flowing paragraph grouping consecutive spans of the same language pair and speaker.</summary>
public sealed record TranscriptParagraph
{
    public required int ParagraphIndex { get; init; }

    public required DateTimeOffset StartedAt { get; init; }

    public required LanguageCode? SourceLang { get; init; }

    public required LanguageCode? TargetLang { get; init; }

    public required IReadOnlyList<TranscriptSpan> Spans { get; init; }

    /// <summary>Optional speaker id of this paragraph (ADR-012 v1.5).</summary>
    public string? SpeakerId { get; init; }

    /// <summary>Optional speaker label of this paragraph (ADR-012 v1.5).</summary>
    public string? SpeakerLabel { get; init; }

    /// <summary>True when any span in this paragraph contains simultaneous overlapped speech.</summary>
    public bool IsOverlappingSpeech { get; init; }
}
