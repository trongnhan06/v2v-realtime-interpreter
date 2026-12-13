using V2VInterpreter.Contracts;

namespace V2VInterpreter.Web.Services;

/// <summary>
/// Query-string parsing for the one-click transcript downloads
/// (<c>GET /downloads/transcript?format=txt|md|srt</c>). Kept pure so it is fully unit-testable
/// without a web host and without adding a single line of JavaScript to the app.
/// </summary>
public static class TranscriptDownloadHelper
{
    /// <summary>Message returned to the browser when <c>format</c> is not supported.</summary>
    public const string InvalidFormatMessage = "Định dạng không hợp lệ. Chỉ hỗ trợ: txt, md, srt.";

    /// <summary>
    /// Parses the <c>format</c> query value. A missing or blank value defaults to
    /// <see cref="TranscriptExportFormat.Txt"/>; matching is trimmed and case-insensitive.
    /// </summary>
    public static bool TryParseFormat(string? raw, out TranscriptExportFormat format)
    {
        string normalized = raw?.Trim().ToLowerInvariant() ?? string.Empty;

        switch (normalized)
        {
            case "":
            case "txt":
                format = TranscriptExportFormat.Txt;
                return true;
            case "md":
                format = TranscriptExportFormat.Md;
                return true;
            case "srt":
                format = TranscriptExportFormat.Srt;
                return true;
            default:
                format = TranscriptExportFormat.Txt;
                return false;
        }
    }

    /// <summary>Lower-case wire value of a format, used to build download links.</summary>
    public static string ToQueryValue(TranscriptExportFormat format) => format switch
    {
        TranscriptExportFormat.Txt => "txt",
        TranscriptExportFormat.Md => "md",
        TranscriptExportFormat.Srt => "srt",
        _ => throw new ArgumentOutOfRangeException(nameof(format), format, "Unsupported transcript format."),
    };
}
