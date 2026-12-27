/**
 * Centralized frontend branding configuration for OpenThings.
 * Change these constants alongside Python const.py for custom rebranding.
 */
export const OT_BRAND = Object.freeze({
  brandName: "OpenThings",
  domain: "openthings",
  wsPrefix: "openthings",
  assetBase: "/openthings",
  cardTag: "openthings-sleep-card",
  editorTag: "openthings-sleep-card-editor",
  wizardTag: "openthings-onboarding-wizard",
  calibrationTag: "openthings-calibration-wizard",
  uploadUrl: "/api/openthings/import_withings",
  exportUrl: "/api/openthings/export",
  firmwareUploadUrl: "/api/openthings/upload_firmware",
  onboardingEvent: "openthings_onboarding_update",
});
