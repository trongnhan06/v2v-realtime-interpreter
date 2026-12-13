// Browser Tab Capture — vanilla ES module (no bundler, no CDN, no npm).
//
// `startCapture` asks the user for a tab (with "share tab audio" enabled), strips the
// video track, pipes the audio through an AudioWorklet that emits 16 kHz mono Int16
// frames, and streams those binary frames straight to the sidecar `ws/audio-in`
// endpoint. Audio never travels through the Blazor SignalR circuit.

const WORKLET_MODULE_PATH = "./js/pcm16WorkletProcessor.js";
const OPEN_TIMEOUT_MS = 5000;
const MAX_BUFFERED_BYTES = 65536;

let session = null;

export function isCapturing() {
    return session !== null;
}

function invokeSafely(dotNetRef, method, payload) {
    if (!dotNetRef || typeof dotNetRef.invokeMethodAsync !== "function") {
        return;
    }

    try {
        dotNetRef.invokeMethodAsync(method, payload).catch(() => {});
    } catch {
        // The Blazor circuit is already gone; nothing left to notify.
    }
}

function waitForSocketOpen(socket) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
            cleanup();
            reject(new Error("WEBSOCKET_TIMEOUT"));
        }, OPEN_TIMEOUT_MS);

        const onOpen = () => {
            cleanup();
            resolve(socket);
        };

        const onError = () => {
            cleanup();
            try {
                socket.close();
            } catch {
                // ignore: the socket never opened
            }
            reject(new Error("WEBSOCKET_OPEN_FAILED"));
        };

        function cleanup() {
            clearTimeout(timer);
            socket.removeEventListener("open", onOpen);
            socket.removeEventListener("error", onError);
        }

        socket.addEventListener("open", onOpen);
        socket.addEventListener("error", onError);
    });
}

async function endSession(reason, dotNetMethod) {
    const current = session;
    if (!current) {
        return;
    }

    session = null;
    await teardown(current);
    invokeSafely(current.dotNetRef, dotNetMethod, reason);
}

async function teardown(state) {
    if (!state) {
        return;
    }

    const { socket, stream, audioContext, sourceNode, workletNode, sinkNode, audioTrack, handlers } = state;

    if (handlers) {
        if (audioTrack && handlers.trackEnded) {
            audioTrack.removeEventListener("ended", handlers.trackEnded);
        }
        if (socket) {
            if (handlers.socketClose) {
                socket.removeEventListener("close", handlers.socketClose);
            }
            if (handlers.socketError) {
                socket.removeEventListener("error", handlers.socketError);
            }
        }
    }

    if (workletNode) {
        try {
            workletNode.port.onmessage = null;
        } catch {
            // ignore: port already detached
        }
    }

    if (sourceNode) {
        try {
            sourceNode.disconnect();
        } catch {
            // ignore: already disconnected
        }
    }

    if (workletNode) {
        try {
            workletNode.disconnect();
        } catch {
            // ignore: already disconnected
        }
    }

    if (sinkNode) {
        try {
            sinkNode.disconnect();
        } catch {
            // ignore: already disconnected
        }
    }

    if (socket) {
        try {
            if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
                socket.close();
            }
        } catch {
            // ignore: already closed
        }
    }

    if (stream) {
        try {
            stream.getTracks().forEach((track) => track.stop());
        } catch {
            // ignore: tracks already stopped
        }
    }

    if (audioContext) {
        try {
            await audioContext.close();
        } catch {
            // ignore: context already closed
        }
    }
}

export async function startCapture(wsUrl, dotNetRef) {
    if (session) {
        await stopCapture();
    }

    const mediaDevices = navigator.mediaDevices;
    if (!mediaDevices || typeof mediaDevices.getDisplayMedia !== "function") {
        throw new Error("DISPLAY_MEDIA_UNSUPPORTED");
    }

    const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextCtor) {
        throw new Error("AUDIO_CONTEXT_UNSUPPORTED");
    }

    let stream = null;
    let audioTrack = null;
    let socket = null;
    let audioContext = null;
    let sourceNode = null;
    let workletNode = null;
    let sinkNode = null;

    try {
        stream = await mediaDevices.getDisplayMedia({
            audio: {
                echoCancellation: false,
                noiseSuppression: false,
                autoGainControl: false,
            },
            video: true,
        });

        // Only the tab audio is needed: drop every video track immediately.
        stream.getVideoTracks().forEach((track) => {
            track.stop();
            stream.removeTrack(track);
        });

        if (stream.getAudioTracks().length === 0) {
            throw new Error("NO_AUDIO_TRACK");
        }

        audioTrack = stream.getAudioTracks()[0];

        socket = new WebSocket(wsUrl);
        socket.binaryType = "arraybuffer";
        await waitForSocketOpen(socket);

        audioContext = new AudioContextCtor();
        await audioContext.audioWorklet.addModule(WORKLET_MODULE_PATH);

        sourceNode = audioContext.createMediaStreamSource(new MediaStream([audioTrack]));
        workletNode = new AudioWorkletNode(audioContext, "pcm16-16k-processor");

        // A zero-gain sink keeps the worklet graph pulling audio on every browser
        // without ever reaching the speakers (gain 0 => no echo, no double playback).
        sinkNode = audioContext.createGain();
        sinkNode.gain.value = 0;
        sourceNode.connect(workletNode);
        workletNode.connect(sinkNode);
        sinkNode.connect(audioContext.destination);

        const active = {
            socket,
            stream,
            audioContext,
            sourceNode,
            workletNode,
            sinkNode,
            audioTrack,
            dotNetRef,
            handlers: {},
        };
        session = active;

        workletNode.port.onmessage = (event) => {
            if (socket.readyState === WebSocket.OPEN && socket.bufferedAmount < MAX_BUFFERED_BYTES) {
                socket.send(event.data);
            }
        };

        const onTrackEnded = () => {
            void endSession("STOP_SHARING", "HandleCaptureStopped");
        };
        const onSocketClose = () => {
            void endSession("WEBSOCKET_CLOSED", "HandleCaptureError");
        };
        const onSocketError = () => {
            void endSession("WEBSOCKET_ERROR", "HandleCaptureError");
        };

        active.handlers = {
            trackEnded: onTrackEnded,
            socketClose: onSocketClose,
            socketError: onSocketError,
        };

        audioTrack.addEventListener("ended", onTrackEnded);
        socket.addEventListener("close", onSocketClose);
        socket.addEventListener("error", onSocketError);
    } catch (error) {
        await teardown({ socket, stream, audioContext, sourceNode, workletNode, sinkNode, audioTrack, handlers: {} });
        throw error;
    }
}

export async function stopCapture() {
    const current = session;
    if (!current) {
        return;
    }

    session = null;
    await teardown(current);
}
