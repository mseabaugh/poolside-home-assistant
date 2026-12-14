import {
  currentTemperatures, fitHeatingModel, heaterTarget, heatingHours, heatingSessions,
  historyByEntity,
} from "./poolside-heating-model.js";

const MINUTE = 60_000;
const LOOKBACK = 30 * 24 * 60 * MINUTE;
const ENTITIES = {
  heater_entity: ["climate"],
  water_entity: ["sensor"],
  ambient_entity: ["sensor"],
  other_heater_entity: ["climate"],
  heater_power_entity: ["sensor", "binary_sensor", "switch"],
  body_entity: ["select"],
};
const LABELS = {
  heater_entity: "Heater thermostat",
  water_entity: "Water temperature",
  ambient_entity: "Outdoor air temperature",
  other_heater_entity: "Other body's heater (shared equipment)",
  heater_power_entity: "Actual heater power (optional)",
  body_entity: "Confirmed body selector (shared probe)",
};
const REQUIRED = ["heater_entity", "water_entity", "ambient_entity"];

function temperature(value, unit) {
  return unit === "°C" ? (value - 32) * 5 / 9 : value;
}

function duration(hours) {
  if (!Number.isFinite(hours)) return "—";
  const minutes = Math.round(hours * 60);
  if (minutes < 1) return "<1 min";
  const wholeHours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return [wholeHours ? `${wholeHours} hr` : "", remainder ? `${remainder} min` : ""]
    .filter(Boolean).join(" ");
}

function temperatureLabel(value, unit) {
  return value === null ? "—" : `${temperature(value, unit).toFixed(1)} ${unit}`;
}

class PoolsideHeatEstimate extends HTMLElement {
  static getConfigElement() { return document.createElement("poolside-heat-estimate-editor"); }
  static getStubConfig() { return { body: "pool" }; }
  getGridOptions() { return { columns: 12, min_columns: 6, rows: "auto", min_rows: 4 }; }
  getCardSize() { return 5; }

  setConfig(config) {
    const body = config?.body || "pool";
    if (!["pool", "spa"].includes(body)) throw new Error("Choose Pool or Spa");
    for (const [key, domains] of Object.entries(ENTITIES)) {
      const entity = config?.[key];
      if (entity && (typeof entity !== "string" || !/^[a-z_]+\.[a-z0-9_]+$/.test(entity)
          || !domains.includes(entity.split(".")[0]))) throw new Error(`${LABELS[key]} is invalid`);
    }
    if (config?.heater_entity && config.heater_entity === config.other_heater_entity) {
      throw new Error("Pool and Spa must use different heater thermostats");
    }
    this.config = { ...config, body };
    this._history = {};
    this._sessions = [];
    this._model = null;
    this._historyError = false;
    this._updatedAt = null;
    this._attemptAt = null;
    this._request = null;
    const root = this.shadowRoot || this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>
        ha-card { padding: 16px; }
        h2 { font-size: 1.1rem; margin: 0 0 6px; }
        .eta { font-size: 1.6rem; font-weight: 600; margin: 8px 0; }
        p { margin: 6px 0; }
        .inputs, .notes, .axis { color: var(--secondary-text-color); }
        dl { display: flex; flex-wrap: wrap; gap: 8px 24px; margin: 6px 0; }
        dd { margin: 0; color: var(--primary-text-color); font-weight: 500; }
        svg { display: block; width: 100%; max-height: 175px; margin: 12px auto; }
        .grid { fill: none; stroke: var(--divider-color); }
        .curve { fill: none; stroke: var(--primary-color); stroke-width: 3; }
        .axis { fill: currentColor; font-size: 11px; }
        table { width: 100%; border-collapse: collapse; text-align: right; font-size: .9rem; }
        th, td { padding: 5px; border-bottom: 1px solid var(--divider-color); }
        :is(th, td):first-child { text-align: left; }
        caption { text-align: left; font-weight: 600; margin-bottom: 4px; }
        [hidden] { display: none !important; }
      </style>
      <ha-card>
        <h2></h2>
        <div class="eta" aria-live="polite"></div>
        <dl class="inputs">
          <div><dt class="water-label">Current water</dt><dd class="water"></dd></div>
          <div><dt>Outdoor air</dt><dd class="air"></dd></div>
          <div><dt>Target</dt><dd class="target"></dd></div>
        </dl>
        <div class="projection" hidden>
          <svg viewBox="0 0 320 140" role="img">
            <path class="grid" d="M 50 19 H 303 M 50 19 V 112 H 303"></path>
            <path class="curve"></path>
            <text class="axis chart-target" x="45" y="23" text-anchor="end"></text>
            <text class="axis chart-water" x="45" y="112" text-anchor="end"></text>
            <text class="axis" x="50" y="130">Now</text>
            <text class="axis chart-hours" x="303" y="130" text-anchor="end"></text>
          </svg>
          <table>
            <caption>Heater run time to target</caption>
            <thead><tr></tr></thead><tbody></tbody>
          </table>
          <p class="notes">— means the model does not predict reaching the target.</p>
        </div>
        <p class="notes samples"></p>
        <p class="notes status"></p>
      </ha-card>`;
    this._update();
  }

  set hass(hass) {
    const previous = this._hass;
    this._hass = hass;
    if (!this.config) return;
    const ids = Object.keys(ENTITIES).map((key) => this.config[key]).filter(Boolean);
    if (previous?.callApi && ids.every((id) => previous.states[id] === hass.states[id])) return;
    this._update();
  }

  connectedCallback() {
    this._update();
    this._timer = setInterval(() => this._update(), MINUTE);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    if (this._request) {
      this._request = null;
      this._attemptAt = null;
    }
  }

  _units() {
    const defaults = this._hass?.config?.unit_system?.temperature === "°C" ? "°C" : "°F";
    const states = this._hass?.states || {};
    return {
      water: states[this.config.water_entity]?.attributes?.unit_of_measurement || defaults,
      ambient: states[this.config.ambient_entity]?.attributes?.unit_of_measurement || defaults,
      heater: states[this.config.heater_entity]?.attributes?.temperature_unit || defaults,
    };
  }

  _configured() {
    return REQUIRED.every((key) => this.config[key])
      && (!this.config.body_entity || this.config.other_heater_entity);
  }

  _update() {
    if (!this.isConnected || !this.config) return;
    const now = Date.now();
    if (this._configured() && this._hass?.callApi && !this._request
        && (this._attemptAt === null || now - this._attemptAt >= (this._historyError ? MINUTE : 15 * MINUTE))) {
      void this._loadHistory(now);
    }
    this._render(now);
  }

  async _loadHistory(now) {
    const request = {};
    this._request = request;
    this._attemptAt = now;
    const ids = [...new Set(Object.keys(ENTITIES).map((key) => this.config[key]).filter(Boolean))];
    const start = now - LOOKBACK;
    const params = new URLSearchParams({
      filter_entity_id: ids.join(","), end_time: new Date(now).toISOString(),
    });
    try {
      const rows = await this._hass.callApi(
        "GET", `history/period/${new Date(start).toISOString()}?${params}`,
      );
      if (this._request !== request) return;
      const history = historyByEntity(rows);
      const sessions = heatingSessions(history, this.config, this._units(), start, now);
      this._history = history;
      this._sessions = sessions;
      this._model = fitHeatingModel(sessions);
      this._updatedAt = now;
      this._historyError = false;
    } catch (_error) {
      if (this._request !== request) return;
      this._historyError = true;
    } finally {
      if (this._request === request) {
        this._request = null;
        this._render(Date.now());
      }
    }
  }

  _render(now) {
    const root = this.shadowRoot;
    const states = this._hass?.states || {};
    const units = this._units();
    const unit = units.water === "°C" ? "°C" : "°F";
    const body = this.config.body === "spa" ? "Spa" : "Pool";
    const target = heaterTarget(states[this.config.heater_entity], units.heater);
    const { water, ambient, historical, time } = currentTemperatures(
      states, this._history, this.config, units, now,
    );
    const set = (selector, text) => { root.querySelector(selector).textContent = text; };
    set("h2", this.config.name || `${body} Heat Estimate`);
    set(".water-label", historical ? `Last ${body.toLowerCase()} water reading` : "Current water");
    set(".water", temperatureLabel(water, unit));
    set(".air", temperatureLabel(ambient, unit));
    set(".target", temperatureLabel(target, unit));
    const model = this._updatedAt !== null && now - this._updatedAt <= 30 * MINUTE ? this._model : null;
    const hours = water !== null && target !== null && ambient !== null
      ? heatingHours(model, water, target, ambient) : null;
    const notes = [];
    let estimate = "Estimate unavailable";
    if (historical) notes.push(`Water was last observed ${duration((now - time) / (60 * MINUTE))} ago.`);
    if (!this._configured()) {
      notes.push("Choose the heater, water and air sensors. For a shared probe, also choose the other heater.");
    } else if (water === null || ambient === null || target === null) {
      notes.push("Waiting for a recent water reading, outdoor air temperature and heater setpoint.");
    } else if (hours === 0) {
      estimate = historical ? "Last reading was at target" : "At target";
    } else if (hours === Infinity) {
      estimate = "History does not predict reaching target";
    } else if (hours !== null) {
      estimate = `About ${duration(hours)} of heating`;
      notes.push("Assumes steady outdoor air and continuous heater operation.");
      if (!model.loss) notes.push("Using the observed average rate; history does not establish a colder-weather adjustment.");
      else if (water - ambient < model.minGap || target - ambient > model.maxGap) {
        notes.push("Part of this estimate is outside previously measured conditions.");
      }
    } else if (this._request) {
      notes.push("Loading recorded heating runs…");
    } else if (this._historyError) {
      notes.push("Could not read Home Assistant history. The card will retry.");
    } else if (!model) {
      notes.push("Not enough recorded warming to estimate a time.");
    }
    if (this._historyError && model) notes.push("Using the last successful history read.");
    if (!this.config.heater_power_entity && model) {
      notes.push("Actual heater power was not configured; history may use thermostat heat requests.");
    }
    set(".eta", estimate);
    const count = this._sessions.length;
    set(".samples", this._updatedAt === null ? "" : `${count} recorded ${body.toLowerCase()} heating ${count === 1 ? "run" : "runs"}`);
    set(".status", notes.join(" "));
    const hasProjection = model && target !== null && ambient !== null;
    root.querySelector(".projection").hidden = !hasProjection;
    if (hasProjection) this._renderProjection(model, water, target, ambient, hours, unit);
  }

  _renderProjection(model, water, target, air, hours, unit) {
    const root = this.shadowRoot;
    const svg = root.querySelector("svg");
    svg.toggleAttribute("hidden", !Number.isFinite(hours) || hours <= 0);
    if (!svg.hasAttribute("hidden")) {
      svg.setAttribute("aria-label", `Projected warm-up from ${temperatureLabel(water, unit)} to ${temperatureLabel(target, unit)} in ${duration(hours)}`);
      svg.querySelector(".chart-target").textContent = temperatureLabel(target, unit);
      svg.querySelector(".chart-water").textContent = temperatureLabel(water, unit);
      svg.querySelector(".chart-hours").textContent = duration(hours);
      const points = Array.from({ length: 21 }, (_, index) => {
        const fraction = index / 20;
        const elapsed = heatingHours(model, water, water + fraction * (target - water), air);
        return `${(50 + 253 * elapsed / hours).toFixed(1)} ${(112 - 93 * fraction).toFixed(1)}`;
      });
      svg.querySelector(".curve").setAttribute("d", `M ${points.join(" L ")}`);
    }
    const step = unit === "°C" ? 9 : 10;
    const starts = [3, 2, 1].map((multiple) => target - multiple * step).filter((start) => start >= 32);
    const cell = (tag, text, scope) => {
      const element = document.createElement(tag);
      element.textContent = text;
      if (scope) element.scope = scope;
      return element;
    };
    root.querySelector("thead tr").replaceChildren(
      cell("th", "Air / water", "col"), ...starts.map((start) => cell("th", temperatureLabel(start, unit), "col")),
    );
    root.querySelector("tbody").replaceChildren(...[air - step, air, air + step].map((outside) => {
      const row = document.createElement("tr");
      row.append(cell("th", temperatureLabel(outside, unit), "row"), ...starts.map((start) =>
        cell("td", duration(heatingHours(model, start, target, outside)))));
      return row;
    }));
  }
}

class PoolsideHeatEstimateEditor extends HTMLElement {
  setConfig(config) {
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this.append(this._form);
      this._form.schema = [
        { name: "body", required: true, selector: { select: {
          options: [{ value: "pool", label: "Pool" }, { value: "spa", label: "Spa" }],
        } } },
        { name: "name", selector: { text: {} } },
        ...Object.entries(ENTITIES).map(([name, domain]) => ({
          name, required: REQUIRED.includes(name), selector: { entity: { domain } },
        })),
      ];
      this._form.computeLabel = ({ name }) => LABELS[name] || (name === "body" ? "Body of water" : "Card title");
      this._form.addEventListener("value-changed", (event) => this.dispatchEvent(
        new CustomEvent("config-changed", {
          detail: { config: { ...event.detail.value, type: "custom:poolside-heat-estimate" } },
          bubbles: true, composed: true,
        }),
      ));
    }
    this._form.hass = this._hass;
    this._form.data = { body: "pool", ...config };
  }

  set hass(hass) {
    this._hass = hass;
    if (this._form) this._form.hass = hass;
  }
}

if (!customElements.get("poolside-heat-estimate")) {
  customElements.define("poolside-heat-estimate", PoolsideHeatEstimate);
  customElements.define("poolside-heat-estimate-editor", PoolsideHeatEstimateEditor);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "poolside-heat-estimate", name: "Poolside Heat Estimate",
    description: "Pool or Spa heat-up chart based on recorded heating runs.",
  });
}
