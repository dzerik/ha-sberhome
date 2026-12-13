const { SpeechForm } = await import(`./speech-form.js${new URL(import.meta.url).search}`);

export class SberhomeTtsView extends SpeechForm {
  static mode = "tts";
}

customElements.define("sberhome-tts-view", SberhomeTtsView);
