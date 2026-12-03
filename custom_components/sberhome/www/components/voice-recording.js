const MIME_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];

export function canRecordVoice() {
  return isSecureContext && typeof navigator.mediaDevices?.getUserMedia === "function" &&
    typeof MediaRecorder === "function";
}

function stopTracks(stream) {
  for (const track of stream?.getTracks() ?? []) track.stop();
}

export class VoiceRecording {
  constructor(onUpdate) {
    this._onUpdate = onUpdate;
    this._take = null;
  }

  async start(seconds, maxBytes) {
    if (this._take || !canRecordVoice()) return;
    const take = { chunks: [], size: 0 };
    this._take = take;
    this._onUpdate({ phase: "requesting" });
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (this._take !== take) {
        stopTracks(stream);
        return;
      }
      take.stream = stream;
      const mimeType = MIME_TYPES.find((type) => MediaRecorder.isTypeSupported?.(type));
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      take.recorder = recorder;
      recorder.ondataavailable = ({ data }) => {
        if (this._take !== take || !data.size) return;
        take.size += data.size;
        if (take.size > maxBytes) {
          this._fail(take, "voice.audio_too_large");
          return;
        }
        take.chunks.push(data);
      };
      recorder.onstop = () => {
        if (this._take !== take) return;
        const type = take.chunks[0]?.type || recorder.mimeType;
        const blob = new Blob(take.chunks, { type });
        this.discard();
        this._onUpdate(blob.size
          ? { phase: "idle", blob }
          : { phase: "idle", error: "voice.audio_empty" });
      };
      recorder.onerror = () => this._fail(take, "voice.record_error");
      recorder.start(250);
      take.timer = setTimeout(() => this.stop(), seconds * 1000);
      this._onUpdate({ phase: "recording" });
    } catch (error) {
      const errorKey = ["NotAllowedError", "SecurityError"].includes(error?.name)
        ? "voice.permission_error" : "voice.record_error";
      this._fail(take, errorKey);
    }
  }

  stop() {
    const take = this._take;
    if (!take?.recorder || take.recorder.state === "inactive") return;
    clearTimeout(take.timer);
    this._onUpdate({ phase: "stopping" });
    try {
      // MediaRecorder delivers its final chunk before firing the stop event.
      take.recorder.stop();
      stopTracks(take.stream);
      take.stream = null;
    } catch {
      this._fail(take, "voice.record_error");
    }
  }

  discard() {
    const take = this._take;
    this._take = null;
    if (!take) return;
    clearTimeout(take.timer);
    const { recorder } = take;
    if (recorder) {
      recorder.ondataavailable = recorder.onstop = recorder.onerror = null;
      if (recorder.state !== "inactive") {
        try { recorder.stop(); } catch { /* The stream is still released below. */ }
      }
    }
    stopTracks(take.stream);
  }

  _fail(take, error) {
    if (this._take !== take) return;
    this.discard();
    this._onUpdate({ phase: "idle", error });
  }
}

export function audioBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(",") + 1));
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}
