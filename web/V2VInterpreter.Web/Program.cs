using Microsoft.Extensions.Options;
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

WebApplication app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseHsts();
}

app.UseStaticFiles();
app.UseAntiforgery();

app.MapRazorComponents<App>()
    .AddInteractiveServerRenderMode();

app.Run();

/// <summary>Entry point marker used by WebApplicationFactory-style integration hosts.</summary>
public partial class Program
{
}
