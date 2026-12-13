using Microsoft.Extensions.Logging;
using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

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

    private static readonly char[] ProperNounSeparators = [',', ';', '\r', '\n'];

    private readonly ISidecarApiClient _api;
    private readonly ILogger<GlossaryDrawerController> _logger;
    private readonly List<GlossaryEntryDto> _entries = [];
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
