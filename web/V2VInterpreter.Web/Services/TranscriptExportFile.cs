namespace V2VInterpreter.Web.Services;

/// <summary>A downloaded bilingual transcript ready to be streamed to the browser.</summary>
public sealed record TranscriptExportFile(byte[] Content, string ContentType, string FileName);
