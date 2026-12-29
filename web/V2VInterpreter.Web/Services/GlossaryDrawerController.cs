using System.Text.RegularExpressions;
using Microsoft.Extensions.Logging;
using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>One glossary entry that actually appeared in the current session's transcript.</summary>
public sealed record UsedGlossaryTermAnnotation
{
    public required string SourceTerm { get; init; }

    public required string TargetTerm { get; init; }

    public string? Notes { get; init; }

    public required int Occurrences { get; init; }
}

/// <summary>
/// Circuit-scoped state of the live glossary drawer. Owns the full editable list, validates every
/// mutation locally (no wasted REST calls), deduplicates case-insensitively per
/// <c>(sourceTerm, sourceLang, targetLang)</c> and hot-pushes the list through
/// <c>PUT /api/glossary</c> so ASR biasing and MT prompts pick it up during the meeting.
/// </summary>
public sealed class GlossaryDrawerController
{
    private const string EmptySourceTermError = "Thuật ngữ nguồn không được để trống.";
    private const string EmptyTargetTermError = "Bản dịch chuẩn không được để trống.";
    private const string AutoTargetError = "Ngôn ngữ đích không được là \"Tự nhận diện\".";
    private const string SameLanguageError = "Ngôn ngữ nguồn và ngôn ngữ đích phải khác nhau.";
    private const string InvalidIndexError = "Thuật ngữ cần xóa không còn tồn tại trong danh sách.";
    private const string NoValidLinesError =
        "Không tìm thấy dòng thuật ngữ hợp lệ. Hãy dùng dạng \"nguồn = đích\" hoặc \"nguồn => đích\".";
    private const string NoProperNounsError =
        "Không tìm thấy tên riêng hợp lệ. Hãy nhập các tên cách nhau bởi dấu phẩy hoặc xuống dòng.";
    private const string ProperNounNotes = "Tên riêng — giữ nguyên";
    private const string EmptyTopicError = "Vui lòng chọn hoặc nhập tên chủ đề từ điển trước khi nạp.";

    private static readonly char[] ProperNounSeparators = [',', ';', '\r', '\n'];
    private static readonly Regex CjkRegex = new(@"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", RegexOptions.Compiled);

    private readonly ISidecarApiClient _api;
    private readonly ILogger<GlossaryDrawerController> _logger;
    private readonly List<GlossaryEntryDto> _entries = [];
    private readonly List<GlossaryTopicDto> _topics = [];
    private string _searchQuery = string.Empty;

    public GlossaryDrawerController(ISidecarApiClient api, ILogger<GlossaryDrawerController> logger)
    {
        ArgumentNullException.ThrowIfNull(api);
        ArgumentNullException.ThrowIfNull(logger);

        _api = api;
        _logger = logger;
    }

    /// <summary>Raised after every observable mutation so components can rerender.</summary>
    public event Action? StateChanged;

    /// <summary>Every glossary term currently known by the drawer.</summary>
    public IReadOnlyList<GlossaryEntryDto> Entries => _entries;

    /// <summary>Available curated domain glossary topics discovered by the sidecar.</summary>
    public IReadOnlyList<GlossaryTopicDto> Topics => _topics;

    /// <summary>Display name of the last domain topic loaded into the session, if any.</summary>
    public string? ActiveTopicName { get; private set; }

    /// <summary>Case-insensitive filter applied to <see cref="FilteredEntries"/>.</summary>
    public string SearchQuery
    {
        get => _searchQuery;
        set => _searchQuery = value ?? string.Empty;
    }

    /// <summary>Terms matching <see cref="SearchQuery"/> on source term, target term or notes.</summary>
    public IReadOnlyList<GlossaryEntryDto> FilteredEntries
    {
        get
        {
            string query = _searchQuery.Trim();
            if (query.Length == 0)
            {
                return _entries;
            }

            return _entries
                .Where(entry => Contains(entry.SourceTerm, query)
                    || Contains(entry.TargetTerm, query)
                    || Contains(entry.Notes, query))
                .ToList();
        }
    }

    /// <summary>True while a sidecar REST call is in flight.</summary>
    public bool IsBusy { get; private set; }

    /// <summary>True once the glossary was loaded at least once from the sidecar.</summary>
    public bool IsInitialized { get; private set; }

    /// <summary>Informational message for the operator (Vietnamese).</summary>
    public string? StatusMessage { get; private set; }

    /// <summary>Actionable error message for the operator (Vietnamese).</summary>
    public string? ErrorMessage { get; private set; }

    /// <summary>Loads the current glossary from <c>GET /api/glossary</c>.</summary>
    public async Task InitializeAsync(CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        IsBusy = true;
        ErrorMessage = null;
        RaiseStateChanged();

        try
        {
            GlossaryPayload payload = await _api.GetGlossaryAsync(cancellationToken).ConfigureAwait(false);
            ReplaceEntries(payload.Entries);
            await LoadTopicsSafelyAsync(cancellationToken).ConfigureAwait(false);
            IsInitialized = true;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không tải được từ điển chuyên ngành từ AI Engine: " + Describe(ex);
            _logger.LogWarning(ex, "Tải từ điển chuyên ngành từ Sidecar thất bại.");
        }
        finally
        {
            IsBusy = false;
            RaiseStateChanged();
        }
    }

    /// <summary>Adds (or replaces) one term and hot-applies the whole list through <c>PUT /api/glossary</c>.</summary>
    public async Task AddEntryAsync(
        string sourceTerm,
        string targetTerm,
        LanguageCode sourceLang,
        LanguageCode targetLang,
        string? notes,
        CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        string source = (sourceTerm ?? string.Empty).Trim();
        string target = (targetTerm ?? string.Empty).Trim();
        string? trimmedNotes = string.IsNullOrWhiteSpace(notes) ? null : notes.Trim();

        string? validationError = ValidateTermPair(source, target, sourceLang, targetLang);
        if (validationError is not null)
        {
            ErrorMessage = validationError;
            RaiseStateChanged();
            return;
        }

        List<GlossaryEntryDto> draft = [.. _entries];
        GlossaryEntryDto entry = new()
        {
            SourceTerm = source,
            TargetTerm = target,
            SourceLang = sourceLang,
            TargetLang = targetLang,
            Notes = trimmedNotes,
        };

        RemoveEquivalent(draft, entry);
        draft.Add(entry);

        await SaveAsync(draft, "Đã lưu và áp dụng nóng thuật ngữ.", cancellationToken).ConfigureAwait(false);
    }

    /// <summary>
    /// Pins a comma/semicolon/newline separated list of proper nouns as identity glossary entries
    /// (<c>Name → Name</c>, source language <see cref="LanguageCode.Auto"/>) so ASR biasing and the
    /// MT sentinel shield keep participant names verbatim, then hot-applies them with one PUT.
    /// </summary>
    public async Task AddProperNounsAsync(
        string rawNames,
        LanguageCode targetLang,
        CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        if (targetLang == LanguageCode.Auto)
        {
            ErrorMessage = AutoTargetError;
            RaiseStateChanged();
            return;
        }

        List<string> names = [];
        HashSet<string> seen = new(StringComparer.OrdinalIgnoreCase);
        foreach (string rawName in (rawNames ?? string.Empty).Split(ProperNounSeparators))
        {
            string name = rawName.Trim();
            if (name.Length == 0 || !seen.Add(name))
            {
                continue;
            }

            names.Add(name);
        }

        if (names.Count == 0)
        {
            ErrorMessage = NoProperNounsError;
            RaiseStateChanged();
            return;
        }

        List<GlossaryEntryDto> draft = [.. _entries];
        foreach (string name in names)
        {
            GlossaryEntryDto entry = new()
            {
                SourceTerm = name,
                TargetTerm = name,
                SourceLang = LanguageCode.Auto,
                TargetLang = targetLang,
                Notes = ProperNounNotes,
            };

            RemoveEquivalent(draft, entry);
            draft.Add(entry);
        }

        await SaveAsync(
                draft,
                $"Đã ghim {names.Count} tên riêng (giữ nguyên khi dịch).",
                cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>Removes the entry at <paramref name="index"/> and hot-applies the new list.</summary>
    public Task RemoveEntryAsync(int index, CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return Task.CompletedTask;
        }

        if (index < 0 || index >= _entries.Count)
        {
            ErrorMessage = InvalidIndexError;
            RaiseStateChanged();
            return Task.CompletedTask;
        }

        List<GlossaryEntryDto> draft = [.. _entries];
        GlossaryEntryDto removed = draft[index];
        draft.RemoveAt(index);

        return SaveAsync(draft, $"Đã xóa thuật ngữ \"{removed.SourceTerm}\".", cancellationToken);
    }

    /// <summary>Removes the exact instance the operator clicked, safe while the list is filtered.</summary>
    public Task RemoveEntryAsync(GlossaryEntryDto entry, CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(entry);

        if (IsBusy)
        {
            return Task.CompletedTask;
        }

        int index = -1;
        for (int i = 0; i < _entries.Count; i++)
        {
            if (ReferenceEquals(_entries[i], entry))
            {
                index = i;
                break;
            }
        }

        if (index < 0)
        {
            index = _entries.IndexOf(entry);
        }

        return RemoveEntryAsync(index, cancellationToken);
    }

    /// <summary>Parses many <c>source = target</c> / <c>source =&gt; target</c> lines and hot-applies them with one PUT.</summary>
    public async Task ImportLinesAsync(
        string rawText,
        LanguageCode sourceLang,
        LanguageCode targetLang,
        CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        string? pairError = ValidateLanguagePair(sourceLang, targetLang);
        if (pairError is not null)
        {
            ErrorMessage = pairError;
            RaiseStateChanged();
            return;
        }

        List<GlossaryEntryDto> draft = [.. _entries];
        int added = 0;
        int skipped = 0;

        string[] lines = (rawText ?? string.Empty).Split('\n');
        foreach (string rawLine in lines)
        {
            string line = rawLine.Trim();
            if (line.Length == 0 || line.StartsWith('#'))
            {
                continue;
            }

            if (!TrySplitLine(line, out string source, out string target))
            {
                skipped++;
                continue;
            }

            GlossaryEntryDto entry = new()
            {
                SourceTerm = source,
                TargetTerm = target,
                SourceLang = sourceLang,
                TargetLang = targetLang,
                Notes = null,
            };

            RemoveEquivalent(draft, entry);
            draft.Add(entry);
            added++;
        }

        if (added == 0)
        {
            ErrorMessage = NoValidLinesError;
            RaiseStateChanged();
            return;
        }

        string message = skipped > 0
            ? $"Đã nhập {added} thuật ngữ (bỏ qua {skipped} dòng không hợp lệ)."
            : $"Đã nhập {added} thuật ngữ.";

        await SaveAsync(draft, message, cancellationToken).ConfigureAwait(false);
    }

    /// <summary>Loads one curated domain glossary pack into the session with 1 click.</summary>
    public async Task LoadTopicAsync(
        string topicQuery,
        bool merge = true,
        CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return;
        }

        string cleaned = (topicQuery ?? string.Empty).Trim();
        if (cleaned.Length == 0)
        {
            ErrorMessage = EmptyTopicError;
            RaiseStateChanged();
            return;
        }

        IsBusy = true;
        ErrorMessage = null;
        RaiseStateChanged();

        try
        {
            LoadGlossaryTopicResponse response = await _api
                .LoadGlossaryTopicAsync(
                    new LoadGlossaryTopicRequest { Topic = cleaned, Merge = merge },
                    cancellationToken)
                .ConfigureAwait(false);

            ReplaceEntries(response.Entries);
            ActiveTopicName = response.Topic.Name;
            IsInitialized = true;
            StatusMessage = merge
                ? $"Đã nạp chủ đề \"{response.Topic.Name}\" (thêm {response.AddedCount} mục, tổng {response.Entries.Count} thuật ngữ)."
                : $"Đã thay thế bằng chủ đề \"{response.Topic.Name}\" ({response.Entries.Count} thuật ngữ).";
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không nạp được bộ từ điển chủ đề: " + Describe(ex);
            _logger.LogWarning(ex, "Nạp từ điển theo chủ đề thất bại.");
        }
        finally
        {
            IsBusy = false;
            RaiseStateChanged();
        }
    }

    /// <summary>
    /// Returns only the active glossary entries that actually appeared in the current session's
    /// utterances, ordered by first appearance with occurrence counts.
    /// </summary>
    public IReadOnlyList<UsedGlossaryTermAnnotation> GetUsedTerms(
        IEnumerable<SubtitleUtteranceItem> utterances)
    {
        ArgumentNullException.ThrowIfNull(utterances);

        if (_entries.Count == 0)
        {
            return [];
        }

        List<SubtitleUtteranceItem> items = utterances as List<SubtitleUtteranceItem> ?? [.. utterances];
        if (items.Count == 0)
        {
            return [];
        }

        List<GlossaryEntryDto> uniqueEntries = [];
        HashSet<(string Source, string Target)> seen = [];
        foreach (GlossaryEntryDto entry in _entries)
        {
            string source = entry.SourceTerm.Trim();
            string target = entry.TargetTerm.Trim();
            if (source.Length == 0 || target.Length == 0)
            {
                continue;
            }

            if (seen.Add((source.ToLowerInvariant(), target.ToLowerInvariant())))
            {
                uniqueEntries.Add(entry);
            }
        }

        Dictionary<int, int> firstSeen = [];
        Dictionary<int, int> counts = [];

        for (int itemIndex = 0; itemIndex < items.Count; itemIndex++)
        {
            SubtitleUtteranceItem item = items[itemIndex];
            for (int entryIndex = 0; entryIndex < uniqueEntries.Count; entryIndex++)
            {
                GlossaryEntryDto entry = uniqueEntries[entryIndex];
                bool matched = TermOccursInText(entry.SourceTerm, item.SourceText)
                    || TermOccursInText(entry.TargetTerm, item.TranslatedText)
                    || TermOccursInText(entry.SourceTerm, item.TranslatedText);

                if (!matched)
                {
                    continue;
                }

                firstSeen.TryAdd(entryIndex, itemIndex);
                counts[entryIndex] = counts.TryGetValue(entryIndex, out int current) ? current + 1 : 1;
            }
        }

        if (firstSeen.Count == 0)
        {
            return [];
        }

        return firstSeen
            .OrderBy(pair => pair.Value)
            .ThenBy(pair => pair.Key)
            .Select(pair =>
            {
                GlossaryEntryDto entry = uniqueEntries[pair.Key];
                return new UsedGlossaryTermAnnotation
                {
                    SourceTerm = entry.SourceTerm.Trim(),
                    TargetTerm = entry.TargetTerm.Trim(),
                    Notes = string.IsNullOrWhiteSpace(entry.Notes) ? null : entry.Notes.Trim(),
                    Occurrences = counts[pair.Key],
                };
            })
            .ToList();
    }

    /// <summary>Empties the glossary and hot-applies the empty list.</summary>
    public Task ClearAllAsync(CancellationToken cancellationToken = default)
    {
        if (IsBusy)
        {
            return Task.CompletedTask;
        }

        return SaveAsync([], "Đã xóa toàn bộ từ điển chuyên ngành.", cancellationToken);
    }

    private async Task SaveAsync(
        IReadOnlyList<GlossaryEntryDto> entries,
        string successMessage,
        CancellationToken cancellationToken)
    {
        IsBusy = true;
        ErrorMessage = null;
        RaiseStateChanged();

        try
        {
            GlossaryPayload response = await _api
                .UpdateGlossaryAsync(new GlossaryPayload { Entries = entries }, cancellationToken)
                .ConfigureAwait(false);

            ReplaceEntries(response.Entries);
            IsInitialized = true;
            StatusMessage = successMessage;
        }
        catch (Exception ex) when (IsSidecarFailure(ex))
        {
            ErrorMessage = "Không áp dụng được từ điển chuyên ngành: " + Describe(ex);
            _logger.LogWarning(ex, "Áp dụng nóng từ điển chuyên ngành thất bại.");
        }
        finally
        {
            IsBusy = false;
            RaiseStateChanged();
        }
    }

    private async Task LoadTopicsSafelyAsync(CancellationToken cancellationToken)
    {
        try
        {
            GlossaryTopicsResponse response = await _api
                .GetGlossaryTopicsAsync(cancellationToken)
                .ConfigureAwait(false);
            _topics.Clear();
            if (response.Topics is not null)
            {
                _topics.AddRange(response.Topics);
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Không tải được danh sách chủ đề từ điển; giữ chế độ nhập tay.");
        }
    }

    private static bool TermOccursInText(string term, string? text)
    {
        string cleaned = (term ?? string.Empty).Trim();
        if (cleaned.Length == 0 || string.IsNullOrWhiteSpace(text))
        {
            return false;
        }

        if (CjkRegex.IsMatch(cleaned))
        {
            return text.Contains(cleaned, StringComparison.OrdinalIgnoreCase);
        }

        string pattern = $"(?<![\\p{{L}}\\p{{N}}_]){Regex.Escape(cleaned)}(?![\\p{{L}}\\p{{N}}_])";
        return Regex.IsMatch(text, pattern, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    }

    private void ReplaceEntries(IReadOnlyList<GlossaryEntryDto> entries)
    {
        _entries.Clear();
        _entries.AddRange(entries);
    }

    private static void RemoveEquivalent(List<GlossaryEntryDto> entries, GlossaryEntryDto candidate)
    {
        entries.RemoveAll(entry =>
            string.Equals(entry.SourceTerm, candidate.SourceTerm, StringComparison.OrdinalIgnoreCase)
            && entry.SourceLang == candidate.SourceLang
            && entry.TargetLang == candidate.TargetLang);
    }

    private static bool Contains(string? value, string query)
        => value is not null && value.Contains(query, StringComparison.OrdinalIgnoreCase);

    private static string? ValidateTermPair(
        string sourceTerm,
        string targetTerm,
        LanguageCode sourceLang,
        LanguageCode targetLang)
    {
        if (sourceTerm.Length == 0)
        {
            return EmptySourceTermError;
        }

        if (targetTerm.Length == 0)
        {
            return EmptyTargetTermError;
        }

        return ValidateLanguagePair(sourceLang, targetLang);
    }

    private static string? ValidateLanguagePair(LanguageCode sourceLang, LanguageCode targetLang)
    {
        if (targetLang == LanguageCode.Auto)
        {
            return AutoTargetError;
        }

        if (sourceLang != LanguageCode.Auto && sourceLang == targetLang)
        {
            return SameLanguageError;
        }

        return null;
    }

    private static bool TrySplitLine(string line, out string source, out string target)
    {
        int index = line.IndexOf("=>", StringComparison.Ordinal);
        int separatorLength = 2;

        if (index < 0)
        {
            index = line.IndexOf('=');
            separatorLength = 1;
        }

        if (index <= 0)
        {
            source = string.Empty;
            target = string.Empty;
            return false;
        }

        source = line[..index].Trim();
        target = line[(index + separatorLength)..].Trim();
        return source.Length > 0 && target.Length > 0;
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
                _logger.LogWarning(ex, "Một listener của ngăn kéo từ điển đã ném lỗi và bị cô lập.");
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
