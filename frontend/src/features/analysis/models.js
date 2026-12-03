export const supportedModel = "codex";
export const currentModelControls = (controls = []) =>
  controls.filter((c) => c.key === supportedModel);
