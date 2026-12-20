import test from "node:test";
import assert from "node:assert/strict";
import "./dom_stub.mjs";

globalThis.CustomEvent ??= class {};
globalThis.window.addEventListener ??= () => {};
globalThis.window.removeEventListener ??= () => {};
const { OpenThingsOnboardingWizard } = await import("../../custom_components/openthings/www/openthings-onboarding-wizard.js");

function makeWizard() {
  const wiz = new OpenThingsOnboardingWizard();
  wiz._render = () => {};
  wiz._discover = () => {};
  wiz._subscribeEvents = () => {};
  wiz._hass = { user: { is_admin: true }, callWS: async () => ({}) };
  return wiz;
}

test("a second setup in the same page does not keep the earlier file choice or its notice", () => {
  const wiz = makeWizard();
  wiz.open();
  wiz._customFw = { filename: "wsm02_yow_110.bin", version: 110 };
  wiz._useCustomFw = true;
  wiz._fwNotice = "Uploaded wsm02_yow_110.bin (v110). It will be used for this setup.";
  wiz.close();
  wiz.open();
  assert.equal(wiz._useCustomFw, false, "the tick is off again");
  assert.equal(wiz._fwNotice, "", "and the notice is gone");
});
