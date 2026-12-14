/** Read-only estimates from Home Assistant Recorder temperature and heater history. */
const HOUR = 60 * 60 * 1000;
const MINIMUM_INTERVAL = HOUR / 6;
const MAXIMUM_INTERVAL = 3 * HOUR;
const LIVE_AGE = 2 * HOUR;
const SHARED_WATER_AGE = 24 * HOUR;
const PROBE_SETTLING_TIME = HOUR / 12;

export function toFahrenheit(value, unit = "°F") {
  if ((typeof value !== "number" && typeof value !== "string") || String(value).trim() === "") {
    return null;
  }
  const temperature = Number(value);
  if (!Number.isFinite(temperature)) return null;
  if (unit === "°C") return temperature * 9 / 5 + 32;
  return unit === "°F" ? temperature : null;
}

function waterTemperature(value, unit) {
  const temperature = toFahrenheit(value, unit);
  return temperature !== null && temperature >= 32 && temperature <= 115 ? temperature : null;
}

function sensorTemperature(row, fallback, convert = toFahrenheit) {
  return convert(row?.state, row?.attributes?.unit_of_measurement || fallback);
}

export function heaterTarget(row, fallback) {
  return waterTemperature(
    row?.attributes?.temperature, row?.attributes?.temperature_unit || fallback,
  );
}

export function historyByEntity(history) {
  if (!Array.isArray(history)) throw new Error("Unexpected history response");
  const result = {};
  for (const series of history) {
    const id = series[0]?.entity_id;
    if (!id) continue;
    result[id] = series.map((row) => ({
      ...row,
      time: Date.parse(row.last_updated || row.last_changed),
    })).filter((row) => Number.isFinite(row.time)).sort((a, b) => a.time - b.time);
  }
  return result;
}

function at(rows, time) {
  let low = 0;
  let high = rows.length;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if (rows[middle].time <= time) low = middle + 1;
    else high = middle;
  }
  return rows[low - 1];
}

function windows(series, start, end, active) {
  const boundaries = [...new Set([
    start, end, ...series.flatMap((rows) => rows.map((row) => row.time)),
  ])].filter((time) => time >= start && time <= end).sort((a, b) => a - b);
  const result = [];
  let begin = null;
  for (const time of boundaries) {
    if (time < end && active(time)) {
      begin ??= time;
    } else if (begin !== null) {
      result.push([begin, time]);
      begin = null;
    }
  }
  return result;
}

function exclusiveHeat(heater, otherHeater, config) {
  return heater?.state === "heat"
    && (!config.other_heater_entity || otherHeater?.state === "off");
}

function heatingPower(heater, power, config) {
  if (config.heater_power_entity) return power?.state?.toLowerCase() === "on";
  const action = heater?.attributes?.hvac_action;
  return action == null || action === "heating";
}

function ambientMean(rows, start, end, unit) {
  let current = at(rows, start);
  const changes = rows.filter((row) => row.time > start && row.time < end);
  let from = start;
  let integral = 0;
  for (const row of [...changes, { time: end }]) {
    const temperature = sensorTemperature(current, unit);
    if (temperature === null || row.time - current.time > MAXIMUM_INTERVAL) return null;
    integral += temperature * (row.time - from);
    from = row.time;
    current = row;
  }
  return integral / (end - start);
}

function sampleHeatingWindow(water, ambient, start, end, targetAt, units, anchor) {
  // Recorder may write the last temperature a fraction of a second after the
  // heater shuts off, even though both changed in the same controller update.
  const samples = water.filter((row) => row.time >= start && row.time <= end + 1000)
    .map((row) => ({
      time: Math.min(row.time, end), value: sensorTemperature(row, units.water, waterTemperature),
    }));
  if (anchor && samples[0]?.time - start > 5 * HOUR / 60) {
    samples.unshift({ time: start, value: sensorTemperature(anchor, units.water, waterTemperature) });
  }
  // A shared probe can start with hot water left in the plumbing. Skip a rapid
  // temperature drop while circulation settles, without dropping the rest of the run.
  const initial = samples.filter((sample) => sample.time <= start + 5 * HOUR / 60);
  const low = initial.reduce((a, b) => (
    b.value !== null && (a === null || b.value < a.value) ? b : a
  ), null);
  const first = low && initial[0].value !== null && initial[0].value - low.value > 3
    ? samples.indexOf(low) : 0;

  const result = { hours: 0, rise: 0, gapHours: 0 };
  for (let i = first + 1; i < samples.length; i++) {
    const before = samples[i - 1];
    const after = samples[i];
    const duration = after.time - before.time;
    const target = targetAt(before.time);
    if (target === null || before.value === null || after.value === null || before.value >= target
        || after.value > target + 2 || duration < MINIMUM_INTERVAL
        || duration > MAXIMUM_INTERVAL) continue;
    const air = ambientMean(ambient, before.time, after.time, units.ambient);
    if (air === null) continue;
    const hours = duration / HOUR;
    const rise = after.value - before.value;
    result.hours += hours;
    result.rise += rise;
    result.gapHours += hours * ((before.value + after.value) / 2 - air);
  }
  return result;
}

export function heatingSessions(history, config, units, start, end) {
  const heater = history[config.heater_entity] || [];
  const other = history[config.other_heater_entity] || [];
  const power = history[config.heater_power_entity] || [];
  const body = history[config.body_entity] || [];
  const water = history[config.water_entity] || [];
  const ambient = history[config.ambient_entity] || [];
  const requests = windows([heater, other], start, end,
    (time) => exclusiveHeat(at(heater, time), at(other, time), config));

  return requests.flatMap(([begin, finish]) => {
    const session = { hours: 0, rise: 0, gapHours: 0 };
    const powered = windows([heater, power], begin, finish,
      (time) => heatingPower(at(heater, time), at(power, time), config));
    for (const [from, to] of powered) {
      const before = at(water, from);
      const anchor = before && from - before.time <= 2 * HOUR / 60
        && (!config.body_entity || sharedBody(at(body, before.time), config)) ? before : null;
      const sample = sampleHeatingWindow(
        water, ambient, from, to, (time) => heaterTarget(at(heater, time), units.heater),
        units, anchor,
      );
      session.hours += sample.hours;
      session.rise += sample.rise;
      session.gapHours += sample.gapHours;
    }
    return session.hours > 0 ? [session] : [];
  });
}

export function fitHeatingModel(sessions) {
  const hours = sessions.reduce((sum, session) => sum + session.hours, 0);
  if (!hours) return null;
  const rate = sessions.reduce((sum, session) => sum + session.rise, 0) / hours;
  if (rate <= 0) return null;
  const gap = sessions.reduce((sum, session) => sum + session.gapHours, 0) / hours;
  const gaps = sessions.map((session) => session.gapHours / session.hours);
  const minGap = Math.min(...gaps);
  const maxGap = Math.max(...gaps);
  let loss = 0;
  if (maxGap - minGap >= 5) {
    let covariance = 0;
    let variance = 0;
    sessions.forEach((session, index) => {
      const difference = gaps[index] - gap;
      variance += session.hours * difference ** 2;
      covariance += difference * (session.rise - session.hours * rate);
    });
    loss = Math.max(0, -covariance / variance);
  }
  return { output: rate + loss * gap, loss, minGap, maxGap };
}

export function heatingHours(model, water, target, air) {
  if (water >= target) return 0;
  if (!model) return null;
  const startRate = model.output - model.loss * (water - air);
  const endRate = model.output - model.loss * (target - air);
  if (endRate <= 0) return Infinity;
  return model.loss > 1e-9
    ? Math.log1p(model.loss * (target - water) / endRate) / model.loss
    : (target - water) / startRate;
}

function freshTemperature(row, unit, now, convert) {
  const time = Date.parse(row?.last_reported || row?.last_updated || row?.last_changed);
  return Number.isFinite(time) && now - time <= LIVE_AGE
    ? sensorTemperature(row, unit, convert) : null;
}

function sharedBody(row, config) {
  const flow = row?.attributes?.confirmed_water_flow;
  return typeof flow === "string" && flow.toLowerCase() === config.body;
}

function settled(row, time, stateOnly = false) {
  const stamp = Date.parse(stateOnly ? row?.last_changed : row?.last_updated || row?.last_changed);
  return time - (Number.isFinite(stamp) ? stamp : row?.time) >= PROBE_SETTLING_TIME;
}

function observesSharedBody(body, heater, other, power, config, time) {
  // A matching selector alone is insufficient while hot water from the other
  // body is still passing the common probe after its heater turns off.
  if (other?.state !== "off" || !settled(other, time, true)) return false;
  const verifiedHeat = exclusiveHeat(heater, other, config)
    && settled(heater, time, true)
    && (config.heater_power_entity
      ? heatingPower(heater, power, config) && settled(power, time, true)
      : heater.attributes?.hvac_action === "heating" && settled(heater, time));
  return (sharedBody(body, config) && settled(body, time)) || verifiedHeat;
}

export function currentTemperatures(states, history, config, units, now) {
  const ambient = freshTemperature(states[config.ambient_entity], units.ambient, now);
  const row = states[config.water_entity];
  const currentWater = freshTemperature(row, units.water, now, waterTemperature);
  if (!config.body_entity || observesSharedBody(
    states[config.body_entity], states[config.heater_entity], states[config.other_heater_entity],
    states[config.heater_power_entity], config,
    Date.parse(row?.last_reported || row?.last_updated || row?.last_changed),
  )) {
    return { ambient, water: currentWater, historical: false };
  }
  const periods = history[config.body_entity] || [];
  const heater = history[config.heater_entity] || [];
  const other = history[config.other_heater_entity] || [];
  const power = history[config.heater_power_entity] || [];
  const water = (history[config.water_entity] || []).findLast((sample) =>
    now - sample.time <= SHARED_WATER_AGE && observesSharedBody(
      at(periods, sample.time), at(heater, sample.time), at(other, sample.time),
      at(power, sample.time), config, sample.time,
    )
    && sensorTemperature(sample, units.water, waterTemperature) !== null);
  return {
    ambient,
    water: sensorTemperature(water, units.water, waterTemperature),
    historical: Boolean(water),
    time: water?.time,
  };
}
