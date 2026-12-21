export type Effect = "motion" | "transparency";

export function effectDisabled(key: Effect) {
  return localStorage.getItem(key) === "off";
}

export function setEffectDisabled(key: Effect, disabled: boolean) {
  if (disabled) {
    localStorage.setItem(key, "off");
    document.documentElement.dataset[key] = "off";
  } else {
    localStorage.removeItem(key);
    delete document.documentElement.dataset[key];
  }
}
