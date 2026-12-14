import { expect, test, type Page } from "@playwright/test";

const password = "Synthetic-Test-Password-2026!";

async function completeOnboarding(page: Page): Promise<void> {
  await page.goto("/");
  const createHome = page.getByRole("button", { name: /create my smart home/i });
  const login = page.getByRole("textbox", { name: /^(email|username)/i });
  await expect(createHome.or(login)).toBeVisible({ timeout: 60_000 });

  if (!(await createHome.isVisible().catch(() => false))) {
    await login.fill("synthetic-owner");
    await page.getByRole("textbox", { name: /^password/i }).fill(password);
    await page.getByRole("button", { name: /log in/i }).click();
    await page.waitForURL((url) => url.pathname.startsWith("/lovelace"), {
      timeout: 60_000,
    });
    return;
  }

  await createHome.click();
  await page.getByRole("textbox", { name: /^name/i }).fill("Synthetic Owner");
    await page.getByRole("textbox", { name: /^(email|username)/i }).fill("synthetic-owner");
  await page.getByRole("textbox", { name: /^password/i }).fill(password);
  await page.getByRole("textbox", { name: /^confirm password/i }).fill(password);
  await page.getByRole("button", { name: /create account/i }).click();

  for (let step = 0; step < 5; step += 1) {
    await page.waitForTimeout(1_500);
    if (!new URL(page.url()).pathname.includes("onboarding")) return;
    const next = page.getByRole("button", { name: /next|finish|skip/i }).last();
    await expect(next).toBeVisible({ timeout: 30_000 });
    await next.click();
  }
  await page.waitForURL((url) => url.pathname.startsWith("/lovelace"), {
    timeout: 60_000,
  });
}

test("user adds Poolside and safely shuts down an active water-flow group", async ({
  page,
  request,
}) => {
  await completeOnboarding(page);
  await page.goto("/config/integrations");
  const addIntegration = page
    .getByRole("button", { name: /add integration/i })
    .or(page.locator('[aria-label="Add integration"]'))
    .first();
  await expect(addIntegration).toBeVisible({ timeout: 60_000 });
  await addIntegration.click();
  const brandDialog = page.getByRole("dialog").last();
  await expect(brandDialog).toBeVisible({ timeout: 60_000 });
  const search = page.getByPlaceholder("Search for a brand name", { exact: true });
  await expect(search).toBeVisible();
  await search.fill("Poolside");
  await expect(search).toHaveValue("Poolside");
  const poolsideBrand = page.getByText("Poolside", { exact: true }).last();
  await expect(poolsideBrand).toBeVisible({ timeout: 60_000 });
  await poolsideBrand.click();
  await page.getByRole("textbox", { name: /^(email|username)/i }).fill("synthetic-owner");
  await page.getByRole("textbox", { name: /^password/i }).fill(password);
  await page.getByRole("button", { name: /submit/i }).click();
  await expect(page.getByText("The Attendant", { exact: true })).toBeVisible({
    timeout: 60_000,
  });
  await page.getByRole("button", { name: /skip and finish|finish/i }).click();
  await expect
    .poll(
      () =>
        page.locator("home-assistant").evaluate((app: any) => {
          const states = Object.entries(app.hass?.states ?? {}) as [string, any][];
          const modeReady = states.some(
            ([id, state]) =>
              id.startsWith("select.") &&
              Array.isArray(state.attributes?.options) &&
              state.attributes.options.includes("Pool") &&
              state.attributes.options.includes("Spa"),
          );
          const filterRateReady = states.some(
            ([id, state]) =>
              id.startsWith("number.") &&
              state.attributes?.unit_of_measurement === "%" &&
              /filter.*power level/i.test(
                `${state.attributes?.friendly_name ?? ""} ${state.attributes?.poolside_name ?? ""}`,
              ),
          );
          const pressureReady = states.some(
            ([id, state]) =>
              id.startsWith("sensor.") &&
              state.attributes?.friendly_name?.includes("Filter Pressure") &&
              state.attributes?.device_class === "pressure" &&
              state.attributes?.unit_of_measurement === "psi" &&
              state.state === "12.5",
          );
          return modeReady && filterRateReady && pressureReady;
        }),
      { timeout: 60_000, message: "Poolside mode, filter percentage, and PSI sensor should be ready" },
    )
    .toBe(true);

  await page.reload();
  await expect
    .poll(
      () => page.evaluate(() => Boolean(customElements.get("poolside-status-badge"))),
      { timeout: 60_000, message: "Poolside status badge module should register after reload" },
    )
    .toBe(true);
  const statusBadge = page.locator("poolside-status-badge").last();
  await page.locator("home-assistant").evaluate((app: any) => {
    const states = Object.entries(app.hass.states) as [string, any][];
    const byUniqueName = (pattern: RegExp) =>
      states.find(([, state]) => pattern.test(state.attributes?.friendly_name ?? ""))?.[0];
    const card = document.createElement("poolside-status-badge") as any;
    card.setConfig({
      name: "Poolside",
      water_entity: byUniqueName(/water.*thermistor/i),
      air_entity: byUniqueName(/air.*temperature/i),
      lights_entity: byUniqueName(/all lights/i),
    });
    card.hass = app.hass;
    document.body.append(card);
  });
  await expect(statusBadge).toBeVisible({ timeout: 60_000 });
  await expect(statusBadge.locator(".name")).toHaveText("Poolside");
  // The synthetic site only exposes the aggregate light among these configured
  // values. Missing telemetry must be hidden instead of rendering Unknown.
  await expect(statusBadge.locator(".metric")).toHaveCount(1);
  await expect(statusBadge.locator(".metric")).toContainText("Lights");
  await expect(statusBadge).not.toContainText(/unknown|unavailable/i);

  const badgeEditor = page.locator("poolside-status-badge-editor").last();
  await page.locator("home-assistant").evaluate((app: any) => {
    const lights = Object.entries(app.hass.states).find(
      ([id, state]: [string, any]) =>
        id.startsWith("light.") && /all lights/i.test(state.attributes?.friendly_name ?? ""),
    )?.[0];
    if (!lights) throw new Error("Poolside aggregate light was not created");
    const editor = document.createElement("poolside-status-badge-editor") as any;
    editor.setConfig({ type: "custom:poolside-status-badge", entity: lights });
    editor.hass = app.hass;
    document.body.append(editor);
  });
  await expect(badgeEditor).toBeVisible();
  await expect(badgeEditor.locator('ha-entity-picker[data-key="lights_entity"]')).toHaveCount(1);

  const gaugeEditor = page.locator("poolside-heater-gauge-editor").last();
  await page.locator("home-assistant").evaluate((app: any) => {
    const editor = document.createElement("poolside-heater-gauge-editor") as any;
    editor.setConfig({ type: "custom:poolside-heater-gauge", entity: "" });
    editor.hass = app.hass;
    document.body.append(editor);
  });
  await expect(gaugeEditor).toBeVisible();
  await expect(gaugeEditor.locator('ha-entity-picker[data-key="entity"]')).toHaveCount(1);

  await page.goto("/lovelace/0");
  // A full navigation is intentional: it verifies the integration registers
  // its bundled card module in a fresh frontend, not only in an already warm
  // browser tab.
  await page.reload();
  const dashboard = page.locator("poolside-dashboard");
  await expect(dashboard).toBeVisible({ timeout: 60_000 });
  await dashboard.evaluate((card: any) => {
    // Home Assistant may reapply card configuration while editing or restoring
    // a dashboard. Reconfiguration must not replace the card with a blank view.
    card.setConfig(card.config);
  });
  await expect(dashboard.getByText("Water and chemistry — 24 hours", { exact: true })).toBeVisible();

  const estimateModel = await page.evaluate(async () => {
    const path = "/poolside/poolside-heating-model.js";
    const model = await import(path);
    const hour = 3_600_000;
    const climate = (hours: number, state: string, temperature: number) => ({
      time: hours * hour, state, attributes: { temperature, temperature_unit: "°F" },
    });
    const sensor = (hours: number, state: string) => ({ time: hours * hour, state });
    const body = (hours: number, flow: string) => ({
      time: hours * hour, state: flow, attributes: { confirmed_water_flow: flow },
    });
    const pool = {
      body: "pool", heater_entity: "climate.pool", other_heater_entity: "climate.spa",
      water_entity: "sensor.water", ambient_entity: "sensor.air", heater_power_entity: "sensor.power",
      body_entity: "select.body",
    };
    const spa = { ...pool, body: "spa", heater_entity: "climate.spa", other_heater_entity: "climate.pool" };
    const units = { heater: "°F", water: "°F", ambient: "°C" };
    const history = {
      "climate.pool": [
        climate(0, "heat", 90), climate(2, "off", 90), climate(4, "heat", 90),
        climate(6, "off", 90), climate(8, "unavailable", 90), climate(9, "off", 90),
      ],
      "climate.spa": [climate(0, "off", 102), climate(7, "heat", 102), climate(11, "off", 102)],
      "sensor.power": [sensor(0, "ON"), sensor(2, "OFF"), sensor(4, "ON"), sensor(6, "OFF"), sensor(7, "ON")],
      "sensor.water": [
        sensor(0, "70"), sensor(1, "72"), sensor(2, "74"), sensor(3, "102"),
        sensor(4, "70"), sensor(5, "71"), sensor(6, "72"), sensor(7, "78"),
        sensor(8, "unknown"), sensor(9, "92"), sensor(10, "97"), sensor(11, "102"),
      ],
      "sensor.air": [sensor(0, "20"), sensor(3, "10"), sensor(6, "10"), sensor(9, "10")],
      "select.body": [body(0, "Pool"), body(6.5, "Spa"), body(11, "Pool")],
    };
    const poolRuns = model.heatingSessions(history, pool, units, 0, 12 * hour);
    const spaRuns = model.heatingSessions(history, spa, units, 0, 12 * hour);
    const poolFit = model.fitHeatingModel(poolRuns);
    const spaFit = model.fitHeatingModel(spaRuns);
    const cold = model.heatingHours(poolFit, 60, 90, 50);
    const warm = model.heatingHours(poolFit, 60, 90, 70);
    const currentStates = {
      "sensor.water": { state: "102", last_updated: new Date(11 * hour).toISOString() },
      "sensor.air": { state: "10", last_updated: new Date(11 * hour).toISOString() },
      "select.body": body(11, "Pool"), // The selector can lag a shared heater transition.
      "climate.pool": climate(9, "off", 90), "climate.spa": climate(7, "heat", 102),
      "sensor.power": sensor(7, "ON"),
    };
    const poolReading = model.currentTemperatures(currentStates, history, pool, units, 11.25 * hour);
    const spaReading = model.currentTemperatures(currentStates, history, spa, units, 11.25 * hour);
    const stale = model.currentTemperatures(currentStates, history, pool, units, 38 * hour);
    return {
      poolRunCount: poolRuns.length, spaRunCount: spaRuns.length, poolRise: poolRuns.map((r: any) => r.rise),
      spaRise: spaRuns.map((r: any) => r.rise), colderTakesLonger: cold > warm,
      spaUsesObservedAverage: spaFit.loss === 0, lossPreventsTarget: model.heatingHours(poolFit, 60, 90, -30) === Infinity,
      poolHistoricalWater: poolReading.water, spaCurrentWater: spaReading.water, ambient: poolReading.ambient,
      historical: poolReading.historical && !spaReading.historical,
      staleWater: stale.water, staleAir: stale.ambient, noHeatHistory: model.fitHeatingModel([]),
    };
  });
  expect(estimateModel).toEqual({
    poolRunCount: 2, spaRunCount: 1, poolRise: [4, 2], spaRise: [10], colderTakesLonger: true,
    spaUsesObservedAverage: true, lossPreventsTarget: true, poolHistoricalWater: 72,
    spaCurrentWater: 102, ambient: 50, historical: true, staleWater: null, staleAir: null,
    noHeatHistory: null,
  });

  await page.locator("home-assistant").evaluate((app: any) => {
    const id = (domain: string, name: string) => {
      const result = Object.entries(app.hass.states).find(
        ([id, state]: [string, any]) =>
          id.startsWith(`${domain}.`) && state.attributes?.friendly_name?.includes(name),
      )?.[0];
      if (!result) throw new Error(`Synthetic ${name} entity was not created`);
      return result;
    };
    const poolHeater = id("climate", "Pool Test Heater");
    const spaHeater = id("climate", "Pool Heat");
    for (const body of ["pool", "spa"]) {
      const card = document.createElement("poolside-heat-estimate") as any;
      card.setConfig({
        body,
        heater_entity: body === "pool" ? poolHeater : spaHeater,
        other_heater_entity: body === "pool" ? spaHeater : poolHeater,
        water_entity: id("sensor", "Test Estimate Water"),
        ambient_entity: id("sensor", "Test Estimate Ambient"),
        ...(body === "spa" ? { body_entity: id("select", "Dashboard body") } : {}),
      });
      card.hass = app.hass;
      document.body.append(card);
    }
  });
  const poolEstimate = page.locator("poolside-heat-estimate").filter({ hasText: "Pool Heat Estimate" });
  const spaEstimate = page.locator("poolside-heat-estimate").filter({ hasText: "Spa Heat Estimate" });
  await expect(poolEstimate.locator(".water")).toHaveText("72.0 °F");
  await expect(poolEstimate.locator(".target")).toHaveText("90.0 °F");
  await expect(poolEstimate.locator(".samples")).toHaveText("0 recorded pool heating runs");
  await expect(poolEstimate.locator(".status")).toContainText("Not enough recorded warming");
  await expect(spaEstimate.locator(".water")).toHaveText("—");
  await expect(spaEstimate.locator(".target")).toHaveText("82.0 °F");
  await expect(spaEstimate.locator(".samples")).toHaveText("0 recorded spa heating runs");

  const filterPercentage = dashboard
    .locator(".feature")
    .filter({ hasText: "Filter" })
    .locator(".feature-number");
  await expect(filterPercentage).toBeVisible();
  await filterPercentage.evaluate((slider: any) => {
    slider.value = 55;
    slider.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
  });
  await expect
    .poll(async () => {
      const response = await request.get(
        `${process.env.FAKE_POOLSIDE_URL ?? "http://127.0.0.1:8080"}/test/state`,
      );
      const body = await response.json();
      return body.desired.DesiredStates.find(
        (state: { ControlUUID: string }) => state.ControlUUID === "filter-one",
      ).PowerLevel;
    })
    .toBe(55);

  const bodySelector = page.locator("poolside-body-selector").last();
  await page.locator("home-assistant").evaluate((app: any) => {
    const hass = app.hass;
    const entityId = Object.entries(hass.states).find(
      ([id, state]: [string, any]) =>
        id.startsWith("select.") && state.attributes?.friendly_name?.includes("Dashboard body"),
    )?.[0];
    if (!entityId) throw new Error("Poolside dashboard body selector was not created");
    const card = document.createElement("poolside-body-selector") as any;
    card.setConfig({ entity: entityId });
    card.setConfig({ entity: entityId, name: "Pool / Spa" });
    card.hass = hass;
    document.body.append(card);
  });
  await expect(bodySelector).toBeVisible({ timeout: 60_000 });
  await expect(bodySelector.getByRole("button", { name: "Select Off" })).toHaveText("Off");
  await expect(bodySelector.getByRole("button", { name: "Select Pool" })).toHaveText("Pool");
  await expect(bodySelector.getByRole("button", { name: "Select Spa" })).toHaveText("Spa");
  await bodySelector.getByRole("button", { name: "Select Spa" }).click();
  await expect
    .poll(() =>
      page.locator("home-assistant").evaluate((app: any) =>
        Object.entries(app.hass.states).find(
          ([id, state]: [string, any]) =>
            id.startsWith("select.") && state.attributes?.friendly_name?.includes("Dashboard body"),
        )?.[1]?.state,
      ),
    )
    .toBe("Spa");
  await bodySelector.evaluate((card: any) => {
    card.hass = document.querySelector("home-assistant")?.hass;
  });
  await expect(bodySelector.locator(".state")).toContainText("Spa");
  await dashboard.evaluate((card: any) => {
    card.hass = document.querySelector("home-assistant")?.hass;
  });
  const heaterToggle = dashboard.locator(".heater ha-switch.toggle");
  await expect(heaterToggle).toBeVisible();
  await expect(heaterToggle).toHaveAttribute("data-entity", /^switch\./);
  page.once("dialog", async (dialog) => {
    expect(dialog.message()).toContain("switch water flow to Spa");
    await dialog.accept();
  });
  await heaterToggle.evaluate((toggle: any) => {
    toggle.checked = true;
    toggle.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
  });
  await expect
    .poll(async () => {
      const response = await request.get(
        `${process.env.FAKE_POOLSIDE_URL ?? "http://127.0.0.1:8080"}/test/state`,
      );
      const body = await response.json();
      return body.desired.DesiredStates.find(
        (state: { ControlUUID: string }) => state.ControlUUID === "heat-one",
      ).Status;
    })
    .toBe("ON");
  await expect
    .poll(async () => {
      const response = await request.get(`${process.env.FAKE_POOLSIDE_URL ?? "http://127.0.0.1:8080"}/test/state`);
      const body = await response.json();
      return body.desired.DesiredStates
        .filter((state: { ControlUUID: string }) =>
          ["filter-one", "spa-filter"].includes(state.ControlUUID),
        )
        .map((state: { Status: string }) => state.Status)
        .join(",");
    })
    .toBe("OFF,ON");
  const fakeUrl = process.env.FAKE_POOLSIDE_URL ?? "http://127.0.0.1:8080";
  page.once("dialog", (dialog) => dialog.accept());
  // The test-only card is appended outside HA's application shell. Dispatch the
  // component's click event directly so the shell cannot intercept its pointer
  // coordinates; this still executes the same card event handler a user click
  // invokes.
  await bodySelector.getByRole("button", { name: "Select Off" }).dispatchEvent("click");
  await expect
    .poll(async () => {
      const response = await request.get(`${fakeUrl}/test/state`);
      const body = await response.json();
      return body.desired.DesiredStates
        .filter((state: { ControlUUID: string }) => ["filter-one", "spa-filter", "heat-one"].includes(state.ControlUUID))
        .every((state: { Status: string }) => state.Status === "OFF");
    })
    .toBe(true);
  await expect
    .poll(async () => {
      const response = await request.get(`${fakeUrl}/test/state`);
      const body = await response.json();
      return body.desired.DesiredStates.find(
        (state: { ControlUUID: string }) => state.ControlUUID === "light-one",
      ).Status;
    })
    .toBe("ON");
});
