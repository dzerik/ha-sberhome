/** Scenario starters contain no addresses, cloud task ids or executable commands. */
import { LitElement, html, css } from "../lit-base.js";
import { panelBase } from "../panel-ui.js";

const { speakerLabel } = await import(`../i18n/index.js${new URL(import.meta.url).search}`);
const prompts = {
  ru: ["Колонка для озвучки", "Выбрать в редакторе", "Каталог Салюта недоступен. Используйте шаблоны выше."],
  en: ["Speaker for announcements", "Choose in editor", "Salute catalog unavailable. Use the templates above."],
  be: ["Калонка для агучвання", "Выбраць у рэдактары", "Каталог Салюта недаступны. Выкарыстоўвайце шаблоны вышэй."],
  kk: ["Дыбыстау динамигі", "Редакторда таңдау", "Салют каталогы қолжетімсіз. Жоғарыдағы үлгілерді пайдаланыңыз."],
  uz: ["Ovoz uchun karnay", "Muharrirda tanlash", "Salyut katalogi mavjud emas. Yuqoridagi andozalardan foydalaning."],
};

const labels = {
  ru: ["Шаблоны сценариев", "Откроется выключенный черновик. Проверьте фразы и выберите устройства перед сохранением.",
    "Я дома", "Уведомление в Салюте", "Доброе утро", "Пора спать", "Озвучка на выбранной колонке",
    "Загрузить из Салюта", "Загрузка…", "Нет доступных шаблонов Салюта", "Часть каталога недоступна", "Выберите действия в редакторе"],
  en: ["Scenario templates", "Opens a disabled draft. Review phrases and choose devices before saving.",
    "I'm home", "Notification in Salute", "Good morning", "Time for bed", "Speak on the selected speaker",
    "Load from Salute", "Loading…", "No Salute templates available", "Some categories are unavailable", "Choose actions in the editor"],
  be: ["Шаблоны сцэнарыяў", "Адкрыецца выключаны чарнавік. Праверце фразы і выберыце прылады перад захаваннем.",
    "Я дома", "Апавяшчэнне ў Салюце", "Добрай раніцы", "Час спаць", "Агучванне на выбранай калонцы",
    "Загрузіць з Салюта", "Загрузка…", "Няма даступных шаблонаў Салюта", "Частка каталога недаступная", "Выберыце дзеянні ў рэдактары"],
  kk: ["Сценарий үлгілері", "Өшірулі жоба ашылады. Сақтау алдында сөздерді тексеріп, құрылғыларды таңдаңыз.",
    "Мен үйдемін", "Салют хабарламасы", "Қайырлы таң", "Ұйықтайтын уақыт", "Таңдалған динамикте дыбыстау",
    "Салюттан жүктеу", "Жүктелуде…", "Салют үлгілері қолжетімсіз", "Каталогтың бір бөлігі қолжетімсіз", "Әрекеттерді редакторда таңдаңыз"],
  uz: ["Ssenariy andozalari", "O‘chirilgan qoralama ochiladi. Saqlashdan oldin iboralarni tekshiring va qurilmalarni tanlang.",
    "Men uydaman", "Salyut bildirishnomasi", "Xayrli tong", "Uxlash vaqti", "Tanlangan karnayda aytish",
    "Salyutdan yuklash", "Yuklanmoqda…", "Salyut andozalari mavjud emas", "Katalog qisman mavjud", "Amallarni muharrirda tanlang"],
};

class SberhomeTemplates extends LitElement {
  static properties = {
    hass: { attribute: false }, selectedHomeId: { attribute: false },
    _catalog: { state: true }, _busy: { state: true }, _homes: { state: true }, _recipient: { state: true },
  };
  static styles = [panelBase, css`
    :host { display:block; margin-block-end:12px; }
    summary { color:var(--sh-accent); padding:10px 0; font-weight:500; }
    p, small { color:var(--sh-muted); font-weight:400; margin:0 0 10px; }
    .choices { display:grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,180px),1fr)); gap:8px; margin-block:8px 14px; }
    .choices button { display:grid; text-align:start; gap:4px; padding:10px 12px; white-space:normal;
      overflow-wrap:anywhere; align-content:start; justify-content:stretch; }
    small { margin:0; }
    label { display:grid; gap:4px; max-width:32rem; }
    select { max-width:100%; }
  `];

  async _opened(ev) {
    if (!ev.currentTarget.open) return;
    this._recipient = "";
    this._homes = [];
    try {
      const status = await this.hass.callWS({ type: "sberhome/tts_surrogate/status" });
      this._homes = status.homes || [];
    } catch { /* Local drafts still work without linked speakers. */ }
  }

  willUpdate(changed) {
    if (changed.has("selectedHomeId")) this._recipient = "";
  }

  async _load() {
    if (this._busy) return;
    this._busy = true;
    try {
      this._catalog = await this.hass.callWS({ type: "sberhome/scenario_templates" });
    } catch {
      this._catalog = { items: [], unavailable: { catalog: true } };
    } finally {
      this._busy = false;
    }
  }

  _choose(spec) {
    this.dispatchEvent(new CustomEvent("draft", { detail: { ...spec, enabled: false } }));
    this.renderRoot.querySelector("details").open = false;
  }

  _choice(name, hint, phrases, actions = [], home_id = null) {
    return html`<button class="sh-action" type="button" @click=${() => this._choose({ name, phrases, actions, home_id })}>
      <strong>${name}</strong><small>${hint}</small>
    </button>`;
  }

  render() {
    const l = labels[this.hass?.language?.split("-")[0]] || labels.en;
    const tip = prompts[this.hass?.language?.split("-")[0]] || prompts.en;
    const entries = this._catalog?.items || [];
    const errors = Object.values(this._catalog?.unavailable || {});
    const speakers = (this._homes || [])
      .filter(home => !this.selectedHomeId || this.selectedHomeId === home.home_id)
      .flatMap(home => (home.speakers || []).filter(s => s.id && s.online !== false)
        .map(s => ({ ...s, home_id: home.home_id, home: home.name })));
    const chosen = speakers.find(s => s.id === this._recipient);
    // The scenario recognizer requires Cyrillic titles and spoken phrases.
    const voice = /[a-z]/i.test(l[2] + l[4] + l[5]) ? labels.ru : l;
    return html`<details @toggle=${this._opened}>
      <summary>${l[0]}</summary><p>${l[1]}</p>
      ${speakers.length ? html`<label>${tip[0]}
        <select class="sh-field" @change=${e => this._recipient = e.target.value}>
          <option value="" .selected=${!chosen}>${tip[1]}</option>
          ${speakers.map(s => html`<option value=${s.id} .selected=${chosen === s}>
            ${[s.home, speakerLabel(this.hass, s)].filter(Boolean).join(" · ")}
          </option>`)}
        </select></label>` : ""}
      <div class="choices">
        ${this._choice(voice[2], l[3], [voice[2]], [{ type:"trigger_notify", data:{} }])}
        ${[voice[4],voice[5]].map(name => this._choice(name, l[6], [name],
          [{ type:"tts", data:{phrase:name, device_ids:chosen ? [chosen.id] : []} }], chosen?.home_id))}
      </div>
      <button class="sh-action" type="button" ?disabled=${this._busy} @click=${this._load}>
        ${this._busy ? l[8] : l[7]}
      </button>
      <div role="status">${!this._busy && this._catalog ? html`
        ${!entries.length && errors.length
          ? tip[2] + (errors.every(code => code === 501) ? " (HTTP 501)" : "")
          : !entries.length ? l[9] : errors.length ? l[10] : ""}
        <div class="choices">${entries.map(item => this._choice(item.name,
          [item.description, l[11]].filter(Boolean).join(" · "), item.phrases || []))}</div>
      ` : ""}</div>
    </details>`;
  }
}
customElements.define("sberhome-templates", SberhomeTemplates);
