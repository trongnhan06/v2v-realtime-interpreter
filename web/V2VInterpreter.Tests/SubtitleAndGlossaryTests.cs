using System.Globalization;
using System.Net;
using Microsoft.Extensions.Logging.Abstractions;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Services;
using Xunit;

namespace V2VInterpreter.Tests;

/// <summary>
/// Deterministic tests for the live subtitle feed, the live glossary drawer and the transcript
/// download parser. No sidecar, browser or audio device is required: every dependency is faked.
/// </summary>
public sealed class SubtitleAndGlossaryTests
{
    private static readonly DateTimeOffset FixedTimestamp =
        DateTimeOffset.Parse("2026-12-13T16:00:00+07:00", CultureInfo.InvariantCulture);

    // ---------------------------------------------------------------- live subtitle feed

    [Fact]
    public void ApplyEvent_MergesAllFourStagesIntoOneLine_AndKeepsSourceText()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(PartialAsr("u1", 1, "Chào buổi sáng"));
        feed.ApplyEvent(FinalAsr("u1", 2, "Chào buổi sáng"));
        feed.ApplyEvent(PartialMt("u1", 3, "Good morning"));
        feed.ApplyEvent(FinalMt("u1", 4, "Good morning", 544));

        SubtitleUtteranceItem item = Assert.Single(feed.Items);
        Assert.Equal("u1", item.UtteranceId);
        Assert.Equal("Chào buổi sáng", item.SourceText);
        Assert.Equal("Good morning", item.TranslatedText);
        Assert.True(item.IsSourceFinal);
        Assert.True(item.IsTranslationFinal);
        Assert.True(item.IsComplete);
        Assert.Equal(4, item.LastSequence);
        Assert.NotNull(item.Latency);
        Assert.Equal(544, item.Latency!.TotalTtfaMs);
    }

    [Fact]
    public void ApplyEvent_MultipleUtterances_KeepArrivalOrder()
    {
        LiveSubtitleFeedController feed = NewFeed();

        foreach (string id in new[] { "u1", "u2", "u3" })
        {
            feed.ApplyEvent(FinalAsr(id, 1, "nguồn " + id));
            feed.ApplyEvent(FinalMt(id, 2, "target " + id, 400));
        }

        Assert.Equal(["u1", "u2", "u3"], feed.Items.Select(item => item.UtteranceId));
    }

    [Fact]
    public void ApplyEvent_MaxItems_TrimsOldestLines()
    {
        LiveSubtitleFeedController feed = new(NullLogger<LiveSubtitleFeedController>.Instance, maxItems: 3);

        for (int index = 1; index <= 5; index++)
        {
            string id = "u" + index.ToString(CultureInfo.InvariantCulture);
            feed.ApplyEvent(FinalAsr(id, index, "nguồn " + id));
            feed.ApplyEvent(FinalMt(id, index + 100, "target " + id, 500));
        }

        Assert.Equal(["u3", "u4", "u5"], feed.Items.Select(item => item.UtteranceId));
    }

    [Fact]
    public void ApplyEvent_NullUtteranceId_FallsBackToSequenceKey()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(PartialAsr(null, 7, "Xin chào"));
        feed.ApplyEvent(FinalAsr(null, 7, "Xin chào"));
        feed.ApplyEvent(FinalMt(null, 7, "Hello", 600));

        SubtitleUtteranceItem item = Assert.Single(feed.Items);
        Assert.Equal("seq-7", item.UtteranceId);
        Assert.Equal("Xin chào", item.SourceText);
        Assert.Equal("Hello", item.TranslatedText);
    }

    [Fact]
    public void ApplyEvent_SideBandFields_UpdateDuckingTtsAndTelemetry()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(Ducking(true));
        feed.ApplyEvent(Tts(1.15, 1.5));
        feed.ApplyEvent(Telemetry(sample: 2738.05));

        Assert.True(feed.IsDuckingActive);
        Assert.Equal(1.15, feed.CurrentTtsSpeedMultiplier);
        Assert.Equal(1.5, feed.CurrentTtsQueueSeconds);
        Assert.NotNull(feed.LatestTelemetry);
        Assert.Equal(2738.05, feed.LatestTelemetry!.VramUsedMb);
    }

    [Fact]
    public void ApplyEvent_DuckingEventWithoutText_DoesNotCreateSubtitleLine()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(Ducking(false));

        Assert.Empty(feed.Items);
        Assert.False(feed.IsDuckingActive);
    }

    [Fact]
    public void MedianTtfaMs_OddSampleCount_ReturnsMiddleValue()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(FinalMt("u1", 1, "a", 300));
        feed.ApplyEvent(FinalMt("u2", 2, "b", 100));
        feed.ApplyEvent(FinalMt("u3", 3, "c", 200));

        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(200.0, feed.MedianTtfaMs!.Value);
    }

    [Fact]
    public void MedianTtfaMs_EvenSampleCount_ReturnsAverageOfMiddlePair()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(FinalMt("u1", 1, "a", 400));
        feed.ApplyEvent(FinalMt("u2", 2, "b", 200));
        feed.ApplyEvent(FinalMt("u3", 3, "c", 100));
        feed.ApplyEvent(FinalMt("u4", 4, "d", 300));

        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(250.0, feed.MedianTtfaMs!.Value);
    }

    [Fact]
    public void MedianTtfaMs_SlidingWindow_KeepsLastTwentySamples()
    {
        LiveSubtitleFeedController feed = NewFeed();

        for (int sample = 1; sample <= 25; sample++)
        {
            feed.ApplyEvent(FinalMt(
                "u" + sample.ToString(CultureInfo.InvariantCulture),
                sample,
                "target",
                sample));
        }

        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(15.5, feed.MedianTtfaMs!.Value);
    }

    [Fact]
    public void TtsStatusLatency_AttachesToExistingItemAndUpdatesMedian()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalAsr("u1", 1, "Xin chào"));
        feed.ApplyEvent(FinalMtWithoutLatency("u1", 2, "Hello"));

        Assert.Null(feed.Items[0].Latency);

        feed.ApplyEvent(TtsStatusWithLatency("u1", 3, 612.5));

        Assert.NotNull(feed.Items[0].Latency);
        Assert.Equal(612.5, feed.Items[0].Latency!.TotalTtfaMs);
        Assert.NotNull(feed.LatestLatency);
        Assert.Equal(612.5, feed.LatestLatency!.TotalTtfaMs);
        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(612.5, feed.MedianTtfaMs!.Value);
    }

    [Fact]
    public void TtsStatusAndFinalMtLatency_SameUtterance_CountsOnce()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalAsr("u1", 1, "a"));
        feed.ApplyEvent(TtsStatusWithLatency("u1", 2, 500.0));
        feed.ApplyEvent(FinalMt("u1", 3, "b", 900.0));
        feed.ApplyEvent(TtsStatusWithLatency("u1", 4, 950.0));

        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(500.0, feed.MedianTtfaMs!.Value);
        Assert.Equal(950.0, feed.Items[0].Latency!.TotalTtfaMs);
        Assert.Equal(950.0, feed.LatestLatency!.TotalTtfaMs);
    }

    [Fact]
    public void TtsStatusLatency_WithoutMatchingItem_UpdatesLatestAndMedianWithoutCard()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(TtsStatusWithLatency("orphan", 1, 480.0));

        Assert.Empty(feed.Items);
        Assert.NotNull(feed.LatestLatency);
        Assert.Equal(480.0, feed.LatestLatency!.TotalTtfaMs);
        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(480.0, feed.MedianTtfaMs!.Value);
    }

    [Fact]
    public void Clear_ResetsFeedAndWindow_ButKeepsLatestTelemetry()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(Telemetry(2750.5));
        feed.ApplyEvent(FinalMt("u1", 1, "a", 500));
        Assert.NotNull(feed.MedianTtfaMs);

        feed.Clear();

        Assert.Empty(feed.Items);
        Assert.Null(feed.MedianTtfaMs);
        Assert.Null(feed.LatestLatency);
        Assert.NotNull(feed.LatestTelemetry);
        Assert.Equal(2750.5, feed.LatestTelemetry!.VramUsedMb);
    }

    [Fact]
    public void RaiseStateChanged_IsolatesThrowingListeners()
    {
        LiveSubtitleFeedController feed = NewFeed();
        int secondListenerCalls = 0;

        feed.StateChanged += () => throw new InvalidOperationException("broken listener");
        feed.StateChanged += () => secondListenerCalls++;

        feed.ApplyEvent(FinalAsr("u1", 1, "Xin chào"));

        Assert.Equal(1, secondListenerCalls);
        Assert.Single(feed.Items);
    }

    [Fact]
    public void FinalizedCount_CountsOnlyCompletedTranslations()
    {
        LiveSubtitleFeedController feed = NewFeed();

        feed.ApplyEvent(FinalAsr("u1", 1, "a"));
        feed.ApplyEvent(FinalMt("u1", 2, "b", 500));
        feed.ApplyEvent(FinalAsr("u2", 3, "c"));
        feed.ApplyEvent(FinalMt("u2", 4, "d", 500));
        feed.ApplyEvent(FinalAsr("u3", 5, "e"));
        feed.ApplyEvent(PartialMt("u3", 6, "f"));

        Assert.Equal(2, feed.FinalizedCount);

        feed.Clear();
        Assert.Equal(0, feed.FinalizedCount);
    }

    [Fact]
    public void MaxItems_BelowOne_IsClampedToOne()
    {
        LiveSubtitleFeedController feed = new(NullLogger<LiveSubtitleFeedController>.Instance, maxItems: 0);

        feed.ApplyEvent(FinalAsr("u1", 1, "a"));
        feed.ApplyEvent(FinalAsr("u2", 2, "b"));

        Assert.Equal(1, feed.MaxItems);
        SubtitleUtteranceItem item = Assert.Single(feed.Items);
        Assert.Equal("u2", item.UtteranceId);
    }

    [Fact]
    public void ApplyEvent_FinalMt_UpdatesLatestLatencyBreakdown()
    {
        LiveSubtitleFeedController feed = NewFeed();
        LatencyBreakdownDto latency = new()
        {
            CaptureMs = 32,
            AsrMs = 220,
            MtTtftMs = 195,
            TtsTtfaMs = 97,
            TotalTtfaMs = 544,
        };

        feed.ApplyEvent(new SidecarEventDto
        {
            EventType = SidecarEventType.FinalMt,
            Timestamp = FixedTimestamp,
            UtteranceId = "u1",
            Sequence = 1,
            SourceLang = LanguageCode.En,
            TargetLang = LanguageCode.Vi,
            TranslatedText = "Hello",
            IsFinal = true,
            Latency = latency,
        });

        Assert.Same(latency, feed.LatestLatency);
        Assert.NotNull(feed.MedianTtfaMs);
        Assert.Equal(544.0, feed.MedianTtfaMs!.Value);
    }

    [Fact]
    public void DisplayItems_DefaultsToNewestFirst_WhileItemsStayChronological()
    {
        LiveSubtitleFeedController feed = NewFeed();

        foreach (string id in new[] { "u1", "u2", "u3" })
        {
            feed.ApplyEvent(FinalAsr(id, 1, "nguồn " + id));
            feed.ApplyEvent(FinalMt(id, 2, "target " + id, 400));
        }

        Assert.True(feed.NewestFirst);
        Assert.Equal(["u1", "u2", "u3"], feed.Items.Select(item => item.UtteranceId));
        Assert.Equal(["u3", "u2", "u1"], feed.DisplayItems.Select(item => item.UtteranceId));
    }

    [Fact]
    public void ToggleSortOrder_FlipsToOldestFirstAndRaisesStateChanged()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalAsr("u1", 1, "a"));
        feed.ApplyEvent(FinalAsr("u2", 2, "b"));

        int notifications = 0;
        feed.StateChanged += () => notifications++;

        feed.ToggleSortOrder();

        Assert.False(feed.NewestFirst);
        Assert.Equal(["u1", "u2"], feed.DisplayItems.Select(item => item.UtteranceId));
        Assert.Equal(1, notifications);

        feed.ToggleSortOrder();

        Assert.True(feed.NewestFirst);
        Assert.Equal(["u2", "u1"], feed.DisplayItems.Select(item => item.UtteranceId));
        Assert.Equal(2, notifications);
    }

    [Fact]
    public void DisplayItems_EmptyFeed_IsEmptyInBothOrders()
    {
        LiveSubtitleFeedController feed = NewFeed();

        Assert.Empty(feed.DisplayItems);

        feed.ToggleSortOrder();

        Assert.Empty(feed.DisplayItems);
    }

    [Fact]
    public void EstimatedAudioLagMs_IsNullUntilTheFirstLatencyBreakdown()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(Tts(1.0, 1.5));

        Assert.Null(feed.EstimatedAudioLagMs);
    }

    [Fact]
    public void EstimatedAudioLagMs_AddsQueuedTtsAudioToTheLatestTtfa()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalMt("u1", 1, "a", 544));
        feed.ApplyEvent(Tts(1.1, 1.5));

        Assert.Equal(2044.0, feed.EstimatedAudioLagMs!.Value);
    }

    [Fact]
    public void EstimatedAudioLagMs_TracksTheNewestLatencyAndDrainsWithTheQueue()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalMt("u1", 1, "a", 544));
        feed.ApplyEvent(Tts(1.0, 0.5));
        Assert.Equal(1044.0, feed.EstimatedAudioLagMs!.Value);

        feed.ApplyEvent(FinalMt("u2", 2, "b", 610.25));
        feed.ApplyEvent(Tts(1.0, 0.0));

        Assert.Equal(610.25, feed.EstimatedAudioLagMs!.Value);
    }

    // ---------------------------------------------------------------- v1.6 flowing paragraphs

    [Fact]
    public void DocumentFlow_DefaultsToParagraphModeWithSourceToggleAndNotifies()
    {
        LiveSubtitleFeedController feed = NewFeed();
        int notifications = 0;
        feed.StateChanged += () => notifications++;

        Assert.True(feed.IsDocumentFlowMode);
        Assert.True(feed.ShowSourceParagraphs);
        Assert.Equal(6.0, LiveSubtitleFeedController.ParagraphBreakGapSeconds);
        Assert.Equal(420, LiveSubtitleFeedController.ParagraphSoftCharLimit);
        Assert.Empty(feed.Paragraphs);

        feed.SetDocumentFlowMode(false);
        Assert.False(feed.IsDocumentFlowMode);
        feed.ToggleSourceParagraphs();
        Assert.False(feed.ShowSourceParagraphs);
        feed.SetDocumentFlowMode(true);
        Assert.True(feed.IsDocumentFlowMode);
        Assert.Equal(3, notifications);
    }

    [Fact]
    public void Paragraphs_KeepContinuationsTogether_AndBreakOnGapOrLanguagePairChange()
    {
        LiveSubtitleFeedController feed = NewFeed();
        DateTimeOffset start = FixedTimestamp;

        feed.ApplyEvent(LineEvent("u1", 1, start, "One", "Một.", LanguageCode.En, LanguageCode.Vi));
        feed.ApplyEvent(LineEvent("u2", 2, start.AddSeconds(5.9), "Two", "Hai.", LanguageCode.En, LanguageCode.Vi));
        feed.ApplyEvent(LineEvent("u3", 3, start.AddSeconds(12.0), "Three", "Ba.", LanguageCode.En, LanguageCode.Vi));
        feed.ApplyEvent(LineEvent("u4", 4, start.AddSeconds(13.0), "四", "Four.", LanguageCode.Zh, LanguageCode.En));

        IReadOnlyList<TranscriptParagraph> paragraphs = feed.Paragraphs;

        Assert.Equal(3, paragraphs.Count);
        Assert.Equal([0, 1, 2], paragraphs.Select(paragraph => paragraph.ParagraphIndex));
        Assert.Equal(["u1", "u2"], paragraphs[0].Spans.Select(span => span.UtteranceId));
        Assert.Equal(["u3"], paragraphs[1].Spans.Select(span => span.UtteranceId));
        Assert.Equal(["u4"], paragraphs[2].Spans.Select(span => span.UtteranceId));
        Assert.Equal(start, paragraphs[0].StartedAt);
        Assert.Equal(LanguageCode.En, paragraphs[0].SourceLang);
        Assert.Equal(LanguageCode.Vi, paragraphs[0].TargetLang);
        Assert.Equal(LanguageCode.Zh, paragraphs[2].SourceLang);
        Assert.Equal(LanguageCode.En, paragraphs[2].TargetLang);
        Assert.Equal("Một.", paragraphs[0].Spans[0].TranslatedText);
        Assert.Equal("One", paragraphs[0].Spans[0].SourceText);
    }

    [Fact]
    public void Paragraphs_BreakAtSoftCharLimitOnlyAfterTerminalPunctuation()
    {
        string completedSentence = new string('a', 419) + ".";
        LiveSubtitleFeedController punctuated = NewFeed();
        punctuated.ApplyEvent(LineEvent("u1", 1, FixedTimestamp, "s1", completedSentence, LanguageCode.En, LanguageCode.Vi));
        punctuated.ApplyEvent(LineEvent("u2", 2, FixedTimestamp.AddSeconds(1), "s2", "Tiếp.", LanguageCode.En, LanguageCode.Vi));

        Assert.Equal(2, punctuated.Paragraphs.Count);

        string unfinishedClause = new string('b', 419) + ",";
        LiveSubtitleFeedController continuing = NewFeed();
        continuing.ApplyEvent(LineEvent("u1", 1, FixedTimestamp, "s1", unfinishedClause, LanguageCode.En, LanguageCode.Vi));
        continuing.ApplyEvent(LineEvent("u2", 2, FixedTimestamp.AddSeconds(1), "s2", "Tiếp.", LanguageCode.En, LanguageCode.Vi));

        Assert.Single(continuing.Paragraphs);
        Assert.Equal(2, continuing.Paragraphs[0].Spans.Count);
    }

    [Fact]
    public void Paragraphs_ActiveSpanTracksTheLatestStreamingUtterance()
    {
        LiveSubtitleFeedController feed = NewFeed();
        DateTimeOffset start = FixedTimestamp;

        feed.ApplyEvent(LineEvent(
            "u1", 1, start, "Nguồn 1", "Target 1.", LanguageCode.Vi, LanguageCode.En,
            isFinal: false, eventType: SidecarEventType.PartialMt));
        TranscriptSpan streamingFirst = Assert.Single(Assert.Single(feed.Paragraphs).Spans);
        Assert.True(streamingFirst.IsActive);
        Assert.False(streamingFirst.IsTranslationFinal);

        feed.ApplyEvent(LineEvent("u1", 2, start, "Nguồn 1", "Target 1.", LanguageCode.Vi, LanguageCode.En));
        feed.ApplyEvent(LineEvent(
            "u2", 3, start.AddSeconds(1), "Nguồn 2", "Target 2", LanguageCode.Vi, LanguageCode.En,
            isFinal: false, eventType: SidecarEventType.PartialMt));

        IReadOnlyList<TranscriptParagraph> paragraphs = feed.Paragraphs;
        Assert.Single(paragraphs);
        Assert.Equal(2, paragraphs[0].Spans.Count);
        Assert.False(paragraphs[0].Spans[0].IsActive);
        Assert.True(paragraphs[0].Spans[1].IsActive);
        Assert.True(paragraphs[0].Spans[0].IsTranslationFinal);
    }

    [Fact]
    public void Paragraphs_SpansCarrySourceFinalAndTranslationFinalFlags()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalAsr("u1", 1, "Nguồn"));
        feed.ApplyEvent(FinalMt("u1", 2, "Target", 500));

        TranscriptSpan span = Assert.Single(Assert.Single(feed.Paragraphs).Spans);
        Assert.Equal("Nguồn", span.SourceText);
        Assert.Equal("Target", span.TranslatedText);
        Assert.True(span.IsSourceFinal);
        Assert.True(span.IsTranslationFinal);
        Assert.False(span.IsActive);
    }

    [Fact]
    public void Clear_ResetsFlowingParagraphsAndActiveCaret()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(LineEvent(
            "u1", 1, FixedTimestamp, "Nguồn", "Draft", LanguageCode.Vi, LanguageCode.En,
            isFinal: false, eventType: SidecarEventType.PartialMt));
        Assert.Single(feed.Paragraphs);

        feed.Clear();

        Assert.Empty(feed.Paragraphs);
        Assert.Empty(feed.DisplayParagraphs);
    }

    [Fact]
    public void DisplayParagraphs_DefaultsToNewestParagraphFirst_WhileKeepingInnerSpanOrder()
    {
        LiveSubtitleFeedController feed = NewFeed();
        DateTimeOffset start = FixedTimestamp;

        feed.ApplyEvent(LineEvent("u1", 1, start, "First A", "Đoạn 1A.", LanguageCode.En, LanguageCode.Vi));
        feed.ApplyEvent(LineEvent("u2", 2, start.AddSeconds(1), "First B", "Đoạn 1B.", LanguageCode.En, LanguageCode.Vi));
        feed.ApplyEvent(LineEvent("u3", 3, start.AddSeconds(10), "Second", "Đoạn 2.", LanguageCode.En, LanguageCode.Vi));

        Assert.True(feed.NewestFirst);
        Assert.Equal([0, 1], feed.Paragraphs.Select(p => p.ParagraphIndex));
        Assert.Equal([1, 0], feed.DisplayParagraphs.Select(p => p.ParagraphIndex));
        Assert.Equal(["u3"], feed.DisplayParagraphs[0].Spans.Select(s => s.UtteranceId));
        Assert.Equal(["u1", "u2"], feed.DisplayParagraphs[1].Spans.Select(s => s.UtteranceId));

        feed.ToggleSortOrder();
        Assert.False(feed.NewestFirst);
        Assert.Equal([0, 1], feed.DisplayParagraphs.Select(p => p.ParagraphIndex));
    }

    // ---------------------------------------------------------------- live glossary drawer

    [Fact]
    public async Task InitializeAsync_LoadsEntriesFromSidecar()
    {
        RecordingSidecarApi api = new();
        api.Glossary = Payload(
            Entry("Kubernetes", "Kubernetes", notes: "DevOps"),
            Entry("SLO", "Cam kết mức dịch vụ", notes: null));
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.InitializeAsync();

        Assert.True(controller.IsInitialized);
        Assert.Equal(1, api.GetGlossaryCalls);
        Assert.Equal(["Kubernetes", "SLO"], controller.Entries.Select(entry => entry.SourceTerm));
        Assert.Null(controller.ErrorMessage);
    }

    [Fact]
    public async Task AddEntryAsync_TrimsAndReplacesCaseInsensitiveDuplicate_WithSinglePut()
    {
        RecordingSidecarApi api = new();
        api.Glossary = Payload(Entry("kubernetes", "K8s"));
        GlossaryDrawerController controller = NewGlossary(api);
        await controller.InitializeAsync();

        await controller.AddEntryAsync("  Kubernetes ", " Kubernetes ", LanguageCode.En, LanguageCode.Vi, "  ghi chú  ");

        GlossaryEntryDto stored = Assert.Single(controller.Entries);
        Assert.Equal("Kubernetes", stored.SourceTerm);
        Assert.Equal("Kubernetes", stored.TargetTerm);
        Assert.Equal("ghi chú", stored.Notes);
        Assert.Equal(1, api.UpdateGlossaryCalls);
        Assert.Single(api.PutPayloads[0].Entries);
        Assert.Equal("Đã lưu và áp dụng nóng thuật ngữ.", controller.StatusMessage);
    }

    [Fact]
    public async Task AddEntryAsync_InvalidInput_NeverCallsTheSidecar()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.AddEntryAsync("   ", "Target", LanguageCode.En, LanguageCode.Vi, null);
        Assert.False(string.IsNullOrWhiteSpace(controller.ErrorMessage));

        await controller.AddEntryAsync("Source", "   ", LanguageCode.En, LanguageCode.Vi, null);
        Assert.False(string.IsNullOrWhiteSpace(controller.ErrorMessage));

        await controller.AddEntryAsync("Source", "Target", LanguageCode.En, LanguageCode.Auto, null);
        Assert.False(string.IsNullOrWhiteSpace(controller.ErrorMessage));

        await controller.AddEntryAsync("Source", "Target", LanguageCode.En, LanguageCode.En, null);
        Assert.False(string.IsNullOrWhiteSpace(controller.ErrorMessage));

        Assert.Equal(0, api.UpdateGlossaryCalls);
        Assert.Empty(controller.Entries);
    }

    [Fact]
    public async Task AddEntryAsync_SidecarFailure_SetsVietnameseErrorAndKeepsEntries()
    {
        RecordingSidecarApi api = new();
        api.UpdateFailure = new SidecarApiException(
            HttpStatusCode.BadGateway,
            "api/glossary",
            "glossary store unavailable",
            "{}");
        api.Glossary = Payload(Entry("Kubernetes", "Kubernetes"));
        GlossaryDrawerController controller = NewGlossary(api);
        await controller.InitializeAsync();

        await controller.AddEntryAsync("SLO", "Cam kết mức dịch vụ", LanguageCode.En, LanguageCode.Vi, null);

        Assert.NotNull(controller.ErrorMessage);
        Assert.Contains("Không áp dụng được từ điển", controller.ErrorMessage!, StringComparison.Ordinal);
        Assert.Contains("glossary store unavailable", controller.ErrorMessage!, StringComparison.Ordinal);
        Assert.Equal(["Kubernetes"], controller.Entries.Select(entry => entry.SourceTerm));
        Assert.Null(controller.StatusMessage);
    }

    [Fact]
    public async Task RemoveEntryAsync_ByEntryWhileFiltered_RemovesTheClickedTerm()
    {
        RecordingSidecarApi api = new();
        api.Glossary = Payload(
            Entry("Kubernetes", "Kubernetes"),
            Entry("SLO", "Cam kết mức dịch vụ"));
        GlossaryDrawerController controller = NewGlossary(api);
        await controller.InitializeAsync();

        controller.SearchQuery = "kuber";
        GlossaryEntryDto filtered = Assert.Single(controller.FilteredEntries);

        await controller.RemoveEntryAsync(filtered);

        Assert.Equal(["SLO"], controller.Entries.Select(entry => entry.SourceTerm));
        Assert.Equal(1, api.UpdateGlossaryCalls);
        Assert.Single(api.PutPayloads[0].Entries);
    }

    [Fact]
    public async Task RemoveEntryAsync_WithInvalidIndex_ReportsErrorWithoutPut()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.RemoveEntryAsync(5);

        Assert.NotNull(controller.ErrorMessage);
        Assert.Equal(0, api.UpdateGlossaryCalls);
    }

    [Fact]
    public async Task ImportLinesAsync_ParsesBothSeparatorsAndSendsOnePut()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);
        const string raw = "Kubernetes = Kubernetes\nSLO => Cam kết mức dịch vụ\n\n# ghi chú bị bỏ qua\ndòng không hợp lệ";

        await controller.ImportLinesAsync(raw, LanguageCode.En, LanguageCode.Vi);

        Assert.Equal(1, api.UpdateGlossaryCalls);
        Assert.Equal(
            ["Kubernetes", "SLO"],
            controller.Entries.Select(entry => entry.SourceTerm));
        Assert.Equal("Cam kết mức dịch vụ", controller.Entries[1].TargetTerm);
        Assert.Contains("Đã nhập 2 thuật ngữ", controller.StatusMessage!, StringComparison.Ordinal);
        Assert.Contains("bỏ qua 1 dòng", controller.StatusMessage!, StringComparison.Ordinal);
    }

    [Fact]
    public async Task ImportLinesAsync_WithoutValidLines_ReportsErrorWithoutPut()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.ImportLinesAsync("# chỉ có ghi chú\ndòng không có dấu phân cách", LanguageCode.En, LanguageCode.Vi);

        Assert.NotNull(controller.ErrorMessage);
        Assert.Equal(0, api.UpdateGlossaryCalls);
        Assert.Empty(controller.Entries);
    }

    [Fact]
    public async Task FilteredEntries_MatchesEveryFieldCaseInsensitively()
    {
        RecordingSidecarApi api = new();
        api.Glossary = Payload(
            Entry("Kubernetes", "Kubernetes", notes: "DevOps"),
            Entry("SLO", "Cam kết mức dịch vụ", notes: "Vận hành"),
            Entry("Latency", "Độ trễ", notes: "Hiệu năng"));
        GlossaryDrawerController controller = NewGlossary(api);
        await controller.InitializeAsync();

        Assert.Equal(
            ["Kubernetes", "SLO", "Latency"],
            controller.FilteredEntries.Select(entry => entry.SourceTerm));

        controller.SearchQuery = "KUBER";
        Assert.Equal(["Kubernetes"], controller.FilteredEntries.Select(entry => entry.SourceTerm));

        controller.SearchQuery = "vận HÀNH";
        Assert.Equal(["SLO"], controller.FilteredEntries.Select(entry => entry.SourceTerm));

        controller.SearchQuery = "độ trễ";
        Assert.Equal(["Latency"], controller.FilteredEntries.Select(entry => entry.SourceTerm));

        controller.SearchQuery = string.Empty;
        Assert.Equal(
            ["Kubernetes", "SLO", "Latency"],
            controller.FilteredEntries.Select(entry => entry.SourceTerm));
    }

    [Fact]
    public async Task ClearAllAsync_SendsEmptyListAndReportsSuccess()
    {
        RecordingSidecarApi api = new();
        api.Glossary = Payload(Entry("Kubernetes", "Kubernetes"));
        GlossaryDrawerController controller = NewGlossary(api);
        await controller.InitializeAsync();

        await controller.ClearAllAsync();

        Assert.Equal(1, api.UpdateGlossaryCalls);
        Assert.Empty(api.PutPayloads[0].Entries);
        Assert.Empty(controller.Entries);
        Assert.Contains("Đã xóa toàn bộ", controller.StatusMessage!, StringComparison.Ordinal);
    }

    [Fact]
    public async Task AddProperNounsAsync_SplitsTrimsDedupesAndSendsSinglePut()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.AddProperNounsAsync(
            " Somchai Kittisak, Nattapong; nattapong\nPichaya \r\n",
            LanguageCode.Vi);

        Assert.Equal(1, api.UpdateGlossaryCalls);
        Assert.Equal(
            ["Somchai Kittisak", "Nattapong", "Pichaya"],
            controller.Entries.Select(entry => entry.SourceTerm));
        Assert.All(controller.Entries, entry =>
        {
            Assert.Equal(entry.SourceTerm, entry.TargetTerm);
            Assert.Equal(LanguageCode.Auto, entry.SourceLang);
            Assert.Equal(LanguageCode.Vi, entry.TargetLang);
            Assert.Equal("Tên riêng — giữ nguyên", entry.Notes);
        });
        Assert.Contains("Đã ghim 3 tên riêng", controller.StatusMessage!, StringComparison.Ordinal);
        Assert.Null(controller.ErrorMessage);
    }

    [Fact]
    public async Task AddProperNounsAsync_WithoutNames_ReportsErrorWithoutPut()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.AddProperNounsAsync(" , ; \r\n ", LanguageCode.En);

        Assert.NotNull(controller.ErrorMessage);
        Assert.Contains("tên riêng", controller.ErrorMessage!, StringComparison.Ordinal);
        Assert.Equal(0, api.UpdateGlossaryCalls);
        Assert.Empty(controller.Entries);
    }

    [Fact]
    public async Task AddProperNounsAsync_AutoTargetLanguage_ReportsErrorWithoutPut()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.AddProperNounsAsync("Somchai", LanguageCode.Auto);

        Assert.NotNull(controller.ErrorMessage);
        Assert.Contains("Tự nhận diện", controller.ErrorMessage!, StringComparison.Ordinal);
        Assert.Equal(0, api.UpdateGlossaryCalls);
        Assert.Empty(controller.Entries);
    }

    [Fact]
    public async Task AddProperNounsAsync_RepeatedPin_KeepsOneIdentityEntry()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);

        await controller.AddProperNounsAsync("Somchai", LanguageCode.Vi);
        await controller.AddProperNounsAsync("somchai", LanguageCode.Vi);

        GlossaryEntryDto entry = Assert.Single(controller.Entries);
        Assert.Equal("somchai", entry.SourceTerm);
        Assert.Equal("somchai", entry.TargetTerm);
        Assert.Equal(2, api.UpdateGlossaryCalls);
    }

    // ---------------------------------------------------------------- transcript download parsing

    [Fact]
    public void TryParseFormat_HandlesDefaultsAndRejectsUnsupportedValues()
    {
        Assert.True(TranscriptDownloadHelper.TryParseFormat(null, out TranscriptExportFormat nullFormat));
        Assert.Equal(TranscriptExportFormat.Txt, nullFormat);

        Assert.True(TranscriptDownloadHelper.TryParseFormat(string.Empty, out TranscriptExportFormat emptyFormat));
        Assert.Equal(TranscriptExportFormat.Txt, emptyFormat);

        Assert.True(TranscriptDownloadHelper.TryParseFormat("md", out TranscriptExportFormat mdFormat));
        Assert.Equal(TranscriptExportFormat.Md, mdFormat);

        Assert.True(TranscriptDownloadHelper.TryParseFormat("MD", out TranscriptExportFormat upperFormat));
        Assert.Equal(TranscriptExportFormat.Md, upperFormat);

        Assert.True(TranscriptDownloadHelper.TryParseFormat(" Srt ", out TranscriptExportFormat paddedFormat));
        Assert.Equal(TranscriptExportFormat.Srt, paddedFormat);

        Assert.False(TranscriptDownloadHelper.TryParseFormat("pdf", out _));
        Assert.False(TranscriptDownloadHelper.TryParseFormat("../etc", out _));
    }

    // ---------------------------------------------------------------- domain topics & term annotations

    [Fact]
    public async Task GlossaryDrawer_InitializeAndLoadTopic_PopulatesTopicsAndEntries()
    {
        RecordingSidecarApi api = new();
        GlossaryTopicDto cyber = new()
        {
            Id = "cybersecurity",
            Name = "An ninh mạng (Cybersecurity)",
            Description = "Thuật ngữ bảo mật.",
            TermCount = 2,
            Keywords = ["cybersecurity", "an ninh mang"],
        };
        api.Topics = new GlossaryTopicsResponse { Topics = [cyber] };
        api.Glossary = Payload(Entry("Somchai", "Somchai", "Tên riêng — giữ nguyên"));
        api.TopicEntries["cybersecurity"] =
        [
            Entry("Zero Trust", "Kiến trúc Không tin cậy (Zero Trust)", "Xác thực mọi truy cập."),
            Entry("Ransomware", "Mã độc tống tiền (Ransomware)", "Mã độc đòi tiền chuộc."),
        ];

        GlossaryDrawerController drawer = NewGlossary(api);
        await drawer.InitializeAsync();

        Assert.Single(drawer.Topics);
        Assert.Equal("cybersecurity", drawer.Topics[0].Id);

        await drawer.LoadTopicAsync("   ");
        Assert.NotNull(drawer.ErrorMessage);
        Assert.Empty(api.LoadTopicRequests);

        await drawer.LoadTopicAsync("cybersecurity", merge: true);
        Assert.Null(drawer.ErrorMessage);
        Assert.Equal("An ninh mạng (Cybersecurity)", drawer.ActiveTopicName);
        Assert.Equal(3, drawer.Entries.Count);
        Assert.Contains(drawer.Entries, entry => entry.SourceTerm == "Somchai");
        Assert.Contains(drawer.Entries, entry => entry.SourceTerm == "Zero Trust");
    }

    [Fact]
    public async Task GlossaryDrawer_GetUsedTerms_ReturnsOnlyMatchedTermsInFirstSeenOrder()
    {
        RecordingSidecarApi api = new()
        {
            Glossary = Payload(
                Entry("Phishing", "Tấn công giả mạo", "Không xuất hiện."),
                Entry("Zero Trust", "Kiến trúc Không tin cậy", "Xác thực mọi truy cập."),
                Entry("Ransomware", "Mã độc tống tiền", "Mã độc đòi tiền chuộc.")),
        };
        GlossaryDrawerController drawer = NewGlossary(api);
        await drawer.InitializeAsync();

        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(LineEvent(
            "u1",
            1,
            FixedTimestamp,
            "Ransomware incidents rose sharply this quarter.",
            "Các sự cố Mã độc tống tiền tăng mạnh trong quý này.",
            LanguageCode.En,
            LanguageCode.Vi));
        feed.ApplyEvent(LineEvent(
            "u2",
            2,
            FixedTimestamp.AddSeconds(5),
            "We need Zero Trust to block Ransomware.",
            "Chúng ta cần Kiến trúc Không tin cậy để chặn Mã độc tống tiền.",
            LanguageCode.En,
            LanguageCode.Vi));

        IReadOnlyList<UsedGlossaryTermAnnotation> used = drawer.GetUsedTerms(feed.Items);

        Assert.Equal(2, used.Count);
        Assert.Equal("Ransomware", used[0].SourceTerm);
        Assert.Equal(2, used[0].Occurrences);
        Assert.Equal("Zero Trust", used[1].SourceTerm);
        Assert.Equal(1, used[1].Occurrences);
        Assert.DoesNotContain(used, item => item.SourceTerm == "Phishing");
    }

    // ---------------------------------------------------------------- v1.7 multi-speaker & world languages

    [Fact]
    public void ApplyEvent_CopiesSpeakerAttributionAndOverlapFlagWithoutClearingOnLaterEvents()
    {
        LiveSubtitleFeedController feed = NewFeed();
        feed.ApplyEvent(FinalAsr("u1", 1, "Xin chào") with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Người nói 1",
            IsOverlappingSpeech = false,
        });
        SubtitleUtteranceItem item = Assert.Single(feed.Items);
        Assert.Equal("spk-1", item.SpeakerId);
        Assert.Equal("Người nói 1", item.SpeakerLabel);
        Assert.False(item.IsOverlappingSpeech);

        feed.ApplyEvent(FinalMt("u1", 2, "Hello", 500) with
        {
            SpeakerId = "spk-2",
            SpeakerLabel = "Người nói 2",
            IsOverlappingSpeech = true,
        });
        Assert.Equal("spk-2", item.SpeakerId);
        Assert.Equal("Người nói 2", item.SpeakerLabel);
        Assert.True(item.IsOverlappingSpeech);

        feed.ApplyEvent(PartialMt("u1", 3, "Hel") with
        {
            SpeakerId = null,
            SpeakerLabel = null,
            IsOverlappingSpeech = null,
        });
        Assert.Equal("spk-2", item.SpeakerId);
        Assert.Equal("Người nói 2", item.SpeakerLabel);
        Assert.True(item.IsOverlappingSpeech);

        feed.ApplyEvent(PartialMt("u2", 4, "Draft"));
        SubtitleUtteranceItem legacy = feed.Items[1];
        Assert.Null(legacy.SpeakerId);
        Assert.Null(legacy.SpeakerLabel);
        Assert.False(legacy.IsOverlappingSpeech);
    }

    [Fact]
    public void Paragraphs_BreakOnSpeakerChangeAndKeepSameSpeakerTogether()
    {
        LiveSubtitleFeedController feed = NewFeed();
        DateTimeOffset start = FixedTimestamp;
        feed.ApplyEvent(LineEvent("u1", 1, start, "One", "Một.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Người nói 1",
        });
        feed.ApplyEvent(LineEvent("u2", 2, start.AddSeconds(1), "Two", "Hai.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Người nói 1",
        });
        feed.ApplyEvent(LineEvent("u3", 3, start.AddSeconds(2), "Three", "Ba.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-2",
            SpeakerLabel = "Người nói 2",
        });
        feed.ApplyEvent(LineEvent("u4", 4, start.AddSeconds(3), "Four", "Bốn.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-2",
            SpeakerLabel = "Người nói 2",
        });

        IReadOnlyList<TranscriptParagraph> paragraphs = feed.Paragraphs;

        Assert.Equal(2, paragraphs.Count);
        Assert.Equal(["u1", "u2"], paragraphs[0].Spans.Select(span => span.UtteranceId));
        Assert.Equal(["u3", "u4"], paragraphs[1].Spans.Select(span => span.UtteranceId));
        Assert.Equal("spk-1", paragraphs[0].SpeakerId);
        Assert.Equal("Người nói 1", paragraphs[0].SpeakerLabel);
        Assert.Equal("spk-2", paragraphs[1].SpeakerId);
        Assert.Equal("Người nói 2", paragraphs[1].SpeakerLabel);
        Assert.All(paragraphs[0].Spans, span =>
        {
            Assert.Equal("spk-1", span.SpeakerId);
            Assert.Equal("Người nói 1", span.SpeakerLabel);
        });
        Assert.All(paragraphs[1].Spans, span => Assert.Equal("spk-2", span.SpeakerId));
    }

    [Fact]
    public void Paragraphs_KeepSpeakerlessLegacyEventsInOneParagraphAndBreakOnSpeakerTransition()
    {
        LiveSubtitleFeedController feed = NewFeed();
        DateTimeOffset start = FixedTimestamp;
        feed.ApplyEvent(LineEvent("u1", 1, start, "One", "Một.", LanguageCode.En, LanguageCode.Vi));
        feed.ApplyEvent(LineEvent("u2", 2, start.AddSeconds(1), "Two", "Hai.", LanguageCode.En, LanguageCode.Vi));

        Assert.Single(feed.Paragraphs);
        Assert.Null(feed.Paragraphs[0].SpeakerId);
        Assert.Null(feed.Paragraphs[0].SpeakerLabel);
        Assert.False(feed.Paragraphs[0].IsOverlappingSpeech);

        feed.ApplyEvent(LineEvent("u3", 3, start.AddSeconds(2), "Three", "Ba.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Người nói 1",
        });
        feed.ApplyEvent(LineEvent("u4", 4, start.AddSeconds(3), "Four", "Bốn.", LanguageCode.En, LanguageCode.Vi));

        IReadOnlyList<TranscriptParagraph> paragraphs = feed.Paragraphs;
        Assert.Equal(3, paragraphs.Count);
        Assert.Equal(["u1", "u2"], paragraphs[0].Spans.Select(span => span.UtteranceId));
        Assert.Equal(["u3"], paragraphs[1].Spans.Select(span => span.UtteranceId));
        Assert.Equal("spk-1", paragraphs[1].SpeakerId);
        Assert.Equal(["u4"], paragraphs[2].Spans.Select(span => span.UtteranceId));
        Assert.Null(paragraphs[2].SpeakerId);
        Assert.Null(paragraphs[2].Spans[0].SpeakerId);
    }

    [Fact]
    public void Paragraphs_PropagateOverlapFlagFromAnySpanAndResetForNextParagraph()
    {
        LiveSubtitleFeedController feed = NewFeed();
        DateTimeOffset start = FixedTimestamp;
        feed.ApplyEvent(LineEvent("u1", 1, start, "One", "Một.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Người nói 1",
            IsOverlappingSpeech = false,
        });
        feed.ApplyEvent(LineEvent("u2", 2, start.AddSeconds(1), "Two", "Hai.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-1",
            SpeakerLabel = "Người nói 1",
            IsOverlappingSpeech = true,
        });
        feed.ApplyEvent(LineEvent("u3", 3, start.AddSeconds(2), "Three", "Ba.", LanguageCode.En, LanguageCode.Vi) with
        {
            SpeakerId = "spk-2",
            SpeakerLabel = "Người nói 2",
            IsOverlappingSpeech = false,
        });

        IReadOnlyList<TranscriptParagraph> paragraphs = feed.Paragraphs;

        Assert.Equal(2, paragraphs.Count);
        Assert.True(paragraphs[0].IsOverlappingSpeech);
        Assert.Equal([false, true], paragraphs[0].Spans.Select(span => span.IsOverlappingSpeech));
        Assert.False(paragraphs[1].IsOverlappingSpeech);
        Assert.False(paragraphs[1].Spans[0].IsOverlappingSpeech);
    }

    [Fact]
    public async Task GlossaryDrawer_AcceptsWorldLanguagePairsAndRejectsAutoTarget()
    {
        RecordingSidecarApi api = new();
        GlossaryDrawerController controller = NewGlossary(api);
        await controller.InitializeAsync();

        await controller.AddEntryAsync(
            "Zero Trust",
            "Zero Trust",
            LanguageCode.Ja,
            LanguageCode.Ru,
            "Thuật ngữ bảo mật");
        await controller.AddEntryAsync("Độ trễ", "Latency", LanguageCode.Auto, LanguageCode.Fr, null);

        Assert.Equal(2, api.UpdateGlossaryCalls);
        Assert.Equal(2, controller.Entries.Count);
        Assert.Equal(LanguageCode.Ja, controller.Entries[0].SourceLang);
        Assert.Equal(LanguageCode.Ru, controller.Entries[0].TargetLang);
        Assert.Equal(LanguageCode.Auto, controller.Entries[1].SourceLang);
        Assert.Equal(LanguageCode.Fr, controller.Entries[1].TargetLang);

        await controller.AddEntryAsync("Bad", "Bad", LanguageCode.En, LanguageCode.Auto, null);
        Assert.Equal(2, api.UpdateGlossaryCalls);
        Assert.False(string.IsNullOrWhiteSpace(controller.ErrorMessage));
    }

    // ---------------------------------------------------------------- fixtures

    private static LiveSubtitleFeedController NewFeed()
        => new(NullLogger<LiveSubtitleFeedController>.Instance);

    private static GlossaryDrawerController NewGlossary(ISidecarApiClient api)
        => new(api, NullLogger<GlossaryDrawerController>.Instance);

    private static SidecarEventDto LineEvent(
        string? id,
        int sequence,
        DateTimeOffset timestamp,
        string source,
        string translated,
        LanguageCode sourceLang,
        LanguageCode targetLang,
        bool isFinal = true,
        SidecarEventType? eventType = null) => new()
    {
        EventType = eventType ?? SidecarEventType.FinalMt,
        Timestamp = timestamp,
        UtteranceId = id,
        Sequence = sequence,
        SourceLang = sourceLang,
        TargetLang = targetLang,
        SourceText = source,
        TranslatedText = translated,
        IsFinal = isFinal,
    };

    private static SidecarEventDto PartialAsr(string? id, int sequence, string text) => new()
    {
        EventType = SidecarEventType.PartialAsr,
        Timestamp = FixedTimestamp,
        UtteranceId = id,
        Sequence = sequence,
        SourceLang = LanguageCode.Vi,
        TargetLang = LanguageCode.En,
        SourceText = text,
        IsFinal = false,
    };

    private static SidecarEventDto FinalAsr(string? id, int sequence, string text) => new()
    {
        EventType = SidecarEventType.FinalAsr,
        Timestamp = FixedTimestamp,
        UtteranceId = id,
        Sequence = sequence,
        SourceLang = LanguageCode.Vi,
        TargetLang = LanguageCode.En,
        SourceText = text,
        IsFinal = true,
    };

    private static SidecarEventDto PartialMt(string? id, int sequence, string translated) => new()
    {
        EventType = SidecarEventType.PartialMt,
        Timestamp = FixedTimestamp,
        UtteranceId = id,
        Sequence = sequence,
        TargetLang = LanguageCode.En,
        TranslatedText = translated,
        IsFinal = false,
    };

    private static SidecarEventDto FinalMt(string? id, int sequence, string translated, double totalTtfaMs) => new()
    {
        EventType = SidecarEventType.FinalMt,
        Timestamp = FixedTimestamp,
        UtteranceId = id,
        Sequence = sequence,
        TargetLang = LanguageCode.En,
        TranslatedText = translated,
        IsFinal = true,
        Latency = new LatencyBreakdownDto
        {
            CaptureMs = 32,
            AsrMs = 220,
            MtTtftMs = totalTtfaMs - 350,
            TtsTtfaMs = 98,
            TotalTtfaMs = totalTtfaMs,
        },
    };

    private static SidecarEventDto FinalMtWithoutLatency(string? id, int sequence, string translated) => new()
    {
        EventType = SidecarEventType.FinalMt,
        Timestamp = FixedTimestamp,
        UtteranceId = id,
        Sequence = sequence,
        TargetLang = LanguageCode.En,
        TranslatedText = translated,
        IsFinal = true,
    };

    private static SidecarEventDto TtsStatusWithLatency(string? id, int sequence, double totalTtfaMs) => new()
    {
        EventType = SidecarEventType.TtsStatus,
        Timestamp = FixedTimestamp,
        UtteranceId = id,
        Sequence = sequence,
        Latency = new LatencyBreakdownDto
        {
            CaptureMs = 32,
            AsrMs = 260,
            MtTtftMs = 94,
            TtsTtfaMs = totalTtfaMs - 386,
            TotalTtfaMs = totalTtfaMs,
        },
    };

    private static SidecarEventDto Ducking(bool active) => new()
    {
        EventType = SidecarEventType.DuckingState,
        Timestamp = FixedTimestamp,
        Sequence = 1,
        DuckingActive = active,
    };

    private static SidecarEventDto Tts(double speed, double queueSeconds) => new()
    {
        EventType = SidecarEventType.TtsStatus,
        Timestamp = FixedTimestamp,
        Sequence = 2,
        TtsSpeedMultiplier = speed,
        TtsQueueSeconds = queueSeconds,
    };

    private static SidecarEventDto Telemetry(double sample) => new()
    {
        EventType = SidecarEventType.Telemetry,
        Timestamp = FixedTimestamp,
        Sequence = 3,
        Telemetry = new TelemetrySnapshotDto
        {
            Timestamp = FixedTimestamp,
            GpuName = "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
            VramUsedMb = sample,
            VramTotalMb = 6144,
            VramBudgetMb = 4800,
            CpuPercent = 31.5,
            RamUsedGb = 7.4,
            RamTotalGb = 15.71,
        },
    };

    private static GlossaryEntryDto Entry(string source, string target, string? notes = null) => new()
    {
        SourceTerm = source,
        TargetTerm = target,
        SourceLang = LanguageCode.En,
        TargetLang = LanguageCode.Vi,
        Notes = notes,
    };

    private static GlossaryPayload Payload(params GlossaryEntryDto[] entries) => new() { Entries = entries };

    private sealed class RecordingSidecarApi : ISidecarApiClient
    {
        public GlossaryPayload Glossary { get; set; } = new() { Entries = [] };

        public GlossaryTopicsResponse Topics { get; set; } = new() { Topics = [] };

        public Dictionary<string, IReadOnlyList<GlossaryEntryDto>> TopicEntries { get; } = new(StringComparer.OrdinalIgnoreCase);

        public List<LoadGlossaryTopicRequest> LoadTopicRequests { get; } = [];

        public List<GlossaryPayload> PutPayloads { get; } = [];

        public int GetGlossaryCalls { get; private set; }

        public int UpdateGlossaryCalls => PutPayloads.Count;

        public Exception? UpdateFailure { get; set; }

        public Task<GlossaryPayload> GetGlossaryAsync(CancellationToken cancellationToken = default)
        {
            GetGlossaryCalls++;
            return Task.FromResult(Glossary);
        }

        public Task<GlossaryPayload> UpdateGlossaryAsync(
            GlossaryPayload payload,
            CancellationToken cancellationToken = default)
        {
            PutPayloads.Add(payload);

            if (UpdateFailure is not null)
            {
                return Task.FromException<GlossaryPayload>(UpdateFailure);
            }

            Glossary = payload;
            return Task.FromResult(payload);
        }

        public Task<GlossaryTopicsResponse> GetGlossaryTopicsAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(Topics);

        public Task<LoadGlossaryTopicResponse> LoadGlossaryTopicAsync(
            LoadGlossaryTopicRequest request,
            CancellationToken cancellationToken = default)
        {
            LoadTopicRequests.Add(request);
            GlossaryTopicDto topic = Topics.Topics.FirstOrDefault(item =>
                string.Equals(item.Id, request.Topic, StringComparison.OrdinalIgnoreCase))
                ?? new GlossaryTopicDto
                {
                    Id = request.Topic,
                    Name = request.Topic,
                    Description = string.Empty,
                    TermCount = 0,
                };
            IReadOnlyList<GlossaryEntryDto> incoming = TopicEntries.TryGetValue(topic.Id, out IReadOnlyList<GlossaryEntryDto>? entries)
                ? entries
                : [];
            List<GlossaryEntryDto> merged = request.Merge ? [.. Glossary.Entries] : [];
            int added = 0;
            foreach (GlossaryEntryDto entry in incoming)
            {
                if (!merged.Any(existing =>
                    string.Equals(existing.SourceTerm, entry.SourceTerm, StringComparison.OrdinalIgnoreCase)))
                {
                    merged.Add(entry);
                    added++;
                }
            }

            Glossary = new GlossaryPayload { Entries = merged };
            return Task.FromResult(new LoadGlossaryTopicResponse
            {
                Topic = topic,
                Entries = merged,
                AddedCount = added,
            });
        }

        public Task<HealthResponse> GetHealthAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new HealthResponse
            {
                Status = "ok",
                SidecarVersion = "0.1.0",
                SessionState = SessionState.Idle,
                LlamaServerReady = true,
                LoadedModels = new LoadedModelsDto(),
                Telemetry = new TelemetrySnapshotDto
                {
                    Timestamp = FixedTimestamp,
                    GpuName = "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
                    VramUsedMb = 0,
                    VramTotalMb = 6144,
                    VramBudgetMb = 4800,
                    CpuPercent = 0,
                    RamUsedGb = 0,
                    RamTotalGb = 15.71,
                },
            });

        public Task<AudioDevicesResponse> GetAudioDevicesAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new AudioDevicesResponse { Inputs = [], Outputs = [] });

        public Task<AudioProcessesResponse> GetAudioProcessesAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new AudioProcessesResponse { Processes = [] });

        public Task<SessionStatusResponse> GetSessionStatusAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(SessionStatus(SessionState.Idle));

        public Task<SessionStatusResponse> StartSessionAsync(
            SessionConfigDto config,
            CancellationToken cancellationToken = default)
            => Task.FromResult(SessionStatus(SessionState.Running));

        public Task<SessionStatusResponse> StopSessionAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(SessionStatus(SessionState.Idle));

        public Task<SessionStatusResponse> UpdateSessionConfigAsync(
            SessionConfigDto config,
            CancellationToken cancellationToken = default)
            => Task.FromResult(SessionStatus(SessionState.Running));

        public Task<SessionStatusResponse> CancelCurrentUtteranceAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(SessionStatus(SessionState.Running));

        public Task<TtsVoicesResponse> GetTtsVoicesAsync(CancellationToken cancellationToken = default)
            => Task.FromResult(new TtsVoicesResponse { Voices = [] });

        public Task<TranscriptExportFile> ExportTranscriptAsync(
            TranscriptExportFormat format,
            CancellationToken cancellationToken = default)
            => Task.FromResult(new TranscriptExportFile(
                [],
                "text/plain; charset=utf-8",
                "transcript.txt"));

        private static SessionStatusResponse SessionStatus(SessionState state) => new()
        {
            State = state,
            SessionId = "sess-test",
            Config = new SessionConfigDto
            {
                SourceMode = AudioSourceMode.ProcessLoopback,
                TargetProcessPid = 1,
                InputDeviceId = 1,
                OutputDeviceId = 1,
                SourceLang = LanguageCode.En,
                TargetLang = LanguageCode.Vi,
                SpeedMode = SpeedMode.UltraFast,
                AutoDuckingEnabled = true,
                DuckingLevel = 0.3,
                AdaptiveSpeedEnabled = true,
            },
            StartedAt = FixedTimestamp,
        };
    }
}
