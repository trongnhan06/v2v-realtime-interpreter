// AudioWorkletProcessor that converts the captured tab audio into the exact
// binary contract expected by the sidecar `ws://127.0.0.1:8001/ws/audio-in`:
// mono, 16 kHz, signed Int16 little-endian, 512 samples (1024 bytes) per frame.
//
// The resampler keeps a fractional read position (`_phase`) plus the last sample of
// the previous render quantum, so consecutive 128-sample blocks stay phase-continuous
// and never click at the block boundary.

const TARGET_SAMPLE_RATE = 16000;
const FRAME_SAMPLES = 512;

class Pcm16ResampleProcessor extends AudioWorkletProcessor {
    constructor() {
        super();
        this._step = sampleRate / TARGET_SAMPLE_RATE;
        this._phase = 0;
        this._previousSample = 0;
        this._frame = new Int16Array(FRAME_SAMPLES);
        this._frameIndex = 0;
    }

    process(inputs) {
        const input = inputs[0];
        if (!input || input.length === 0 || !input[0] || input[0].length === 0) {
            return true;
        }

        const channelCount = input.length;
        const blockLength = input[0].length;
        const mono = new Float32Array(blockLength);

        for (let channel = 0; channel < channelCount; channel += 1) {
            const data = input[channel];
            if (!data) {
                continue;
            }

            for (let index = 0; index < blockLength; index += 1) {
                mono[index] += data[index];
            }
        }

        if (channelCount > 1) {
            for (let index = 0; index < blockLength; index += 1) {
                mono[index] /= channelCount;
            }
        }

        // Continuous timeline: position 0 is the last sample of the previous block.
        const span = blockLength + 1;
        let position = this._phase;

        while (position + 1 < span) {
            const leftIndex = Math.floor(position);
            const fraction = position - leftIndex;
            const left = leftIndex === 0 ? this._previousSample : mono[leftIndex - 1];
            const right = mono[leftIndex];
            this._emitSample(left + (right - left) * fraction);
            position += this._step;
        }

        this._phase = position - (span - 1);
        this._previousSample = mono[blockLength - 1];
        return true;
    }

    _emitSample(sample) {
        const clamped = sample > 1 ? 1 : sample < -1 ? -1 : sample;
        this._frame[this._frameIndex] = clamped < 0
            ? Math.round(clamped * 32768)
            : Math.round(clamped * 32767);
        this._frameIndex += 1;

        if (this._frameIndex === FRAME_SAMPLES) {
            const completed = this._frame;
            this._frame = new Int16Array(FRAME_SAMPLES);
            this._frameIndex = 0;
            // Zero-copy hand-off to the main thread.
            this.port.postMessage(completed.buffer, [completed.buffer]);
        }
    }
}

registerProcessor("pcm16-16k-processor", Pcm16ResampleProcessor);
