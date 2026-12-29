using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// One bilingual subtitle line of the live feed. Created when the first sidecar event of an
/// utterance arrives and mutated in place while the overlapped pipeline streams
/// <c>PartialAsr → FinalAsr → PartialMt → FinalMt</c> for the same <see cref="UtteranceId"/>.
/// </summary>
public sealed class SubtitleUtteranceItem
{
    internal SubtitleUtteranceItem(string utteranceId, DateTimeOffset timestamp, int sequence)
    {
        UtteranceId = utteranceId;
        Timestamp = timestamp;
        LastSequence = sequence;
    }

    /// <summary>Sidecar utterance id, or <c>seq-{sequence}</c> when the sidecar did not send one.</summary>
    public string UtteranceId { get; }

    /// <summary>Timestamp of the first event of this utterance.</summary>
    public DateTimeOffset Timestamp { get; }

    /// <summary>Sequence number of the most recent event merged into this line.</summary>
    public int LastSequence { get; internal set; }

    /// <summary>Spoken language reported by the sidecar.</summary>
    public LanguageCode? SourceLang { get; internal set; }

    /// <summary>Target language reported by the sidecar.</summary>
    public LanguageCode? TargetLang { get; internal set; }

    /// <summary>Recognized source text, kept while later MT events omit it.</summary>
    public string SourceText { get; internal set; } = string.Empty;

    /// <summary>Streamed translation.</summary>
    public string TranslatedText { get; internal set; } = string.Empty;

    /// <summary>True once the ASR stage marked this utterance final.</summary>
    public bool IsSourceFinal { get; internal set; }

    /// <summary>True once the MT stage marked the translation final.</summary>
    public bool IsTranslationFinal { get; internal set; }

    /// <summary>Per-stage latency of this utterance, when the sidecar reported it.</summary>
    public LatencyBreakdownDto? Latency { get; internal set; }

    /// <summary>Optional multi-speaker id reported by the sidecar (e.g. <c>"spk-1"</c>, ADR-012 v1.5).</summary>
    public string? SpeakerId { get; internal set; }

    /// <summary>Optional human-readable speaker label reported by the sidecar (e.g. <c>"Người nói 1"</c>).</summary>
    public string? SpeakerLabel { get; internal set; }

    /// <summary>True when the sidecar detected simultaneous overlapped speech on this utterance.</summary>
    public bool IsOverlappingSpeech { get; internal set; }

    /// <summary>A line counts as complete once its translation is final or a final source already has a translation.</summary>
    public bool IsComplete => IsTranslationFinal
        || (IsSourceFinal && !string.IsNullOrWhiteSpace(TranslatedText));
}
