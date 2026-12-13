const { SpeechForm } = await import(`./speech-form.js${new URL(import.meta.url).search}`);

export class SberhomeTtcView extends SpeechForm {
  static mode = "ttc";
}

customElements.define("sberhome-ttc-view", SberhomeTtcView);
