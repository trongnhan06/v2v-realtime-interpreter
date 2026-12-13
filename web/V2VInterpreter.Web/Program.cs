using Microsoft.Extensions.Options;
using V2VInterpreter.Contracts;
using V2VInterpreter.Web.Components;
using V2VInterpreter.Web.Options;
using V2VInterpreter.Web.Services;

var builder = WebApplication.CreateBuilder(args);

builder.Services.AddRazorComponents()
    .AddInteractiveServerComponents();

builder.Services.Configure<SidecarOptions>(builder.Configuration.GetSection(SidecarOptions.SectionName));

builder.Services.AddHttpClient<ISidecarApiClient, SidecarApiClient>((serviceProvider, client) =>
{
    SidecarOptions options = serviceProvider.GetRequiredService<IOptions<SidecarOptions>>().Value;
    client.BaseAddress = options.GetBaseUri();
    client.Timeout = TimeSpan.FromSeconds(options.HttpTimeoutSeconds);
});

builder.Services.AddScoped<ISidecarEventStreamClient, SidecarEventStreamClient>();
builder.Services.AddScoped<IBrowserTabAudioInterop, BrowserTabAudioInterop>();
builder.Services.AddScoped<SessionControlController>();
builder.Services.AddScoped<LiveSubtitleFeedController>();
builder.Services.AddScoped<GlossaryDrawerController>();

WebApplication app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseHsts();
}

app.UseStaticFiles();
app.UseAntiforgery();

app.MapRazorComponents<App>()
    .AddInteractiveServerRenderMode();

app.MapGet(
    "/downloads/transcript",
    async (string? format, ISidecarApiClient api, CancellationToken cancellationToken) =>
    {
        if (!TranscriptDownloadHelper.TryParseFormat(format, out TranscriptExportFormat parsed))
        {
            return Results.BadRequest(new { error = TranscriptDownloadHelper.InvalidFormatMessage });
        }

        try
        {
            TranscriptExportFile file = await api
                .ExportTranscriptAsync(parsed, cancellationToken)
                .ConfigureAwait(false);

            return Results.File(file.Content, file.ContentType, file.FileName);
        }
        catch (Exception ex) when (ex is SidecarApiException or HttpRequestException)
        {
            string detail = ex is SidecarApiException apiError ? apiError.Detail : ex.Message;
            return Results.Problem(
                detail: detail,
                statusCode: StatusCodes.Status502BadGateway,
                title: "Không tải được biên bản từ AI Engine.");
        }
    });

app.Run();

/// <summary>Entry point marker used by WebApplicationFactory-style integration hosts.</summary>
public partial class Program
{
}
