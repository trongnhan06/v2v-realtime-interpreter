namespace V2VInterpreter.Web.Services;

/// <summary>Lifecycle of the <c>/ws/events</c> connection owned by one Blazor circuit.</summary>
public enum SidecarConnectionState
{
    /// <summary>No socket is open and no reconnect loop is running.</summary>
    Disconnected,

    /// <summary>First connection attempt is in flight.</summary>
    Connecting,

    /// <summary>The event stream is live.</summary>
    Connected,

    /// <summary>The socket dropped and the client is backing off before retrying.</summary>
    Reconnecting,

    /// <summary>The client has been disposed and cannot be restarted.</summary>
    Disposed,
}
